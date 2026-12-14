"""
audio/caller.py
===============

Lokaler Caller / Audio-Feedback.

Es gibt drei Ausgabewege, in dieser Reihenfolge:

1. Voice-Pack (Ordner mit .mp3/.wav-Dateien, Benennung nach den
   darts-caller "SOUND-FILE-KEYS": 0-180, s1-s20, d1-d20, t1-t20,
   bull, outside, busted, gameon, gameshot, ...). Das ist die beste
   Qualitaet, weil echte Aufnahmen statt Roboter-TTS laufen.
2. pyttsx3 (Windows SAPI), falls kein Voice-Pack vorhanden ist.
3. WAV-Signal (stdlib wave) als letzter Fallback.

Es wird nichts ueber das Netzwerk versendet. Die MP3-Wiedergabe nutzt
Windows-MCI (winmm), damit keine zusaetzliche Abhaengigkeit noetig ist.
"""

from __future__ import annotations

import ctypes
import math
import os
import re
import struct
import sys
import threading
import time
import wave
from typing import Any, Callable, Dict, List, Optional


VOICE_EXTENSIONS = (".mp3", ".wav")

# Texte, die nicht dem Muster "Label, Punkte" folgen.
_SPECIAL_KEYS: Dict[str, List[str]] = {
    "180": ["180"],
    "180!": ["180"],
    "bust": ["busted"],
    "game shot": ["gameshot"],
    "shanghai!": [],  # im Pack nicht enthalten -> nur die Punkte ansagen
    "darts entnehmen": [],
    "dart-scoring bereit": ["gameon"],
    "spielbereit": ["gameon"],
    "no score": ["noscore"],
    "game on": ["gameon"],
    "match on": ["matchon"],
    "match shot": ["matchshot"],
    "match cancel": ["matchcancel"],
    "you require": ["you_require"],
}

_SCORE_RE = re.compile(r"^\s*([SDT])\s*(\d{1,2})\s*,\s*(-?\d+)\s*$", re.IGNORECASE)
_BULL_RE = re.compile(r"^\s*(BULL|25)\s*,\s*(-?\d+)\s*$", re.IGNORECASE)
_MISS_RE = re.compile(r"^\s*(MISS|Daneben)\s*(,\s*0)?\s*$", re.IGNORECASE)
_NUMBER_RE = re.compile(r"^\s*(\d{1,3})\s*$")


