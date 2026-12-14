"""
game/engine.py
==============

Zentrale Spiel-Engine. Sie verwaltet Match/Leg/Set, Spielerwechsel, Aufnahmen,
Persistenz und Replay-basierte Korrekturen. Die einzelnen Modi enthalten nur
die reine Regel-logik (siehe game/x01.py, cricket.py, ...).
"""

from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional

from database.models import DartsRepository, ThrowSource

from .base import GameMode, ThrowData, TurnContext
from .bot import DartBot
from .cricket import CricketMode, TacticsMode
from .party import Bobs27Mode, KillerMode
from .training import AroundTheClockMode, CountUpMode, ShanghaiMode
from .x01 import X01Mode

Emitter = Callable[[str, Dict[str, Any]], None]

_MODES: Dict[str, type[GameMode]] = {
    "x01": X01Mode,
    "cricket": CricketMode,
    "tactics": TacticsMode,
    "around_the_clock": AroundTheClockMode,
    "shanghai": ShanghaiMode,
    "count_up": CountUpMode,
    "bobs_27": Bobs27Mode,
    "killer": KillerMode,
}

_CALL_MAP = {
    "180": "180!",
    "bust": "Bust",
    "game_shot": "Game Shot",
    "shanghai": "Shanghai!",
    "darts_removed": "Darts entnehmen",
}