class VoicePack:
    """Ordner mit Sound-File-Keys im darts-caller-Format."""

    def __init__(self, directory: str) -> None:
        self.directory = directory
        self.name = os.path.basename(os.path.normpath(directory))
        self._clips: Dict[str, List[str]] = {}
        self._rotate: Dict[str, int] = {}
        try:
            names = sorted(os.listdir(directory))
        except OSError:
            names = []
        for name in names:
            stem, extension = os.path.splitext(name)
            if extension.lower() not in VOICE_EXTENSIONS:
                continue
            # darts-caller erlaubt Varianten wie "busted+1.mp3"
            key = stem.split("+", 1)[0].strip().lower()
            if not key:
                continue
            self._clips.setdefault(key, []).append(os.path.join(directory, name))

    @classmethod
    def discover(
        cls, root: str, preferred: Optional[str] = None
    ) -> Optional["VoicePack"]:
        """Findet ein Voice-Pack in root (Name oder absoluter Pfad)."""
        if preferred:
            candidate = preferred
            if not os.path.isabs(candidate):
                candidate = os.path.join(root, candidate)
            if os.path.isdir(candidate):
                pack = cls(candidate)
                if pack.clips:
                    return pack
        if not os.path.isdir(root):
            return None
        for name in sorted(os.listdir(root)):
            directory = os.path.join(root, name)
            if os.path.isdir(directory):
                pack = cls(directory)
                if pack.clips:
                    return pack
        return None

    @property
    def clips(self) -> int:
        return sum(len(paths) for paths in self._clips.values())

    @property
    def keys(self) -> int:
        return len(self._clips)

    def has(self, key: str) -> bool:
        return key.lower() in self._clips

    def pick(self, key: str) -> Optional[str]:
        paths = self._clips.get(key.lower())
        if not paths:
            return None
        index = self._rotate.get(key.lower(), 0)
        self._rotate[key.lower()] = index + 1
        return paths[index % len(paths)]

    def resolve(self, text: str, leg: int = 0) -> List[str]:
        """Uebersetzt einen Ansagetext in eine Liste von Sound-Keys."""
        cleaned = (text or "").strip()
        if not cleaned:
            return []
        lowered = cleaned.lower()
        if lowered in _SPECIAL_KEYS:
            keys = list(_SPECIAL_KEYS[lowered])
            if keys == ["gameshot"] and not self.has("gameshot"):
                if leg > 0 and self.has(f"gameshot_l{leg}_n"):
                    keys = [f"gameshot_l{leg}_n"]
                else:
                    keys = ["gameon"] if self.has("gameon") else []
            return [key for key in keys if self.has(key)]

        leg_match = re.fullmatch(r"s(\d+)_l(\d+)_n", lowered)
        if leg_match:
            if self.has(lowered):
                return [lowered]
            leg_key = f"leg_{leg_match.group(2)}"
            return [leg_key] if self.has(leg_key) else []

        match = _SCORE_RE.match(cleaned)
        if match:
            letter = match.group(1).upper()
            segment = int(match.group(2))
            total = int(match.group(3))
            if letter == "S":
                keys = [str(segment)]
            elif letter == "D":
                # Nur den Feldnamen ansagen ("Doppel Zwanzig") - die
                # Punktzahl ist aus dem Namen schon klar und wird nicht
                # doppelt angesagt.
                keys = [f"d{segment}"]
            else:
                keys = [f"t{segment}"]
            return [key for key in keys if self.has(key)]

        match = _BULL_RE.match(cleaned)
        if match:
            word = match.group(1).upper()
            total = int(match.group(2))
            first = "bullseye" if word == "BULL" else "bull"
            keys = [first]
            return [key for key in keys if self.has(key)]

        if _MISS_RE.match(cleaned):
            return ["outside"] if self.has("outside") else []

        match = _NUMBER_RE.match(cleaned)
        if match:
            return [match.group(1)] if self.has(match.group(1)) else []

        return []


def _mci(command: str) -> int:
    if sys.platform != "win32":
        return 1
    try:
        return int(ctypes.windll.winmm.mciSendStringW(command, None, 0, None))
    except Exception:
        return 1


class Caller:
    def __init__(
        self,
        enabled: bool = True,
        language: str = "de-DE",
        emitter: Optional[Callable[[str, Dict[str, Any]], None]] = None,
        wav_dir: str = "audio_cache",
        voice_dir: Optional[str] = None,
        voice_pack: Optional[str] = None,
    ) -> None:
        self.enabled = enabled
        self.language = language
        self.emitter = emitter
        self.wav_dir = wav_dir
        self.voice_pack = (
            VoicePack.discover(voice_dir, voice_pack) if voice_dir else None
        )
        self._engine: Any = None
        self._engine_tried = False
        self._lock = threading.Lock()
        self._mci_seq = 0
        # Schutz gegen doppelte Ansagen (gleicher Text zweimal kurz hintereinander).
        self._speak_guard = threading.Lock()
        self._last_speak_text: Optional[str] = None
        self._last_speak_at = 0.0
        self._last_checkout_key = None
        # WICHTIG: pyttsx3.runAndWait() darf niemals im Request-Thread laufen.
        # Windows-SAPI blockiert dort unbegrenzt (z. B. ohne Audio-Geraet oder
        # bei COM-Threading), wodurch POST /api/throw/manual haengen blieb und
        # der Wurf nicht gespeichert wurde. Engine und Ausgabe laufen daher in
        # einem eigenen Daemon-Thread; speak() kehrt sofort zurueck.
        if self.voice_pack is not None and self.enabled:
            print(
                f"[INFO] Caller: Voice-Pack '{self.voice_pack.name}' geladen "
                f"({self.voice_pack.keys} Keys, {self.voice_pack.clips} Clips)."
            )

    # -- Engine / Fallbacks ------------------------------------------------ #

    def _init_engine(self) -> None:
        self._engine_tried = True
        try:
            import pyttsx3  # type: ignore

            engine = pyttsx3.init()
            try:
                engine.setProperty("rate", 175)
            except Exception:
                pass
            self._engine = engine
        except Exception as exc:
            print(f"[INFO] pyttsx3 nicht verfuegbar ({exc}); WAV-Fallback aktiv.")
            self._engine = None

    def _emit(self, text: str, kind: str, playback: str) -> None:
        if self.emitter is None:
            return
        try:
            self.emitter(
                "speak", {"text": text, "kind": kind, "playback": playback}
            )
        except Exception:
            pass

    # -- Oeffentliche API -------------------------------------------------- #

    def speak(self, text: str, kind: str = "call", leg: int = 0) -> None:
        """Gibt den Text lokal aus und informiert zusaetzlich das Frontend.

        Die tatsaechliche Audioausgabe laeuft asynchron, damit ein blockierendes
        Backend nie den API-Request oder die Erkennungsschleife stoppt.
        """
        if not self.enabled or not text:
            return
        now = time.monotonic()
        with self._speak_guard:
            if text == self._last_speak_text and now - self._last_speak_at < 0.8:
                return
            self._last_speak_text = text
            self._last_speak_at = now
        keys = self.voice_pack.resolve(text, leg) if self.voice_pack else []
        if keys:
            playback = "voice_pack"
        elif self.voice_pack is not None:
            # Voice-Pack aktiv, aber fuer diesen Text gibt es keinen Clip:
            # lieber schweigen als die alte Roboter-Stimme dazwischenwerfen.
            playback = "voice_pack"
        else:
            playback = "tts"
        self._emit(text, kind, playback)
        thread = threading.Thread(
            target=self._speak_async,
            args=(text, keys, leg),
            name="caller-audio",
            daemon=True,
        )
        thread.start()

    def _speak_async(self, text: str, keys: List[str], leg: int) -> None:
        if keys:
            with self._lock:
                for key in keys:
                    path = self.voice_pack.pick(key) if self.voice_pack else None
                    if path:
                        self._play_file(path)
            return
        if self.voice_pack is not None:
            return
        if not self._engine_tried:
            self._init_engine()
        with self._lock:
            if self._engine is not None:
                try:
                    self._engine.say(text)
                    self._engine.runAndWait()
                    return
                except Exception:
                    self._engine = None
            self._beep(text)

    # -- Wiedergabe -------------------------------------------------------- #

    def _play_file(self, path: str) -> bool:
        if path.lower().endswith(".wav"):
            try:
                import winsound  # type: ignore

                winsound.PlaySound(path, winsound.SND_FILENAME)
                return True
            except Exception:
                return False
        return self._play_mci(path)

    def _play_mci(self, path: str) -> bool:
        if sys.platform != "win32":
            return False
        self._mci_seq += 1
        alias = f"dartscore{self._mci_seq}"
        quoted = f'"{path}"'
        opened = False
        for command in (
            f"open {quoted} type mpegvideo alias {alias}",
            f"open {quoted} alias {alias}",
        ):
            if _mci(command) == 0:
                opened = True
                break
        if not opened:
            print(f"[WARN] MCI konnte '{os.path.basename(path)}' nicht oeffnen.")
            return False
        try:
            return _mci(f"play {alias} wait") == 0
        finally:
            _mci(f"close {alias}")

    def _beep(self, text: str) -> None:
        """Erzeugt ein kurzes, lokales WAV-Signal (immer verfuegbar)."""
        try:
            os.makedirs(self.wav_dir, exist_ok=True)
            path = os.path.join(self.wav_dir, "call.wav")
            rate = 22050
            duration = 0.18
            with wave.open(path, "wb") as wav:
                wav.setnchannels(1)
                wav.setsampwidth(2)
                wav.setframerate(rate)
                frames = bytearray()
                seed = sum(ord(ch) for ch in text) % 7
                base_freq = 620.0 + seed * 45.0
                for i in range(int(rate * duration)):
                    envelope = math.sin(math.pi * i / int(rate * duration))
                    value = int(
                        12000 * envelope * math.sin(2 * math.pi * base_freq * i / rate)
                    )
                    frames.extend(struct.pack("<h", value))
                wav.writeframes(bytes(frames))
            try:
                import winsound  # type: ignore

                winsound.PlaySound(path, winsound.SND_FILENAME | winsound.SND_ASYNC)
            except Exception:
                pass
        except Exception as exc:
            print(f"[WARN] WAV-Fallback fehlgeschlagen: {exc}")

    def _maybe_announce_checkout(self, state: Dict[str, Any]) -> None:
        """Checkout-Call am Zugstart (nur X01, Rest 2-170, erster Dart)."""
        try:
            if state.get("mode") != "x01" or int(state.get("dart_no") or 1) != 1:
                return
            active = state.get("active_player_id")
            remaining_map = state.get("remaining") or {}
            remaining = remaining_map.get(active)
            if remaining is None:
                remaining = remaining_map.get(str(active))
            if remaining is None or not state.get("checkout"):
                return
            remaining = int(remaining)
            if not 2 <= remaining <= 170:
                return
            key = (
                state.get("match_id"),
                state.get("leg_id"),
                state.get("round_no"),
                active,
            )
            if key == self._last_checkout_key:
                return
            self._last_checkout_key = key
            leg = int(state.get("leg_index") or 0)
        except (TypeError, ValueError):
            return
        if self.voice_pack is not None:
            self.speak("You Require", "checkout", leg=leg)
            self.speak(str(remaining), "checkout", leg=leg)
        else:
            self.speak(f"You require {remaining}", "checkout", leg=leg)

    def call_event(self, kind: str, payload: Dict[str, Any]) -> None:
        """Mappt Engine-/Detektor-Events auf gesprochene Texte."""
        mapping = {
            "180": "180!",
            "bust": "Bust",
            "game_shot": "Game Shot",
            "shanghai": "Shanghai!",
            "darts_removed": "Darts entnehmen",
            "dart_stuck": None,
            "match_end": "Match Shot",
            "match_cancelled": "Match Cancel",
        }
        leg = 0
        try:
            leg = int(payload.get("leg") or 0)
        except (TypeError, ValueError):
            leg = 0
        if kind in ("match_started", "leg_started"):
            self.speak("Game On", kind, leg=leg)
            try:
                set_no = int(payload.get("set_index") or 1)
                leg_no = int(payload.get("leg_index") or 1)
            except (TypeError, ValueError):
                set_no, leg_no = 1, 1
            self.speak(f"s{set_no}_l{leg_no}_n", kind, leg=leg_no)
            self._maybe_announce_checkout(payload)
            return
        if kind == "state":
            self._maybe_announce_checkout(payload)
            return
        if kind == "call":
            self.speak(
                str(payload.get("text", "")),
                str(payload.get("kind", "score")),
                leg=leg,
            )
            return
        if kind == "turn_end":
            # Bust oder drei Misses (Total 0) -> "No Score" statt Punktzahl.
            if payload.get("busted"):
                self.speak("No Score", "no_score", leg=leg)
                return
            total = payload.get("total")
            try:
                total_value = int(total)  # type: ignore[arg-type]
            except (TypeError, ValueError):
                return
            if total_value == 0:
                self.speak("No Score", "no_score", leg=leg)
            elif 0 < total_value <= 180:
                self.speak(str(total_value), "turn_total", leg=leg)
            return
        text = mapping.get(kind, "__skip__")
        if text == "__skip__" or text is None:
            return
        self.speak(text, kind, leg=leg)


__all__ = ["Caller", "VoicePack"]