class GameEngine:
    def __init__(
        self,
        repo: DartsRepository,
        emitter: Optional[Emitter] = None,
        bot_target_average: float = 60.0,
    ) -> None:
        self.repo = repo
        self.emitter = emitter
        self.bot = DartBot(bot_target_average)

        self.match_id: Optional[int] = None
        self.leg_id: Optional[int] = None
        self.mode: Optional[GameMode] = None
        self.players: List[int] = []
        self.player_names: Dict[int, str] = {}

        self.seat = 0
        self.round_no = 1
        self.dart_no = 1
        self.leg_index = 1
        self.set_index = 1
        self.legs: Dict[int, int] = {}
        self.sets: Dict[int, int] = {}
        self._turn_throw_ids: List[int] = []
        self._turn_total = 0

    # -- Helper ------------------------------------------------------------ #

    def _emit(self, event: str, payload: Dict[str, Any]) -> None:
        if self.emitter is not None:
            try:
                self.emitter(event, payload)
            except Exception as exc:  # pragma: no cover - API-Fehler darf Spiel nicht stoppen
                print(f"[WARN] emitter({event}): {exc}")

    def _refresh_names(self) -> None:
        self.player_names = {p.id: p.name for p in self.repo.list_players()}

    def _active_player(self) -> Optional[int]:
        if not self.players:
            return None
        return self.players[self.seat % len(self.players)]

    # -- Match-Lebenszyklus ------------------------------------------------ #

    def start_match(
        self,
        mode: str,
        player_ids: List[int],
        settings: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        mode_key = str(mode).lower()
        if mode_key not in _MODES:
            raise ValueError(f"Unbekannter Modus: {mode}")
        if not player_ids:
            raise ValueError("Mindestens ein Spieler erforderlich.")

        settings = dict(settings or {})
        self._refresh_names()
        match = self.repo.create_match(
            mode=mode_key,
            player_ids=player_ids,
            variant=str(settings.get("variant", "")),
            settings=settings,
        )
        leg = self.repo.ensure_leg(match.id, leg_index=1, set_index=1)

        self.match_id = match.id
        self.leg_id = leg.id
        self.players = list(player_ids)  # Reihenfolge aus der Anfrage beibehalten
        self.mode = _MODES[mode_key](self.players, settings)
        self.seat = 0
        self.round_no = 1
        self.dart_no = 1
        self.leg_index = 1
        self.set_index = 1
        self.legs = {pid: 0 for pid in self.players}
        self.sets = {pid: 0 for pid in self.players}
        self._turn_throw_ids = []
        self._turn_total = 0
        if "bot_target_average" in settings:
            self.bot.set_target(settings["bot_target_average"])

        state = self.state()
        self._emit("match_started", state)
        return state

    def load_match(self, match_id: int) -> Dict[str, Any]:
        """Lädt ein bestehendes Match (z. B. nach Server-Neustart)."""
        from sqlalchemy import select

        from database.models import Leg, Match

        with self.repo.Session() as session:
            match = session.get(Match, match_id)
            if match is None:
                raise ValueError(f"Match {match_id} existiert nicht.")
            leg = session.scalar(
                select(Leg).where(Leg.match_id == match_id).order_by(Leg.id.desc())
            )
            if leg is None:
                leg = self.repo.ensure_leg(match_id, 1, 1)
            mode_key = match.mode
            settings = dict(match.settings or {})
            player_ids = match.player_ids
            match_id_value = match.id
            leg_id_value = leg.id
            leg_index = leg.leg_index
            set_index = leg.set_index

        if mode_key not in _MODES:
            raise ValueError(f"Unbekannter Modus: {mode_key}")
        self._refresh_names()
        self.match_id = match_id_value
        self.leg_id = leg_id_value
        self.players = player_ids
        self.mode = _MODES[mode_key](player_ids, settings)
        self.leg_index = leg_index
        self.set_index = set_index
        self.seat = 0
        self.round_no = 1
        self.dart_no = 1
        self.legs = {pid: 0 for pid in player_ids}
        self.sets = {pid: 0 for pid in player_ids}
        self._rebuild(emit=False, finalize=False)
        return self.state()

    def cancel_match(self) -> Dict[str, Any]:
        """Aktuelles Match abbrechen: ohne Sieger verwerfen, Engine zurücksetzen.

        Bereits geworfene Darts bleiben in der DB-Historie (Status
        'cancelled'), das Match wird nach einem Neustart nicht wieder
        fortgesetzt.
        """
        if self.match_id is None:
            return self.state()
        cancelled_id = self.match_id
        self.repo.cancel_match(cancelled_id)
        self.match_id = None
        self.leg_id = None
        self.mode = None
        self.players = []
        self.seat = 0
        self.round_no = 1
        self.dart_no = 1
        self.leg_index = 1
        self.set_index = 1
        self.legs = {}
        self.sets = {}
        self._turn_throw_ids = []
        self._turn_total = 0
        state = self.state()
        self._emit("match_cancelled", {"match_id": cancelled_id, "state": state})
        return state

    # -- Wurfverarbeitung -------------------------------------------------- #

    def add_throw(self, value: Any, source: Optional[str] = None) -> Dict[str, Any]:
        if self.mode is None or self.match_id is None:
            raise RuntimeError("Kein aktives Match. Zuerst start_match() aufrufen.")
        data = ThrowData.from_any(value)
        if source:
            data.source = source
        return self._process_throw(data, persist=True, emit=True, finalize=True)

    def manual_throw(
        self, segment: int, multiplier: int, x: float = 0.0, y: float = 0.0
    ) -> Dict[str, Any]:
        return self.add_throw(
            ThrowData(segment, multiplier, x, y, source=ThrowSource.MANUAL.value)
        )

    def bot_throw(self) -> Dict[str, Any]:
        return self.add_throw(self.bot.next_throw())

    def _process_throw(
        self,
        data: ThrowData,
        *,
        persist: bool,
        emit: bool,
        finalize: bool,
        stored: Any = None,
    ) -> Dict[str, Any]:
        assert self.mode is not None and self.leg_id is not None
        pid = self._active_player()
        if pid is None:
            raise RuntimeError("Kein aktiver Spieler.")

        if self.dart_no == 1:
            self.mode.begin_turn(pid, self.round_no)
            self._turn_throw_ids = []
            self._turn_total = 0

        ctx = TurnContext(
            player_id=pid,
            round_no=self.round_no,
            dart_no=self.dart_no,
            throw_index=self.dart_no - 1,
            is_last_dart=self.dart_no >= 3,
        )

        throw_id: Optional[int] = None
        if persist:
            row = self.repo.log_throw(
                match_id=self.match_id,
                leg_id=self.leg_id,
                player_id=pid,
                round_no=self.round_no,
                dart_no=self.dart_no,
                segment=data.segment,
                multiplier=data.multiplier,
                x=data.x,
                y=data.y,
                confidence=data.confidence,
                source=data.source,
                raw=data.raw,
            )
            throw_id = row.id
            self._turn_throw_ids.append(throw_id)
        elif stored is not None:
            throw_id = int(stored.id)
            self._turn_throw_ids.append(throw_id)

        self.mode.apply(data, ctx)
        self._turn_total += data.score
        messages = self.mode.pop_messages()
        busted = "bust" in messages

        if busted and self._turn_throw_ids:
            self.repo.mark_throws_busted(self._turn_throw_ids, True)

        payload: Dict[str, Any] = {
            "throw": data.as_dict(),
            "player_id": pid,
            "player_name": self.player_names.get(pid, str(pid)),
            "round_no": self.round_no,
            "dart_no": self.dart_no,
            "turn_total": self._turn_total,
            "messages": messages,
            "busted": busted,
            "throw_id": throw_id,
        }
        if emit:
            self._emit("throw", payload)
            for message in messages:
                text = _CALL_MAP.get(message)
                if text:
                    self._emit(
                        "call",
                        {"text": text, "kind": message, "leg": self.leg_index},
                    )
            if not busted and "game_shot" not in messages:
                self._emit(
                    "call",
                    {
                        "text": f"{data.label}, {data.score}",
                        "kind": "score",
                        "leg": self.leg_index,
                    },
                )

        turn_over = self.mode.turn_over or self.dart_no >= 3
        if turn_over:
            if emit:
                self._emit(
                    "turn_end",
                    {
                        "player_id": pid,
                        "round_no": self.round_no,
                        "total": self._turn_total,
                        "busted": busted,
                    },
                )
            if self.mode.finished:
                winner = self.mode.winner_id
                if finalize and winner is not None:
                    self.legs[winner] = self.legs.get(winner, 0) + 1
                    self.repo.finish_leg(self.leg_id, winner)
                    target_legs = int(getattr(self.mode, "legs", 1) or 1)
                    target_sets = int(getattr(self.mode, "sets", 1) or 1)
                    if self.legs[winner] >= target_legs:
                        self.sets[winner] = self.sets.get(winner, 0) + 1
                        if self.sets[winner] >= target_sets or target_sets <= 1:
                            self.repo.finish_match(self.match_id, winner)
                    if emit:
                        self._emit(
                            "match_end",
                            {"winner_id": winner, "state": self.state()},
                        )
            else:
                self._advance_turn()
        else:
            self.dart_no = min(3, self.dart_no + 1)

        # Das Frontend aktualisiert das Scoreboard ausschließlich bei 'state'.
        # Ohne diesen Event sah man nach einem Wurf nur die Log-Zeile, während
        # Punkte, Wurfliste und Dart-Nummer stehen blieben ("Scoring funktioniert
        # nicht"), obwohl der Wurf längst in der DB lag.
        if emit:
            self._emit("state", self.state())
        return payload

    def _advance_turn(self) -> None:
        self.seat = (self.seat + 1) % len(self.players)
        if self.seat == 0:
            self.round_no += 1
        self.dart_no = 1
        self._turn_throw_ids = []
        self._turn_total = 0

    # -- Korrektur / Undo via Replay -------------------------------------- #

    def _rebuild(self, emit: bool = True, finalize: bool = False) -> Dict[str, Any]:
        if self.mode is None or self.match_id is None:
            return self.state()
        self.mode.reset()
        self.seat = 0
        self.round_no = 1
        self.dart_no = 1
        self.legs = {pid: 0 for pid in self.players}
        self.sets = {pid: 0 for pid in self.players}
        throws = self.repo.list_throws(self.match_id, self.leg_id)
        self.repo.mark_throws_busted([t.id for t in throws], False)
        for row in throws:
            data = ThrowData(
                segment=row.segment,
                multiplier=row.multiplier,
                x=row.x,
                y=row.y,
                confidence=row.confidence,
                source=row.source,
                raw=dict(row.raw or {}),
            )
            # stored round/dart from DB steuern die Turn-Rekonstruktion
            self.round_no = row.round_no
            self.dart_no = row.dart_no
            self.seat = self.players.index(row.player_id) if row.player_id in self.players else 0
            self._process_throw(
                data, persist=False, emit=False, finalize=finalize, stored=row
            )
        state = self.state()
        if emit:
            self._emit("state", state)
        return state

    def correct_throw(self, throw_id: int, segment: int, multiplier: int) -> Dict[str, Any]:
        if self.match_id is None:
            raise RuntimeError("Kein aktives Match.")
        updated = self.repo.correct_throw(throw_id, segment, multiplier)
        if updated is None:
            raise ValueError(f"Wurf {throw_id} existiert nicht.")
        return self._rebuild(emit=True, finalize=False)

    def undo_last_throw(self) -> Dict[str, Any]:
        if self.match_id is None:
            raise RuntimeError("Kein aktives Match.")
        throws = self.repo.list_throws(self.match_id, self.leg_id)
        if not throws:
            return self.state()
        self.repo.delete_throw(throws[-1].id)
        return self._rebuild(emit=True, finalize=False)

    def record_remaining_misses(self) -> Dict[str, Any]:
        """Offene Darts der laufenden Aufnahme als Miss werten und beenden.

        Wird aufgerufen, wenn der Spieler die Darts per Hand entnimmt,
        bevor alle drei Darts geworfen wurden (Hand-Takeout des Detektors,
        Board danach leer). Ohne begonnenen Zug passiert nichts - eine
        Beruehrung vor dem ersten Dart beendet keine Aufnahme.
        """
        if self.match_id is None or self.mode is None:
            return self.state()
        filled = 0
        while (
            self.dart_no <= 3
            and not self.mode.finished
            and self._turn_throw_ids
            and filled < 3
        ):
            self._process_throw(
                ThrowData(0, 0, source=ThrowSource.MANUAL.value),
                persist=True,
                emit=True,
                finalize=True,
            )
            filled += 1
        return self.state()

    def next_turn(self) -> Dict[str, Any]:
        """Manuell die laufende Aufnahme beenden (z. B. nach UI-Korrektur)."""
        if self.mode is None:
            return self.state()
        self.mode.turn_over = False
        self._advance_turn()
        state = self.state()
        self._emit("turn_end_manual", state)
        return state

    def next_leg(self) -> Dict[str, Any]:
        if self.match_id is None:
            return self.state()
        self.leg_index += 1
        self.leg_id = self.repo.ensure_leg(
            self.match_id, self.leg_index, self.set_index
        ).id
        if self.mode is not None:
            self.mode.reset()
        self.seat = 0
        self.round_no = 1
        self.dart_no = 1
        self._turn_throw_ids = []
        self._turn_total = 0
        state = self.state()
        self._emit("leg_started", state)
        return state

    # -- State ------------------------------------------------------------- #

    def state(self) -> Dict[str, Any]:
        mode_state = self.mode.snapshot() if self.mode is not None else {}
        throws = []
        if self.match_id is not None:
            throws = [
                t.as_dict()
                for t in self.repo.list_throws(self.match_id, self.leg_id)
            ]
        active = self._active_player()
        return {
            "match_id": self.match_id,
            "leg_id": self.leg_id,
            "leg_index": self.leg_index,
            "set_index": self.set_index,
            "players": [
                {
                    "id": pid,
                    "name": self.player_names.get(pid, str(pid)),
                    "legs": self.legs.get(pid, 0),
                    "sets": self.sets.get(pid, 0),
                }
                for pid in self.players
            ],
            "active_player_id": active,
            "round_no": self.round_no,
            "dart_no": self.dart_no,
            "turn_total": self._turn_total,
            "bot": self.bot.stats(),
            **mode_state,
            "throws": throws[-9:],
        }


__all__ = ["GameEngine"]
