"""
vision/detector.py
==================

Komplette, lokal laufende Kamera- und Detektionspipeline für 3 OV9732-USB-
Kameras (1280x720 @ 30 FPS, MJPG) rund um ein Dartboard.

Funktionen
----------
* CameraWorker / CameraManager:
      - erzwingt FourCC 'MJPG', 1280x720, 30 FPS
      - deaktiviert Auto-Exposure und Auto-White-Balance, setzt Shutter/Gain
      - liest jeden Stream in einem eigenen Thread in einen Ringpuffer
      - stabile Kamera-Zuordnung über Seriennummer oder konfigurierte ID
* CameraCalibration:
      - Homografie Bild -> Board-Millimeter (4 Referenzpunkte, RANSAC)
      - optionale Linsenentzerrung mit K/D-Matrix
      - Vorwärts-/Rückwärtsabbildung
* Klassische Bildanalysis:
      - Hintergrundsubtraktion (Median-Baseline) + dunkle kleine Blobs
      - ein einfacher Multi-Objekt-Tracker pro Kamera
* DartDetector:
      - Fusion der 3 Kameras im Board-Koordinatensystem (Robust-Clustering)
      - Ausreißer- und Verdeckungsbehandlung
      - Zustandsmaschine IDLE -> TRACKING -> STUCK -> RESET
        ("Dart steckt" vs. "Spieler zieht Darts heraus")

Alle Callbacks werden aus dem Detektions-Thread aufgerufen; die API-Schicht
kann sie z. B. direkt an WebSockets weitergeben. Es gibt keine externen
Dienste und keine Internetverbindung.

Autor: lokales Dart-Scoring-Projekt
"""

from __future__ import annotations

import json
import logging
import math
import os
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable, Deque, Dict, List, Optional, Sequence, Tuple

import cv2
import numpy as np

logger = logging.getLogger("vision180.detector")


# --------------------------------------------------------------------------- #
# Dartboard-Geometrie (Standard: 451 mm Durchmesser, Zählfläche 340 mm)
# --------------------------------------------------------------------------- #

#: Segmentreihenfolge im Uhrzeigersinn, beginnend bei 20 oben.
SEGMENT_ORDER: Tuple[int, ...] = (
    20, 1, 18, 4, 13, 6, 10, 15, 2, 17, 3, 19, 7, 16, 8, 11, 14, 9, 12, 5,
)

BULL_INNER_R = 6.35   # mm - Simple Bull (50)
BULL_OUTER_R = 15.9   # mm - Outer Bull (25)
TRIPLE_INNER_R = 99.0
TRIPLE_OUTER_R = 107.0
DOUBLE_INNER_R = 162.0
DOUBLE_OUTER_R = 170.0


def dart_label(segment: int, multiplier: int) -> str:
    """Menschlich lesbare Bezeichnung: T20, D16, BULL, 25, MISS."""
    if segment == 0 or multiplier == 0:
        return "MISS"
    if segment == 25:
        return "BULL" if multiplier == 2 else "25"
    prefix = {1: "S", 2: "D", 3: "T"}.get(multiplier, "?")
    return f"{prefix}{segment}"


def classify_point(x_mm: float, y_mm: float) -> Dict[str, Any]:
    """
    Wandelt Board-Koordinaten (mm, Ursprung = Bull, y nach oben) in
    Segment + Multiplikator + Punktzahl um.

    Winkel 0° liegt bei Segment 20 (oben) und läuft im Uhrzeigersinn.
    """
    radius = math.hypot(x_mm, y_mm)
    if radius > DOUBLE_OUTER_R + 3.0:
        return {"segment": 0, "multiplier": 0, "score": 0, "label": "MISS", "radius": radius}

    if radius <= BULL_INNER_R:
        return {"segment": 25, "multiplier": 2, "score": 50, "label": "BULL", "radius": radius}
    if radius <= BULL_OUTER_R:
        return {"segment": 25, "multiplier": 1, "score": 25, "label": "25", "radius": radius}

    angle = math.degrees(math.atan2(x_mm, y_mm)) % 360.0  # 0 = oben, CW
    index = int(((angle + 9.0) % 360.0) // 18.0) % 20
    segment = SEGMENT_ORDER[index]

    if radius < TRIPLE_INNER_R:
        multiplier = 1
    elif radius <= TRIPLE_OUTER_R:
        multiplier = 3
    elif radius < DOUBLE_INNER_R:
        multiplier = 1
    elif radius <= DOUBLE_OUTER_R + 3.0:
        # +3 mm Toleranz wie bei der MISS-Grenze oben: sonst fallen Punkte
        # genau am äußeren Ring wegen Fließkomma-Rundung auf MISS.
        multiplier = 2
    else:
        return {"segment": 0, "multiplier": 0, "score": 0, "label": "MISS", "radius": radius}

    return {
        "segment": segment,
        "multiplier": multiplier,
        "score": segment * multiplier,
        "label": dart_label(segment, multiplier),
        "radius": radius,
    }


# --------------------------------------------------------------------------- #
# Konfiguration
# --------------------------------------------------------------------------- #

DEFAULT_CONFIG: Dict[str, Any] = {
    # Drei Kameras. 'source' kann Index (0,1,2) oder ein Gerätepfad sein.
    # 'id' ist die stabile, dauerhafte Kennung (Kalibrierungs-ID).
    "cameras": [
        {"id": "cam_top", "source": 0, "serial": None, "exposure": -4, "gain": 0},
        {"id": "cam_left", "source": 1, "serial": None, "exposure": -4, "gain": 0},
        {"id": "cam_right", "source": 2, "serial": None, "exposure": -4, "gain": 0},
    ],
    "fourcc": "MJPG",
    "width": 1280,
    "height": 720,
    "fps": 30,
    # Camera controls (Belichtung, Gain, WB, Helligkeit, Kontrast, Gamma)
    # standardmäßig NICHT überschreiben. Diese Einstellungen bleiben im
    # DirectShow-Treiber gespeichert und würden autodarts-desktop zerstören.
    "set_camera_controls": False,
    # Automatisch einen manuellen Exposure-Wert mit guter Helligkeit wählen.
    # Wird nur angewendet, wenn set_camera_controls explizit aktiv ist.
    "auto_level": False,
    "target_luma": 120.0,
    # "AUTO", "DSHOW", "MSMF" (Windows) oder "V4L2" (Linux)
    "backend": "AUTO",
    "ring_size": 8,
    "reconnect_delay": 1.0,
    "min_cameras": 2,           # mindestens 2 Kameras müssen einen Wurf sehen
    "fusion_radius_mm": 22.0,   # Cluster-Radius bei der Fusion
    "single_camera_confidence": 0.55,
    "stable_frames": 6,         # ~0.2 s bei 30 FPS
    "quiet_frames": 8,
    "removal_frames": 10,       # Bewegung beim Herausziehen
    "cooldown_frames": 20,      # Sperre nach einem erkannten Wurf
    "max_darts_per_turn": 3,    # danach Takeout abwarten, bis das Board leer ist
    "motion_threshold": 18,     # Grauwert-Delta für Bewegung
    # LED-Licht flackert mit PWM; das Bild ruhigstellen, bevor Kandidaten
    # gesucht werden. 5 Frames ~ 165 ms bei 30 FPS.
    "temporal_median_frames": 5,
    # Pixel mit stark schwankendem Hintergrund (Kanten flackernder Board-
    # segmente, Kabel) werden dauerhaft aus der Kandidatensuche ausgeschlossen.
    "max_baseline_std": 12.0,
    "removal_threshold": 15.0,  # Rauschen liegt bei ~7
    "confirm_max_motion": 14.0, # nur bestätigen, wenn das Bild ruhig ist
    "min_blob_area": 25,
    "max_blob_area": 4000,
    "max_blob_width": 90,
    "max_blob_height": 180,
    "track_match_radius_px": 28.0,
    # Hand-Erkennung: bedeckt die Diff-Maske einen grossen Teil des Bildes,
    # ist eine Hand/ein Arm am Board (kein Dart). Loest Hand-Takeout aus und
    # blockiert Fehlwertungen, solange die Hand da ist.
    "hand_mask_fraction": 0.03,
    "hand_at_board_frames": 8,
    # Eine bestaetigte Spur darf ueber das Stabilitaetsfenster nur wenig
    # wandern - ein langsam kriechender Finger/Handblob ist kein Dart.
    "track_max_jitter_px": 7.0,
    # TRACKING-Timeout: haengt die Verfolgung zu lange, zurueck auf IDLE.
    "tracking_timeout_frames": 300,
    # Anhaltend hohe Motion bei leerem Board -> Baseline der Kamera neu lernen.
    "baseline_bad_motion": 6.0,
    "baseline_bad_motion_frames": 300,
    # Mehrere Darts stecken gleichzeitig im Board. Jeder Dart erzeugt mehrere
    # Blobs (Spitze, Barrel, Schaft, Flight), deshalb muss die Kandidatenliste
    # deutlich mehr als fünf Einträge fassen.
    "max_candidates": 32,
    # Fallback gegen neu erworbene Spuren: liegt eine frische Spur praktisch
    # auf einem bereits gewerteten Dart, wird sie ignoriert. 8 mm: enge
    # Gruppen (zwei Spitzen ~10 mm auseinander) muessen getrennt zaehlen;
    # die Wanderung derselben Spitze fangen used-UIDs + Neu-Pixel-Pruefung ab.
    "scored_dup_radius_mm": 8.0,
    # Groesserer Radius nur fuer den Referenz-Diff-Fallback: Die innersten
    # neuen Pixel liegen je Kamera ungenauer als echte Spitzen-Tracks.
    # Wiederholungs-Dart auf Stelle eines gewerteten Darts (Gruppierung):
    # erst nach so vielen Frames seit dem letzten Wurf zaehlen (Wackel-Schutz).
    "repeat_dart_min_frames": 30,
    # Takeout-Failsafe: Sperre wird nach so vielen Schritten automatisch
    # aufgehoben (gewertete Punkte bleiben), statt fuer immer zu haengen.
    "takeout_timeout_frames": 300,
    "reference_fusion_radius_mm": 38.0,
    "baseline_warmup": 15,      # Frames nach dem Öffnen verwerfen
    "baseline_frames": 30,
    "roi_margin": 0.08,
    "jpeg_quality": 82,
    "frame_callback_every": 3,
    "use_repository": True,     # gespeicherte Kalibrierungen aus SQLite laden
}


class DetectorConfig:
    """Configuration mit Deep-Merge gegen DEFAULT_CONFIG und JSON-Datei."""

    def __init__(self, values: Optional[Dict[str, Any]] = None) -> None:
        self.values: Dict[str, Any] = json.loads(json.dumps(DEFAULT_CONFIG))
        if values:
            self._merge(self.values, values)

    @staticmethod
    def _merge(target: Dict[str, Any], source: Dict[str, Any]) -> None:
        for key, value in source.items():
            if isinstance(value, dict) and isinstance(target.get(key), dict):
                DetectorConfig._merge(target[key], value)
            else:
                target[key] = value

    @classmethod
    def from_file(cls, path: str) -> "DetectorConfig":
        if path and os.path.isfile(path):
            with open(path, "r", encoding="utf-8") as fh:
                return cls(json.load(fh))
        return cls()

    def __getitem__(self, key: str) -> Any:
        return self.values[key]

    def get(self, key: str, default: Any = None) -> Any:
        return self.values.get(key, default)

    def to_dict(self) -> Dict[str, Any]:
        return json.loads(json.dumps(self.values))


# --------------------------------------------------------------------------- #
# Kamera-Thread
# --------------------------------------------------------------------------- #

class CameraWorker(threading.Thread):
    """
    Ein Thread pro Kamera. Der aktuellste Frame liegt immer in ``_latest``,
    zusätzlich wird ein kleiner Ringpuffer gefüllt (für z. B. Burst-Analyse).
    """

    def __init__(
        self,
        camera_id: str,
        source: Any,
        cfg: DetectorConfig,
        serial: Optional[str] = None,
        exposure: int = -6,
        gain: int = 0,
    ) -> None:
        super().__init__(name=f"cam-{camera_id}", daemon=True)
        self.camera_id = camera_id
        self.source = source
        self.serial = serial
        self.exposure = exposure
        self.gain = gain
        self.cfg = cfg

        self._cap: Optional[cv2.VideoCapture] = None
        self._lock = threading.RLock()
        self._frames: Deque[np.ndarray] = deque(maxlen=int(cfg["ring_size"]))
        self._latest: Optional[np.ndarray] = None
        self._frame_seq = 0
        self._running = threading.Event()
        self._failures = 0
        self._black_frames = 0
        self.info: Dict[str, Any] = {
            "id": camera_id,
            "source": str(source),
            "serial": serial,
            "opened": False,
            "fourcc": "",
            "width": 0,
            "height": 0,
            "fps": 0.0,
        }

    # -- Öffnen / Konfigurieren ------------------------------------------- #

    def _backend_constant(self) -> Optional[int]:
        backend = str(self.cfg["backend"]).upper()
        if backend == "DSHOW":
            return cv2.CAP_DSHOW
        if backend == "MSMF":
            return cv2.CAP_MSMF
        if backend == "V4L2":
            return getattr(cv2, "CAP_V4L2", None)
        return None  # OpenCV automatisch wählen lassen

    def _open(self) -> Optional[cv2.VideoCapture]:
        source = self.source
        if isinstance(source, str) and source.isdigit():
            source = int(source)

        backend = self._backend_constant()
        if backend is None:
            cap = cv2.VideoCapture(source)
        else:
            cap = cv2.VideoCapture(source, backend)
        if not cap.isOpened():
            cap.release()
            return None

        # --- zwingend: MJPG, 1280x720, 30 FPS -----------------------------
        fourcc_code = cv2.VideoWriter_fourcc(*str(self.cfg["fourcc"]))
        cap.set(cv2.CAP_PROP_FOURCC, fourcc_code)
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, int(self.cfg["width"]))
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, int(self.cfg["height"]))
        cap.set(cv2.CAP_PROP_FPS, float(self.cfg["fps"]))

        # --- manuelle Belichtung / Weißabgleich --------------------------
        # Nur anwenden, wenn ausdrücklich gewünscht. Diese Werte überleben
        # das Schließen der Kamera im DirectShow-Treiber und haben bei
        # autodarts-desktop zu dauerhaftem "takeout in progress" geführt.
        if bool(self.cfg.get("set_camera_controls", False)):
            # Bei vielen UVC-Cams bedeutet 0.25 = manuell, 0.75 = automatisch.
            auto_prop = getattr(cv2, "CAP_PROP_AUTO_EXPOSURE", None)
            if auto_prop is not None:
                cap.set(auto_prop, 0.25)  # Auto-Exposure AUS
            cap.set(cv2.CAP_PROP_EXPOSURE, float(self.exposure))  # Shutter
            cap.set(cv2.CAP_PROP_GAIN, float(self.gain))
            auto_wb = getattr(cv2, "CAP_PROP_AUTO_WB", None)
            wb_temp = getattr(cv2, "CAP_PROP_WB_TEMPERATURE", None)
            if auto_wb is not None:
                cap.set(auto_wb, 0)  # Auto-White-Balance AUS
            if wb_temp is not None:
                cap.set(wb_temp, 5000.0)
            cap.set(cv2.CAP_PROP_BRIGHTNESS, 50.0)
            cap.set(cv2.CAP_PROP_CONTRAST, 50.0)
            cap.set(cv2.CAP_PROP_FOCUS, 0.0)

        # Einige OV9732-Modelle kommen sehr dunkel aus der Kamera, obwohl der
        # Shutter manuell gesetzt ist. Nur mit explizit aktivierten Controls.
        if bool(self.cfg.get("auto_level", False)) and bool(
            self.cfg.get("set_camera_controls", False)
        ):
            target = float(self.cfg.get("target_luma", 120.0))
            ladder = [-8.0, -6.0, -4.0, -2.0, 0.0]
            start = float(self.exposure)
            candidates = [start] + [value for value in ladder if value != start]
            best: Optional[Tuple[float, float]] = None
            for value in candidates:
                cap.set(cv2.CAP_PROP_EXPOSURE, value)
                for _ in range(2):  # Umschalt-Frames verwerfen
                    cap.read()
                samples: List[float] = []
                for _ in range(3):
                    ok, sample = cap.read()
                    if ok and sample is not None:
                        samples.append(float(np.mean(cv2.cvtColor(sample, cv2.COLOR_BGR2GRAY))))
                if not samples:
                    continue
                luma = float(np.mean(samples))
                if best is None or abs(luma - target) < abs(best[1] - target):
                    best = (value, luma)
                if 90.0 <= luma <= 170.0:
                    break
            if best is not None:
                cap.set(cv2.CAP_PROP_EXPOSURE, best[0])
                self.exposure = int(best[0])
                self.info["auto_level"] = {
                    "exposure": int(best[0]),
                    "luma": round(best[1], 1),
                }

        # Tatsächlich gesetzte Werte zurücklesen (für Diagnose/UI)
        code = int(cap.get(cv2.CAP_PROP_FOURCC))
        fourcc = "".join(chr((code >> (8 * i)) & 0xFF) for i in range(4))
        self.info.update(
            {
                "opened": True,
                "fourcc": fourcc,
                "width": int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)),
                "height": int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT)),
                "fps": float(cap.get(cv2.CAP_PROP_FPS)),
                "backend": cap.getBackendName(),
                "exposure": float(cap.get(cv2.CAP_PROP_EXPOSURE)),
                "gain": float(cap.get(cv2.CAP_PROP_GAIN)),
            }
        )
        if fourcc.strip() and fourcc.upper() != str(self.cfg["fourcc"]).upper():
            print(f"[WARN] {self.camera_id}: FourCC={fourcc!r} statt MJPG")
        return cap

    # -- Thread-Loop ------------------------------------------------------- #

    def run(self) -> None:
        self._running.set()
        while self._running.is_set():
            if self._cap is None:
                self._cap = self._open()
                if self._cap is None:
                    time.sleep(float(self.cfg["reconnect_delay"]))
                    continue

            ok, frame = self._cap.read()
            if ok and frame is not None:
                self._failures = 0
                # Tote USB-Kamera erkennen: Nach kurzzeitigem Abstecken
                # liefert DirectShow erfolgreich Frames, aber komplett
                # schwarz (max == 0). Handle schliessen und neu oeffnen,
                # statt fuer immer Schwarz zu liefern.
                if frame.size and int(frame.max()) == 0:
                    self._black_frames += 1
                    if self._black_frames >= 30:
                        print(
                            f"[WARN] {self.camera_id}: 30 schwarze Frames "
                            "in Folge - oeffne Kamera neu"
                        )
                        self.info["opened"] = False
                        self._cap.release()
                        self._cap = None
                        self._black_frames = 0
                        time.sleep(float(self.cfg["reconnect_delay"]))
                    else:
                        time.sleep(0.01)
                    continue
                self._black_frames = 0
                with self._lock:
                    self._latest = frame
                    self._frames.append(frame)
                    self._frame_seq += 1
            else:
                self._failures += 1
                if self._failures >= 5:
                    self.info["opened"] = False
                    self._cap.release()
                    self._cap = None
                    self._failures = 0
                    time.sleep(float(self.cfg["reconnect_delay"]))
                else:
                    time.sleep(0.01)

    def stop(self) -> None:
        self._running.clear()
        if self._cap is not None:
            self._cap.release()
            self._cap = None
        self.info["opened"] = False

    # -- Frame-Zugriff ----------------------------------------------------- #

    def latest(self) -> Optional[np.ndarray]:
        with self._lock:
            return self._latest.copy() if self._latest is not None else None

    def frame_seq(self) -> int:
        """Fortlaufender Zähler nur für tatsächlich neue Kamera-Frames."""
        with self._lock:
            return self._frame_seq

    def ring(self) -> List[np.ndarray]:
        with self._lock:
            return list(self._frames)

    def jpeg(self, quality: Optional[int] = None) -> Optional[bytes]:
        frame = self.latest()
        if frame is None:
            return None
        q = int(quality or self.cfg["jpeg_quality"])
        ok, buffer = cv2.imencode(".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), q])
        return buffer.tobytes() if ok else None

    @staticmethod
    def _probe_backend(cfg: DetectorConfig) -> Optional[int]:
        backend = str(cfg["backend"]).upper()
        if backend == "DSHOW":
            return cv2.CAP_DSHOW
        if backend == "MSMF":
            return cv2.CAP_MSMF
        if backend == "V4L2":
            return getattr(cv2, "CAP_V4L2", None)
        return None

    @staticmethod
    def probe(max_index: int = 8, backend: Optional[int] = None) -> List[Dict[str, Any]]:
        """Findet verfügbare Kameras und liest ggf. die Seriennummer aus."""
        results: List[Dict[str, Any]] = []
        serial_prop = getattr(cv2, "CAP_PROP_SERIAL_NUMBER", None)
        for index in range(max_index):
            cap = cv2.VideoCapture(index) if backend is None else cv2.VideoCapture(index, backend)
            if not cap.isOpened():
                cap.release()
                continue
            serial: Optional[str] = None
            if serial_prop is not None:
                try:
                    value = cap.get(serial_prop)
                    if value and int(value) != 0:
                        serial = str(value)
                except Exception:
                    serial = None
            results.append(
                {
                    "index": index,
                    "serial": serial,
                    "backend": cap.getBackendName(),
                    "width": int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)),
                    "height": int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT)),
                    "fps": float(cap.get(cv2.CAP_PROP_FPS)),
                }
            )
            cap.release()
        return results

    @classmethod
    def probe_with_config(
        cls, cfg: DetectorConfig, max_index: int = 8
    ) -> List[Dict[str, Any]]:
        """Probt Kameras mit exakt der konfigurierten Auflösung/Codec-Kombination."""
        backend = cls._probe_backend(cfg)
        fourcc_code = cv2.VideoWriter_fourcc(*str(cfg["fourcc"]))
        results: List[Dict[str, Any]] = []
        for index in range(max_index):
            cap = (
                cv2.VideoCapture(index, backend)
                if backend is not None
                else cv2.VideoCapture(index)
            )
            if not cap.isOpened():
                cap.release()
                continue
            cap.set(cv2.CAP_PROP_FOURCC, fourcc_code)
            cap.set(cv2.CAP_PROP_FRAME_WIDTH, int(cfg["width"]))
            cap.set(cv2.CAP_PROP_FRAME_HEIGHT, int(cfg["height"]))
            cap.set(cv2.CAP_PROP_FPS, float(cfg["fps"]))
            code = int(cap.get(cv2.CAP_PROP_FOURCC))
            fourcc = "".join(chr((code >> (8 * i)) & 0xFF) for i in range(4))
            results.append(
                {
                    "index": index,
                    "serial": None,
                    "backend": cap.getBackendName(),
                    "fourcc": fourcc,
                    "width": int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)),
                    "height": int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT)),
                    "fps": float(cap.get(cv2.CAP_PROP_FPS)),
                }
            )
            cap.release()
        return results


# --------------------------------------------------------------------------- #
# Kamera-Manager mit stabiler Zuordnung
# --------------------------------------------------------------------------- #

class CameraManager:
    """Verwaltet die drei CameraWorker und liefert die jeweils neuesten Frames."""

    def __init__(self, cfg: DetectorConfig) -> None:
        self.cfg = cfg
        self.workers: Dict[str, CameraWorker] = {}
        # Nur proben, wenn tatsächlich eine Seriennummer aufgelöst werden muss.
        needs_probe = any(spec.get("serial") for spec in cfg["cameras"])
        devices = (
            CameraWorker.probe()
            if needs_probe and str(cfg["backend"]).upper() == "AUTO"
            else []
        )

        for spec in cfg["cameras"]:
            source = spec.get("source", 0)
            serial = spec.get("serial")
            if serial:
                # Stabile Zuordnung über Seriennummer: Index zur Laufzeit auflösen
                for device in devices:
                    if device.get("serial") == str(serial):
                        source = device["index"]
                        break
            worker = CameraWorker(
                camera_id=str(spec["id"]),
                source=source,
                cfg=cfg,
                serial=serial,
                exposure=int(spec.get("exposure", -6)),
                gain=int(spec.get("gain", 0)),
            )
            self.workers[worker.camera_id] = worker

    def start(self) -> None:
        for worker in self.workers.values():
            if not worker.is_alive():
                worker.start()

    def stop(self) -> None:
        for worker in self.workers.values():
            worker.stop()
        for worker in self.workers.values():
            if worker.is_alive():
                worker.join(timeout=2.0)

    def frames(self) -> Dict[str, np.ndarray]:
        result: Dict[str, np.ndarray] = {}
        for camera_id, worker in self.workers.items():
            frame = worker.latest()
            if frame is not None:
                result[camera_id] = frame
        return result

    def jpeg(self, camera_id: str) -> Optional[bytes]:
        worker = self.workers.get(camera_id)
        return worker.jpeg() if worker else None

    def info(self) -> Dict[str, Dict[str, Any]]:
        return {camera_id: dict(worker.info) for camera_id, worker in self.workers.items()}


# --------------------------------------------------------------------------- #
# Kalibrierung (Homografie + optionale Entzerrung)
# --------------------------------------------------------------------------- #

@dataclass
class CameraCalibration:
    """Bildpunkt -> Board-mm Abbildung einer Kamera."""

    camera_id: str
    H: np.ndarray
    K: Optional[np.ndarray] = None
    dist: Optional[np.ndarray] = None
    name: str = ""

    def __post_init__(self) -> None:
        self.H = np.asarray(self.H, dtype=np.float64)
        self.inv_H = np.linalg.inv(self.H)
        if self.K is not None:
            self.K = np.asarray(self.K, dtype=np.float64)
        if self.dist is not None:
            self.dist = np.asarray(self.dist, dtype=np.float64)

    def undistort(self, frame: np.ndarray) -> np.ndarray:
        if self.K is None or self.dist is None:
            return frame
        return cv2.undistort(frame, self.K, self.dist)

    def pixel_to_board(self, u: float, v: float) -> Tuple[float, float]:
        point = np.array([[[float(u), float(v)]]], dtype=np.float64)
        mapped = cv2.perspectiveTransform(point, self.H)[0, 0]
        return float(mapped[0]), float(mapped[1])

    def board_to_pixel(self, x_mm: float, y_mm: float) -> Tuple[float, float]:
        point = np.array([[[float(x_mm), float(y_mm)]]], dtype=np.float64)
        mapped = cv2.perspectiveTransform(point, self.inv_H)[0, 0]
        return float(mapped[0]), float(mapped[1])

    def to_dict(self) -> Dict[str, Any]:
        return {
            "camera_id": self.camera_id,
            "homography": self.H.tolist(),
            "intrinsics": {
                "K": self.K.tolist() if self.K is not None else None,
                "dist": self.dist.tolist() if self.dist is not None else None,
            },
            "name": self.name,
        }


def detect_board(frame: np.ndarray) -> Dict[str, Any]:
    """
    Automatische Board-Erkennung: Mittelpunkt und äußerer Radius.

    Das Board hat konzentrische Ringe (Bull, Triple, Double). Wir suchen auf
    einem groben Raster nach der Position, an der möglichst viele Kanten genau
    auf diesen Radien liegen. Das ist deutlich robuster als ein einfacher
    Hough-Kreis, weil es die bekannte Board-Geometrie ausnutzt.

    Die Drehung lässt sich daraus nicht ableiten - dafür genügt ein Klick auf
    das 20-Feld (siehe ``DartDetector.auto_calibrate``).
    """
    small_w, small_h = 320, 180
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    small = cv2.resize(gray, (small_w, small_h))
    edges = cv2.Canny(small, 40, 120).astype(np.float32) / 255.0
    h, w = edges.shape
    angles = np.linspace(0.0, 2.0 * math.pi, 24, endpoint=False)
    ca, sa = np.cos(angles), np.sin(angles)

    best: Optional[Tuple[float, int, int, int]] = None
    for cy in range(30, h - 30, 4):
        for cx in range(30, w - 30, 4):
            for radius in range(45, 85, 2):
                score = 0.0
                for ring_radius, weight in (
                    (radius, 1.0),          # äußerer Double-Ring
                    (0.61 * radius, 0.7),   # Triple-Ring
                    (0.09 * radius, 0.5),   # Bull
                ):
                    xs = np.clip((cx + ring_radius * ca).astype(int), 0, w - 1)
                    ys = np.clip((cy + ring_radius * sa).astype(int), 0, h - 1)
                    score += float(edges[ys, xs].sum()) * weight
                if best is None or score > best[0]:
                    best = (score, cx, cy, radius)

    if best is None:
        raise ValueError("Board konnte nicht erkannt werden.")
    score, cx, cy, radius = best
    sx = float(frame.shape[1]) / small_w
    sy = float(frame.shape[0]) / small_h
    return {
        "center": [round(cx * sx, 1), round(cy * sy, 1)],
        "radius": round(radius * (sx + sy) / 2.0, 1),
        "score": round(score, 2),
        "confidence": round(min(1.0, score / 35.0), 2),
    }


# --------------------------------------------------------------------------- #
# Einfacher Tracker
# --------------------------------------------------------------------------- #

@dataclass
class Track:
    """Ein-Kamera-Spur eines Kandidaten (Dartspitze)."""

    u: float
    v: float
    age: int = 1
    misses: int = 0
    uid: int = 0
    hist_u: List[float] = field(default_factory=list)
    hist_v: List[float] = field(default_factory=list)
    stable_latched: bool = False

    @property
    def confidence(self) -> float:
        return min(1.0, 0.4 + 0.1 * self.age)


# --------------------------------------------------------------------------- #
# Detektions-Pipeline
# --------------------------------------------------------------------------- #

class DartDetector:
    """
    Hauptklasse. Aufrufbeispiel::

        repo = DartsRepository("darts_local.db")
        cfg = DetectorConfig.from_file("config/vision.json")
        detector = DartDetector(
            cfg,
            repository=repo,
            on_dart=lambda payload: print("Wurf", payload),
            on_event=lambda kind, payload: print(kind, payload),
        )
        detector.start()
        detector.capture_baseline()
        # ... Kalibrierung pro Kamera ...
        detector.stop()
    """

    def __init__(
        self,
        cfg: Optional[DetectorConfig] = None,
        repository: Any = None,
        on_dart: Optional[Callable[[Dict[str, Any]], None]] = None,
        on_event: Optional[Callable[[str, Dict[str, Any]], None]] = None,
        on_frame: Optional[Callable[[str, np.ndarray], None]] = None,
    ) -> None:
        self.cfg = cfg or DetectorConfig()
        self.repository = repository
        self.on_dart = on_dart
        self.on_event = on_event
        self.on_frame = on_frame

        self.manager = CameraManager(self.cfg)
        self.calibrations: Dict[str, CameraCalibration] = {}
        self._load_saved_calibrations()

        self._running = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._baselines: Dict[str, np.ndarray] = {}
        self._baseline_std: Dict[str, np.ndarray] = {}
        self._baseline_buffer: Dict[str, List[np.ndarray]] = {}
        self._warmup_counts: Dict[str, int] = {}
        self._recent_gray: Dict[str, Deque[np.ndarray]] = {}
        self._prev_gray: Dict[str, np.ndarray] = {}
        self._roi_origin: Dict[str, Tuple[int, int]] = {}
        self._last_seen_seq: Dict[str, int] = {}
        self._tracks: Dict[str, List[Track]] = {}
        self._confirmed: Dict[str, List[Track]] = {}
        # Spuren, die zu bereits gewerteten Darts gehören. Ein Wurf-Durchgang
        # besteht aus drei Darts, die im Board stecken bleiben.
        self._used_tracks: Dict[str, set] = {}
        self._scored_points: List[Tuple[float, float]] = []
        # Dart-Zaehler fuer die aktuelle Board-Belegung (Turn). Nach drei
        # Darts (oder nach Turn-Ende durch die Engine) wird erst wieder
        # gewertet, wenn alle Darts entnommen wurden.
        self._occupancy_throws = 0
        self._awaiting_takeout = False
        self._track_seq = 0
        # Letztes analysiertes Graubild je Kamera + Referenz (Stand beim
        # letzten gewerteten Dart) fuer den Diff-Fallback (neue Pixel).
        self._last_gray: Dict[str, np.ndarray] = {}
        self._reference_gray: Dict[str, np.ndarray] = {}
        self._last_reference_points: List[Tuple[str, int, float, float, float]] = []
        # Zurueckgenommene Punkte: derselbe physische Dart wird nicht erneut
        # gewertet, solange er steckt (erst nach dem Entnehmen frei).
        self._suppressed_points: List[Tuple[float, float]] = []
        self._state_calls = 0
        self._motion_levels: Dict[str, float] = {}
        self._candidate_counts: Dict[str, int] = {}
        self._luma_levels: Dict[str, float] = {}
        self._mask_fractions: Dict[str, float] = {}
        self._hand_fractions: Dict[str, float] = {}
        self._hand_streak = 0
        self._hand_takeout = False
        self._hand_clear_streak = 0
        self._ref_pending: Optional[Tuple[float, float]] = None
        self._ref_pending_count = 0
        self._last_score_call = 0
        self._score_track_watermark = 0
        self._awaiting_since_call = 0
        self._awaiting_was = False
        self._prev_last_gray: Dict[str, np.ndarray] = {}
        self._tracking_since = 0
        self._bad_motion_streaks: Dict[str, int] = {}

        self.state = "IDLE"  # IDLE | TRACKING | STUCK
        self._stable_streak = 0
        self._empty_streak = 0
        self._removal_streak = 0
        self._tips_gone_streak = 0
        self._cooldown = 0
        self._frame_counter = 0
        self._last_dart: Optional[Dict[str, Any]] = None

    # -- Kalibrierungs-Persistenz ----------------------------------------- #

    def _load_saved_calibrations(self) -> None:
        if self.repository is None or not self.cfg.get("use_repository", True):
            return
        try:
            for camera_id in self.manager.workers:
                profile = self.repository.get_calibration(camera_id)
                if profile is None:
                    continue
                H = np.asarray(profile.homography, dtype=np.float64)
                intrinsics = dict(profile.intrinsics or {})
                K = np.asarray(intrinsics["K"]) if intrinsics.get("K") else None
                dist = np.asarray(intrinsics["dist"]) if intrinsics.get("dist") else None
                self.calibrations[camera_id] = CameraCalibration(
                    camera_id, H, K, dist, profile.name or ""
                )
        except Exception as exc:  # DB nicht verfügbar -> rein lokal weiterlaufen
            print(f"[WARN] Kalibrierungen konnten nicht geladen werden: {exc}")

    def add_calibration(
        self,
        camera_id: str,
        image_points: Sequence[Sequence[float]],
        board_points: Optional[Sequence[Sequence[float]]] = None,
        intrinsics: Optional[Dict[str, Any]] = None,
        name: str = "",
        persist: bool = True,
    ) -> Dict[str, Any]:
        """
        Berechnet die Homografie aus 4 (oder mehr) Referenzpunkten.

        Standard-Boardpunkte (im Uhrzeigersinn):
            (0, 170), (170, 0), (0, -170), (-170, 0)
        Die Reihenfolge muss zu den image_points passen.
        """
        src = np.asarray(image_points, dtype=np.float32)
        if board_points is None:
            dst = np.asarray(
                [(0.0, 170.0), (170.0, 0.0), (0.0, -170.0), (-170.0, 0.0)],
                dtype=np.float32,
            )
        else:
            dst = np.asarray(board_points, dtype=np.float32)
        if src.shape != dst.shape or src.shape[0] < 4:
            raise ValueError("Mindestens 4 passende Referenzpunktpaare erforderlich.")

        if src.shape[0] == 4:
            H = cv2.getPerspectiveTransform(src, dst)
        else:
            H, _ = cv2.findHomography(src, dst, cv2.RANSAC, 3.0)
        if H is None:
            raise RuntimeError("Homografie konnte nicht berechnet werden.")

        info = dict(intrinsics or {})
        K = np.asarray(info["K"]) if info.get("K") else None
        dist = np.asarray(info["dist"]) if info.get("dist") else None
        calibration = CameraCalibration(camera_id, H, K, dist, name)
        self.calibrations[camera_id] = calibration

        if persist and self.repository is not None:
            try:
                self.repository.save_calibration(
                    camera_id, calibration.H.tolist(), info, name
                )
            except Exception as exc:
                print(f"[WARN] Kalibrierung nicht gespeichert: {exc}")

        payload = calibration.to_dict()
        self._emit("calibration_saved", payload)
        return payload

    def refine_calibration(
        self, camera_id: str, frame: Optional[np.ndarray] = None, persist: bool = True
    ) -> Dict[str, Any]:
        """Verfeinert die Homografie an vielen Ringpunkten (wie autodarts).

        Board-Punkte auf Doppel-/Triple-Ring werden ins Bild projiziert und
        entlang der Radialrichtung zur staerksten Kante gesnappt (Ringdraht).
        Die Homografie wird aus allen Kanten neu gefittet und nur angewendet,
        wenn der mittlere Projektionsfehler sinkt.
        """
        calib = self.calibrations.get(camera_id)
        if calib is None:
            raise ValueError(f"Keine Kalibrierung fuer {camera_id} vorhanden.")
        frame = frame if frame is not None else self.latest_frame(camera_id)
        if frame is None:
            raise RuntimeError("Kein Kamerabild verfügbar.")
        frame = calib.undistort(frame)
        gray = (
            cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY) if frame.ndim == 3 else frame
        )
        bull_u, bull_v = calib.board_to_pixel(0.0, 0.0)

        samples: List[Tuple[float, float]] = []
        for radius in (99.0, 107.0, 162.0, 170.0):
            for k in range(36):
                angle = math.radians(k * 10)
                samples.append((radius * math.sin(angle), radius * math.cos(angle)))

        points: List[Tuple[float, float, float, float, float, float]] = []
        for bx, by in samples:
            u, v = calib.board_to_pixel(bx, by)
            du, dv = u - bull_u, v - bull_v
            norm = math.hypot(du, dv)
            if norm < 1e-6:
                continue
            points.append((bx, by, u, v, du / norm, dv / norm))
        if not points:
            raise RuntimeError("Keine Ringpunkte projizierbar.")

        ts = np.arange(-12.0, 13.0, 1.0)
        map_x = np.empty((len(points), len(ts)), dtype=np.float32)
        map_y = np.empty((len(points), len(ts)), dtype=np.float32)
        for i, (_bx, _by, u, v, du, dv) in enumerate(points):
            map_x[i] = u + ts * du
            map_y[i] = v + ts * dv
        profiles = cv2.remap(
            gray,
            map_x,
            map_y,
            cv2.INTER_LINEAR,
            borderMode=cv2.BORDER_CONSTANT,
            borderValue=0,
        ).astype(np.float64)
        grads = np.abs(np.gradient(profiles, axis=1))
        strengths = grads.max(axis=1)
        threshold = max(12.0, float(np.percentile(strengths, 40)))
        height, width = gray.shape

        kept_board: List[Tuple[float, float]] = []
        kept_img: List[Tuple[float, float]] = []
        for i, (bx, by, u, v, du, dv) in enumerate(points):
            if strengths[i] < threshold:
                continue
            j = int(np.argmax(grads[i]))
            offset = 0.0
            if 0 < j < len(ts) - 1:
                g0, g1, g2 = grads[i, j - 1], grads[i, j], grads[i, j + 1]
                denom = g0 - 2.0 * g1 + g2
                if denom != 0:
                    offset = float(np.clip(0.5 * (g0 - g2) / denom, -1.0, 1.0))
            t = float(ts[j] + offset)
            su, sv = u + t * du, v + t * dv
            if not (5 <= su < width - 5 and 5 <= sv < height - 5):
                continue
            kept_board.append((bx, by))
            kept_img.append((su, sv))
        if len(kept_board) < 40:
            raise RuntimeError(
                f"Nur {len(kept_board)} Ringkanten gefunden (mind. 40 nötig)."
            )

        src = np.asarray(kept_board, dtype=np.float32)
        dst = np.asarray(kept_img, dtype=np.float32)
        h_b2p, _status = cv2.findHomography(src, dst, cv2.RANSAC, 2.0)
        if h_b2p is None:
            raise RuntimeError("Homografie-Fit aus Ringpunkten fehlgeschlagen.")
        new_h = np.linalg.inv(np.asarray(h_b2p, dtype=np.float64))

        def mean_error(homography: np.ndarray) -> float:
            pixels = np.asarray(kept_img, dtype=np.float64).reshape(-1, 1, 2)
            mapped = cv2.perspectiveTransform(pixels, homography).reshape(-1, 2)
            targets = np.asarray(kept_board, dtype=np.float64)
            return float(np.mean(np.hypot(mapped[:, 0] - targets[:, 0], mapped[:, 1] - targets[:, 1])))

        error_before = mean_error(calib.H)
        error_after = mean_error(new_h)
        applied = error_after < error_before
        if applied:
            refined = CameraCalibration(
                camera_id, new_h, calib.K, calib.dist, calib.name
            )
            self.calibrations[camera_id] = refined
            if persist and self.repository is not None:
                try:
                    self.repository.save_calibration(
                        camera_id,
                        refined.H.tolist(),
                        refined.to_dict()["intrinsics"],
                        calib.name,
                    )
                except Exception as exc:
                    print(f"[WARN] Kalibrierung nicht gespeichert: {exc}")
            self._emit("calibration_saved", refined.to_dict())
        return {
            "camera_id": camera_id,
            "ok": True,
            "applied": applied,
            "points": len(kept_board),
            "error_before_mm": round(error_before, 2),
            "error_after_mm": round(error_after, 2),
        }

    def quick_calibrate(
        self,
        camera_id: str,
        center: Sequence[float],
        outer_point: Sequence[float],
        name: str = "",
        persist: bool = True,
    ) -> Dict[str, Any]:
        """Schnellkalibrierung mit zwei Klicks: Bull und 20-Feld.

        Der Abstand Bull → 20 entspricht dem Board-Außenradius (170 mm), die
        Richtung legt die Drehung fest. Daraus lassen sich die vier
        Referenzpunkte exakt berechnen - robuster als jede Bildanalyse.
        """
        cx, cy = float(center[0]), float(center[1])
        ox, oy = float(outer_point[0]), float(outer_point[1])
        dx, dy = ox - cx, oy - cy
        radius = math.hypot(dx, dy)
        if radius < 20.0:
            raise ValueError("Klicks liegen zu nah beieinander (mind. 20 px Abstand).")
        angle = math.atan2(dx, -dy)  # 0 = 20-Feld oben, CW
        image_points: List[List[float]] = []
        for degrees in (0.0, 90.0, 180.0, 270.0):
            a = angle + math.radians(degrees)
            image_points.append([
                round(cx + radius * math.sin(a), 1),
                round(cy - radius * math.cos(a), 1),
            ])
        calibration = self.add_calibration(
            camera_id,
            image_points,
            name=name or f"{camera_id}-quick",
            persist=persist,
        )
        return {
            **calibration,
            "points": image_points,
            "center": [cx, cy],
            "radius": round(radius, 1),
            "angle_deg": round(math.degrees(angle), 1),
        }

    def auto_calibrate(
        self,
        camera_id: str,
        frame: np.ndarray,
        orientation: Optional[Sequence[float]] = None,
        persist: bool = True,
    ) -> Dict[str, Any]:
        """Ein-Klick-Kalibrierung: Board erkennen und Homografie ableiten.

        ``orientation`` ist ein Klick auf das 20-Feld. Ohne diesen Klick wird
        angenommen, dass 20 im Bild oben liegt - das stimmt je nach Kamera-
        montage nicht immer, deshalb ist der Klick empfohlen.
        """
        detection = detect_board(frame)
        cx, cy = detection["center"]
        radius = detection["radius"]
        if radius < 20.0:
            raise ValueError("Board-Radius unrealistisch klein - bitte manuell kalibrieren.")

        angle = 0.0
        if orientation is not None and len(orientation) >= 2:
            dx = float(orientation[0]) - cx
            dy = float(orientation[1]) - cy
            if math.hypot(dx, dy) > 5.0:
                angle = math.atan2(dx, -dy)

        image_points: List[List[float]] = []
        for degrees in (0.0, 90.0, 180.0, 270.0):
            a = angle + math.radians(degrees)
            image_points.append([
                round(cx + radius * math.sin(a), 1),
                round(cy - radius * math.cos(a), 1),
            ])

        calibration = self.add_calibration(
            camera_id,
            image_points,
            name=f"{camera_id}-auto",
            persist=persist,
        )
        return {
            **calibration,
            "points": image_points,
            "detection": detection,
            "orientation_used": orientation is not None,
        }

    def load_calibration(
        self,
        camera_id: str,
        homography: Sequence[Sequence[float]],
        intrinsics: Optional[Dict[str, Any]] = None,
        name: str = "",
    ) -> None:
        info = dict(intrinsics or {})
        K = np.asarray(info["K"]) if info.get("K") else None
        dist = np.asarray(info["dist"]) if info.get("dist") else None
        self.calibrations[camera_id] = CameraCalibration(
            camera_id, np.asarray(homography), K, dist, name
        )

    # -- Lebenszyklus ------------------------------------------------------ #

    def start(self) -> None:
        if self._running.is_set():
            return
        self.manager.start()
        self._running.set()
        self._thread = threading.Thread(
            target=self._loop, name="dart-detector", daemon=True
        )
        self._thread.start()
        self._emit("detector_started", {"cameras": list(self.manager.workers)})

    def stop(self) -> None:
        self._running.clear()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=3.0)
        self.manager.stop()
        self._emit("detector_stopped", {})

    def capture_baseline(self) -> None:
        """Hintergrund neu lernen (bij laufendem Board ohne Dart)."""
        self._baseline_buffer.clear()
        self._baselines.clear()
        self._baseline_std.clear()
        self._warmup_counts.clear()
        self._recent_gray.clear()
        self._prev_gray.clear()
        self._last_seen_seq.clear()
        self._reference_gray.clear()
        self._emit("baseline_started", {})

    def reset(self) -> None:
        """Zustandsmaschine und Tracker manuell zurücksetzen."""
        self._tracks.clear()
        self._confirmed.clear()
        self._used_tracks.clear()
        self._scored_points.clear()
        self._suppressed_points.clear()
        self._occupancy_throws = 0
        self._awaiting_takeout = False
        self._reference_gray = {
            cid: gray.copy()
            for cid, gray in self._last_gray.items()
            if gray is not None
        }
        self._stable_streak = 0
        self._empty_streak = 0
        self._removal_streak = 0
        self._tips_gone_streak = 0
        self._cooldown = 0
        self.state = "IDLE"
        self._last_dart = None
        self._emit("reset", {"reason": "manual"})

    def status(self) -> Dict[str, Any]:
        return {
            "state": self.state,
            "cameras": self.manager.info(),
            "calibrated": sorted(self.calibrations),
            "motion": {k: round(v, 2) for k, v in self._motion_levels.items()},
            "last_dart": self._last_dart,
            "cooldown": self._cooldown,
            "debug": self.debug(),
        }

    def debug(self) -> Dict[str, Any]:
        """Diagnosewerte für UI/API - ohne interne Objekte nach außen zu geben."""
        return {
            "baseline_ready": sorted(self._baselines),
            "baseline_progress": {
                camera_id: len(self._baseline_buffer.get(camera_id, []))
                for camera_id in self.manager.workers
            },
            "luma": {k: round(v, 1) for k, v in self._luma_levels.items()},
            "candidates": dict(self._candidate_counts),
            "tracks": {
                camera_id: [
                    {
                        "u": round(track.u, 1),
                        "v": round(track.v, 1),
                        "age": track.age,
                        "misses": track.misses,
                        "uid": track.uid,
                        "jitter_px": round(
                            max(
                                max(track.hist_u[-int(self.cfg["stable_frames"]):])
                                - min(track.hist_u[-int(self.cfg["stable_frames"]):]),
                                max(track.hist_v[-int(self.cfg["stable_frames"]):])
                                - min(track.hist_v[-int(self.cfg["stable_frames"]):]),
                            )
                            if len(track.hist_u) >= 2
                            else 0.0,
                            1,
                        ),
                        "latched": track.stable_latched,
                    }
                    for track in tracks
                ]
                for camera_id, tracks in self._tracks.items()
            },
            "confirmed": {
                camera_id: len(tracks)
                for camera_id, tracks in self._confirmed.items()
            },
            "used": {
                camera_id: len(uids) for camera_id, uids in self._used_tracks.items()
            },
            "scored_points": [
                {"x": round(x, 1), "y": round(y, 1)}
                for x, y in self._scored_points
            ],
            "reference_points": [
                {"camera_id": c, "x": round(x, 1), "y": round(y, 1)}
                for c, _uid, x, y, _conf in self._last_reference_points
            ],
            "occupancy_throws": self._occupancy_throws,
            "awaiting_takeout": self._awaiting_takeout,
            "stable_streak": self._stable_streak,
            "empty_streak": self._empty_streak,
            "removal_streak": self._removal_streak,
            "mask_fractions": {
                k: round(v, 4) for k, v in self._mask_fractions.items()
            },
            "hand_fractions": {
                k: round(v, 4) for k, v in self._hand_fractions.items()
            },
            "hand_takeout": self._hand_takeout,
        }

    def frame_jpeg(self, camera_id: str) -> Optional[bytes]:
        return self.manager.jpeg(camera_id)

    def latest_frame(self, camera_id: str) -> Optional[np.ndarray]:
        worker = self.manager.workers.get(camera_id)
        return worker.latest() if worker is not None else None

    def board_view(
        self,
        size: int = 1024,
        camera_id: Optional[str] = None,
        frames: Optional[Dict[str, np.ndarray]] = None,
    ) -> Optional[bytes]:
        """Frontalansicht des Boards aus den Kameras (wie bei autodarts).

        Jede Kamera wird ueber ihre Homografie in die Boardebene entzerrt.
        Ohne ``camera_id`` bildet die Kamera mit der besten Aufloesung die
        Basis; die anderen fuellen nur Luecken ausserhalb ihres Bildbereichs.
        Ein Mittelwert aller Warps wuerde durch kleine Homografie-Fehler
        der Einzelkameras alles verwischen. Gewertete Darts werden als
        nummerierte Marker eingezeichnet.
        """

        def sharpness(calib: CameraCalibration) -> float:
            # Pixel pro mm in der am staerksten gestauchten Richtung an der
            # Board-Mitte: hoeher = weniger Verzerrung/unschaerferes Bild.
            try:
                col_x = (
                    np.asarray(calib.board_to_pixel(10.0, 0.0))
                    - np.asarray(calib.board_to_pixel(-10.0, 0.0))
                ) / 20.0
                col_y = (
                    np.asarray(calib.board_to_pixel(0.0, 10.0))
                    - np.asarray(calib.board_to_pixel(0.0, -10.0))
                ) / 20.0
                jac = np.column_stack([col_x, col_y])
                return float(np.linalg.svd(jac, compute_uv=False).min())
            except Exception:
                return 0.0

        # Nur die Scheibe mit Zahlenring fuellt das Bild (wie bei autodarts);
        # der Surround bleibt draussen, dafuer mehr Aufloesung auf dem Board.
        half = 242.0
        scale = size / (2.0 * half)
        to_image = np.array(
            [[scale, 0.0, size / 2.0], [0.0, -scale, size / 2.0], [0.0, 0.0, 1.0]],
            dtype=np.float64,
        )
        warps: List[Tuple[float, np.ndarray, np.ndarray]] = []
        camera_ids = [camera_id] if camera_id else list(self.calibrations)
        for cid in camera_ids:
            calib = self.calibrations.get(cid)
            if calib is None:
                continue
            frame = (frames or {}).get(cid) if frames else self.latest_frame(cid)
            if frame is None:
                continue
            frame = calib.undistort(frame)
            matrix = to_image @ calib.H
            warped = cv2.warpPerspective(
                frame, matrix, (size, size), flags=cv2.INTER_CUBIC
            )
            mask = (
                cv2.warpPerspective(
                    np.full(frame.shape[:2], 255, dtype=np.uint8), matrix, (size, size)
                )
                > 127
            )
            warps.append((sharpness(calib), warped, mask))
        if not warps:
            return None
        warps.sort(key=lambda item: item[0], reverse=True)
        image = warps[0][1].copy()
        filled = warps[0][2].copy()
        for _score, warped, mask in warps[1:]:
            take = mask & ~filled
            image[take] = warped[take]
            filled |= mask
        image[~filled] = (24, 24, 24)
        # Leichtes Nachschaerfen gegen die Interpolation beim Entzerren.
        blur = cv2.GaussianBlur(image, (0, 0), 2)
        image = cv2.addWeighted(image, 1.5, blur, -0.5, 0)
        # Nur die Scheibe zeigen (wie bei autodarts): Surround/Ecken
        # abdunkeln und leuchtenden Ring um die Scheibe ziehen.
        cx = cy = size / 2.0
        yy, xx = np.mgrid[0:size, 0:size]
        dist = np.hypot(xx - cx, yy - cy)
        image[dist > 230.0 * scale] = (8, 10, 14)
        ring_color = (0, 190, 255) if self._awaiting_takeout else (0, 215, 110)
        ring_layer = np.zeros_like(image)
        cv2.circle(
            ring_layer, (int(cx), int(cy)), int(round(228.0 * scale)),
            ring_color, 3, cv2.LINE_AA,
        )
        ring_layer = cv2.GaussianBlur(ring_layer, (0, 0), 6)
        image = cv2.addWeighted(image, 1.0, ring_layer, 0.8, 0)
        cv2.circle(
            image, (int(cx), int(cy)), int(round(228.0 * scale)),
            ring_color, 2, cv2.LINE_AA,
        )
        for index, (x, y) in enumerate(list(self._scored_points), start=1):
            px = int(round(size / 2.0 + x * scale))
            py = int(round(size / 2.0 - y * scale))
            if not (0 <= px < size and 0 <= py < size):
                continue
            cv2.circle(image, (px, py), 17, (255, 255, 255), -1)
            cv2.circle(image, (px, py), 17, (0, 165, 255), 3)
            cv2.putText(
                image, str(index), (px - 8, py + 8),
                cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 0, 0), 2, cv2.LINE_AA,
            )
            # Label-Chip wie in der Autodarts-Ansicht (z. B. "T20 60").
            classified = classify_point(x, y)
            chip = f"{classified['label']} {classified['score']}"
            (tw, th), _baseline = cv2.getTextSize(
                chip, cv2.FONT_HERSHEY_SIMPLEX, 0.55, 2
            )
            x1, y1 = px + 24, py - 44
            x2, y2 = x1 + tw + 16, y1 + th + 18
            if x2 >= size:
                x1, x2 = px - 24 - (tw + 16), px - 24
            y1 = max(2, y1)
            y2 = y1 + th + 18
            cv2.rectangle(image, (x1, y1), (x2, y2), (20, 20, 20), -1)
            cv2.rectangle(image, (x1, y1), (x2, y2), (0, 200, 80), 2)
            cv2.putText(
                image, chip, (x1 + 8, y2 - 9),
                cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 2, cv2.LINE_AA,
            )
        ok, buffer = cv2.imencode(
            ".jpg", image, [int(cv2.IMWRITE_JPEG_QUALITY), 88]
        )
        return buffer.tobytes() if ok else None

    def auto_calibrate_all(
        self,
        orientations: Optional[Dict[str, Sequence[float]]] = None,
        only_missing: bool = True,
    ) -> Dict[str, Any]:
        """Automatische Kalibrierung aller verfügbaren Kameras.

        ``orientations`` kann pro Kamera einen Klick auf das 20-Feld enthalten.
        Ohne Klick wird 20 oben angenommen. Bereits kalibrierte Kameras werden
        übersprungen (``only_missing=True``), damit eine gute manuelle
        Kalibrierung nicht überschrieben wird.
        """
        orientations = orientations or {}
        results: Dict[str, Any] = {}
        errors: Dict[str, str] = {}
        for camera_id in self.manager.workers:
            if only_missing and camera_id in self.calibrations:
                results[camera_id] = {"skipped": "already_calibrated"}
                continue
            frame = self.latest_frame(camera_id)
            if frame is None:
                errors[camera_id] = "Kein Kamerabild verfügbar."
                continue
            try:
                results[camera_id] = self.auto_calibrate(
                    camera_id, frame, orientations.get(camera_id)
                )
                self._emit("auto_calibrated", {
                    "camera_id": camera_id,
                    "result": results[camera_id],
                })
            except Exception as exc:
                errors[camera_id] = str(exc)
                self._emit("error", {
                    "message": f"Auto-Kalibrierung {camera_id}: {exc}"
                })
        return {
            "ok": not errors,
            "calibrated": [cid for cid, r in results.items() if "skipped" not in r],
            "results": results,
            "errors": errors,
        }

    # -- Bildanalyse ------------------------------------------------------- #

    def _motion_and_candidates(
        self, camera_id: str, frame: np.ndarray
    ) -> Tuple[Optional[np.ndarray], List[Tuple[float, float]], float]:
        """Liefert (Maske, Kandidaten-Zentren, Bewegungslevel)."""
        # Nur der ROI-Ausschnitt (Board-Bereich) wird ausgewertet - spart
        # ~30 % Rechenzeit pro Frame und damit Sekunden Wartezeit pro Wurf.
        margin = float(self.cfg["roi_margin"])
        full_h, full_w = frame.shape[:2]
        x0, y0 = int(full_w * margin), int(full_h * margin)
        x1, y1 = int(full_w * (1 - margin)), int(full_h * (1 - margin))
        self._roi_origin[camera_id] = (x0, y0)
        gray_raw = cv2.cvtColor(frame[y0:y1, x0:x1], cv2.COLOR_BGR2GRAY)
        self._luma_levels[camera_id] = float(np.mean(gray_raw))
        self._mask_fractions[camera_id] = 0.0
        gray = cv2.GaussianBlur(gray_raw, (5, 5), 0)

        # PWM-gedimmte LEDs erzeugen im Rolling-Shutter-Bild wandernde dunkle
        # Baender. Exponentielles Mitteln ueber die letzten Frames unterdrueckt
        # dieses Flackern deutlich billiger als ein Median-Stapel (der die
        # Auswertung auf wenige FPS gedrueckt und damit Cooldowns auf
        # Sekunden verlaengert hat).
        window = max(1, int(self.cfg["temporal_median_frames"]))
        if window > 1:
            prev = self._prev_gray.get(camera_id)
            self._prev_gray[camera_id] = gray
            if prev is not None and prev.shape == gray.shape:
                alpha = 2.0 / (window + 1.0)
                gray = cv2.addWeighted(gray, alpha, prev, 1.0 - alpha, 0)

        self._last_gray[camera_id] = gray

        # Baseline lernen (erste N Frames nach kurzem Warmup)
        buffer = self._baseline_buffer.setdefault(camera_id, [])
        if camera_id not in self._baselines:
            warmup = int(self.cfg["baseline_warmup"])
            seen = self._warmup_counts.get(camera_id, 0)
            if seen < warmup:
                self._warmup_counts[camera_id] = seen + 1
                self._candidate_counts[camera_id] = 0
                return None, [], 0.0
            buffer.append(gray)
            self._candidate_counts[camera_id] = 0
            if len(buffer) >= int(self.cfg["baseline_frames"]):
                stack = np.stack(buffer, axis=0)
                self._baselines[camera_id] = np.median(stack, axis=0).astype(np.uint8)
                self._baseline_std[camera_id] = np.std(stack, axis=0).astype(np.float32)
                if camera_id not in self._reference_gray:
                    # Referenz fuer den Diff-Fallback ab dem ersten Dart:
                    # die leere Baseline selbst.
                    self._reference_gray[camera_id] = self._baselines[camera_id].copy()
                self._emit("baseline_ready", {"camera_id": camera_id})
            return None, [], 0.0

        base = self._baselines[camera_id]
        if base.shape != gray.shape:
            base = base[y0:y1, x0:x1]
        threshold = int(self.cfg["motion_threshold"])

        # Sowohl dunkle als auch helle Abweichungen zählen: ein dunkler Dart
        # auf hellen Feldern und ein heller Dart auf schwarzen Feldern müssen
        # gleichermaßen erkannt werden. Breite Lichtbänder werden später über
        # die maximale Blob-Breite verworfen.
        diff = cv2.absdiff(gray, base)
        _, mask = cv2.threshold(diff, threshold, 255, cv2.THRESH_BINARY)

        stability = self._baseline_std.get(camera_id)
        if stability is not None:
            if stability.shape != gray.shape:
                stability = stability[y0:y1, x0:x1]
            mask[stability > float(self.cfg["max_baseline_std"])] = 0

        kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))
        opened = cv2.morphologyEx(mask, cv2.MORPH_OPEN, kernel, iterations=1)

        # Hand-Signal: Anteil veraenderter Pixel VOR der Groessenfilterung.
        # Eine Hand/ein Arm bedeckt einen grossen Teil des Bildes, ein Dart
        # nur einen Bruchteil eines Prozents.
        self._mask_fractions[camera_id] = float(np.count_nonzero(opened)) / max(
            1, opened.size
        )

        # Erst Komponenten bestimmen und nach Größe filtern, DANN dilatieren.
        # Würde man vor dem Filtern dilatieren, zerlegen breite Flackerbänder
        # in kleine Stücke, die fälschlich als Dart durchgehen.
        count, labels, stats, centroids = cv2.connectedComponentsWithStats(opened, 8)
        keep = np.zeros_like(opened)
        centers: List[Tuple[float, float]] = []
        min_area = int(self.cfg["min_blob_area"])
        max_area = int(self.cfg["max_blob_area"])
        for i in range(1, count):
            area = int(stats[i, cv2.CC_STAT_AREA])
            bw = int(stats[i, cv2.CC_STAT_WIDTH])
            bh = int(stats[i, cv2.CC_STAT_HEIGHT])
            if area < min_area or area > max_area:
                continue
            if bw > int(self.cfg["max_blob_width"]) or bh > int(self.cfg["max_blob_height"]):
                continue  # zu groß -> Hand/Arm oder Lichtband, kein Dart
            keep[labels == i] = 255
            centers.append((float(centroids[i][0]), float(centroids[i][1])))

        cleaned = cv2.dilate(keep, kernel, iterations=1)
        centers.sort(key=lambda p: -stats_distance(labels, opened, p))
        centers = centers[: int(self.cfg["max_candidates"])]
        centers = [(cx + x0, cy + y0) for cx, cy in centers]
        self._candidate_counts[camera_id] = len(centers)
        motion_level = float(np.mean(diff)) if diff.size else 0.0
        return cleaned, centers, motion_level

    def _track_is_stable(self, track: Track) -> bool:
        """Spur steht still (kein langsamer Drift wie bei Hand/Fingern).

        Ein steckender Dart ist pixelstabil: Seine Zentroiden wandern ueber
        das Bestaetigungsfenster nur um wenige Pixel. Eine Hand, die langsam
        zum Board kriecht, akkumuliert dagegen deutliche Wanderung.
        """
        n = int(self.cfg["stable_frames"])
        if len(track.hist_u) < n or len(track.hist_v) < n:
            # Keine Historie (z. B. manuell gesetzte Tracks in Tests):
            # Jitter-Gate greift nur fuer Spuren aus der echten Pipeline.
            return True
        tol = float(self.cfg.get("track_max_jitter_px", 7.0))
        us = track.hist_u[-n:]
        vs = track.hist_v[-n:]
        range_u = max(us) - min(us)
        range_v = max(vs) - min(vs)
        if range_u <= tol and range_v <= tol:
            track.stable_latched = True
            return True
        # Hysterese: War die Spur einmal ruhig, bleibt sie auch bei
        # kleiner Federung/Flackern bestaetigt (bis zur 1,8-fachen
        # Toleranz) statt staendig aus der bestaetigten Menge zu fallen.
        if track.stable_latched and range_u <= tol * 1.8 and range_v <= tol * 1.8:
            return True
        track.stable_latched = False
        return False

    @staticmethod
    def _push_track_pos(track: Track, u: float, v: float) -> None:
        track.hist_u.append(float(u))
        track.hist_v.append(float(v))
        if len(track.hist_u) > 16:
            del track.hist_u[:-16]
            del track.hist_v[:-16]

    def _update_tracks(
        self, camera_id: str, centers: Sequence[Tuple[float, float]]
    ) -> List[Track]:
        tracks = self._tracks.setdefault(camera_id, [])
        radius = float(self.cfg["track_match_radius_px"])
        matched: set[int] = set()

        for u, v in centers:
            best_idx, best_dist = -1, radius
            for idx, track in enumerate(tracks):
                if idx in matched:
                    continue
                distance = math.hypot(track.u - u, track.v - v)
                if distance < best_dist:
                    best_idx, best_dist = idx, distance
            if best_idx >= 0:
                track = tracks[best_idx]
                track.u, track.v = u, v
                track.age += 1
                track.misses = 0
                self._push_track_pos(track, u, v)
                matched.add(best_idx)
            else:
                self._track_seq += 1
                new_track = Track(u=u, v=v, uid=self._track_seq)
                self._push_track_pos(new_track, u, v)
                tracks.append(new_track)

        for idx in reversed(range(len(tracks))):
            if idx not in matched:
                tracks[idx].misses += 1
                if tracks[idx].misses > 3:
                    tracks.pop(idx)

        confirmed = [
            track
            for track in tracks
            if track.age >= int(self.cfg["stable_frames"])
            and track.misses == 0
            and self._track_is_stable(track)
        ]
        self._confirmed[camera_id] = confirmed
        return confirmed

    def _best_cluster(
        self,
        points: Sequence[Tuple[str, int, float, float, float]],
        radius_mm: Optional[float] = None,
        allow_duplicate: bool = False,
    ) -> Optional[Tuple[Dict[str, Any], List[Tuple[str, int, float, float, float]]]]:
        """
        Findet den besten kameruebergreifenden Cluster in Board-Koordinaten.

        Jeder Punkt: (camera_id, uid, x_mm, y_mm, confidence). Fuer jeden
        Punkt als Seed wird je Kamera der naechste Punkt innerhalb des
        Fusionsradius als Repraesentant genommen. Der Cluster mit den meisten
        Kameras gewinnt, bei Gleichstand der engste (kleinste Streuung) - eine
        echte Spitze steckt in der Boardebene und projiziert sich aus allen
        Kameras auf denselben Punkt, Schaft/Flight-Blobs dagegen streuen
        wegen der Parallaxe deutlich staerker.
        """
        radius = (
            float(radius_mm)
            if radius_mm is not None
            else float(self.cfg["fusion_radius_mm"])
        )
        min_cameras = int(self.cfg["min_cameras"])
        best: Optional[Tuple[Tuple[int, float], float, float, List[Any]]] = None

        for _seed_cam, _seed_uid, sx, sy, _seed_conf in points:
            reps: Dict[str, Tuple[float, Tuple[str, int, float, float, float]]] = {}
            for point in points:
                distance = math.hypot(point[2] - sx, point[3] - sy)
                if distance > radius:
                    continue
                current = reps.get(point[0])
                if current is None or distance < current[0]:
                    reps[point[0]] = (distance, point)
            if len(reps) < min_cameras:
                continue
            members = [point for _distance, point in reps.values()]
            cx = float(np.mean([m[2] for m in members]))
            cy = float(np.mean([m[3] for m in members]))
            if not allow_duplicate and self._is_scored_duplicate(cx, cy):
                continue
            spread = max(math.hypot(m[2] - cx, m[3] - cy) for m in members)
            key = (len(members), -spread)
            if best is None or key > best[0]:
                best = (key, cx, cy, members)

        if best is None:
            return None

        _key, x, y, members = best
        cameras = {m[0] for m in members}
        classified = classify_point(x, y)
        total_cameras = max(1, len(self.manager.workers))
        payload: Dict[str, Any] = {
            **classified,
            "x": round(x, 3),
            "y": round(y, 3),
            "votes": sorted(cameras),
            "confidence": round(min(1.0, len(cameras) / total_cameras), 3),
            "outliers": [
                {"camera_id": c, "x": round(mx, 2), "y": round(my, 2)}
                for c, _uid, mx, my, _conf in points
                if math.hypot(mx - x, my - y) > radius
            ],
            "timestamp": time.time(),
        }
        return payload, members

    def _fuse(
        self, points: Sequence[Tuple[str, float, float, float]]
    ) -> Optional[Dict[str, Any]]:
        """Kompatibilitaets-Wrapper ohne Track-UIDs (Tests/Altaufrufe)."""
        converted = [
            (camera_id, 0, x, y, confidence)
            for camera_id, x, y, confidence in points
        ]
        result = self._best_cluster(converted)
        if result is None:
            if points:
                self._emit(
                    "fusion_rejected",
                    {
                        "reason": "too_few_cameras",
                        "votes": sorted({p[0] for p in points}),
                    },
                )
            return None
        return result[0]

    # -- Hauptloop / Zustandsmaschine ------------------------------------- #

    def _loop(self) -> None:
        while self._running.is_set():
            frames = self.manager.frames()
            if not frames:
                time.sleep(0.02)
                continue

            updated = False
            for camera_id, frame in frames.items():
                worker = self.manager.workers.get(camera_id)
                seq = worker.frame_seq() if worker is not None else -1
                if seq == self._last_seen_seq.get(camera_id, -1):
                    continue  # derselbe Kamera-Frame wie im letzten Durchlauf
                self._last_seen_seq[camera_id] = seq
                updated = True

                calibration = self.calibrations.get(camera_id)
                if calibration is not None:
                    frame = calibration.undistort(frame)
                _, centers, motion = self._motion_and_candidates(camera_id, frame)
                self._motion_levels[camera_id] = motion
                self._update_tracks(camera_id, centers)

            self._frame_counter += 1
            if (
                self.on_frame is not None
                and self._frame_counter % int(self.cfg["frame_callback_every"]) == 0
            ):
                for camera_id, frame in frames.items():
                    try:
                        self.on_frame(camera_id, frame)
                    except Exception as exc:
                        print(f"[WARN] on_frame({camera_id}): {exc}")

            if updated:
                self._state_step()
            time.sleep(0.001)

    def _state_step(self) -> None:
        self._state_calls += 1
        if self._cooldown > 0:
            self._cooldown -= 1

        total_points = 0
        candidates: List[Tuple[str, int, float, float, float]] = []
        used = self._used_tracks

        for camera_id, tracks in self._confirmed.items():
            calibration = self.calibrations.get(camera_id)
            if calibration is None:
                continue
            for track in tracks:
                x, y = calibration.pixel_to_board(track.u, track.v)
                if math.hypot(x, y) > DOUBLE_OUTER_R + 45.0:
                    continue
                total_points += 1
                # Spuren, die zu einem bereits gewerteten Dart gehören,
                # bleiben im Board und dürfen nicht erneut zählen.
                if track.uid in used.get(camera_id, ()):
                    continue
                if self._is_scored_duplicate(x, y):
                    continue
                candidates.append((camera_id, track.uid, x, y, track.confidence))

        # Alle frischen Punkte aller Kameras gehen in die Cluster-Fusion ein.
        # Frueher wurde je Kamera nur der innerste Punkt genommen - mit drei
        # Darts im Board ist das je Kamera ein anderer Dart oder ein
        # Schaft-Blob, sodass die Fusion nie zwei Kameras am selben Punkt
        # fand. Die enge kameruebergreifende Uebereinstimmung des besten
        # Clusters trennt die echten Spitzen von den Flights.
        if candidates:
            self._stable_streak += 1
            if self.state == "IDLE":
                self.state = "TRACKING"
                self._tracking_since = self._state_calls
                self._emit("motion_started", {"points": len(candidates)})
        else:
            self._stable_streak = 0

        if total_points:
            self._empty_streak = 0
        else:
            self._empty_streak += 1

        # Hand am Board erkennen: grosse veraenderte Flaeche in mindestens
        # zwei Kameras, anhaltend. Dann wie beim normalen Turn-Ende auf
        # Takeout schalten (keine Wertung mehr), statt die Hand als Dart zu
        # werten. Wird das Board danach leer, meldet der Takeout-Abschluss
        # "hand_takeout_empty" - der Server wertet offene Darts als Miss.
        hand_limit = float(self.cfg.get("hand_mask_fraction", 0.03))
        # Hand-Flaeche gegen die REFERENZ messen (Board inkl. steckender
        # Darts), nicht gegen die leere Baseline: Sonst zaehlen die
        # steckenden Darts selbst als "Hand" und der dritte Dart wird
        # durch das Masken-Gate fuer immer blockiert.
        self._hand_fractions = {}
        hand_kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))
        for cid, ref in list(self._reference_gray.items()):
            cur = self._last_gray.get(cid)
            if cur is None or ref.shape != cur.shape:
                continue
            d = cv2.absdiff(cur, ref)
            if d.ndim == 3:
                d = cv2.cvtColor(d, cv2.COLOR_BGR2GRAY)
            _, hm = cv2.threshold(
                d, int(self.cfg["motion_threshold"]), 255, cv2.THRESH_BINARY
            )
            opened_h = cv2.morphologyEx(
                hm, cv2.MORPH_OPEN, hand_kernel, iterations=1
            )
            self._hand_fractions[cid] = float(
                np.count_nonzero(opened_h)
            ) / max(1, opened_h.size)
        hand_present = (
            sum(1 for f in self._hand_fractions.values() if f > hand_limit) >= 2
        )
        if hand_present and not self._awaiting_takeout:
            self._hand_streak += 1
            if self._hand_streak >= int(self.cfg.get("hand_at_board_frames", 8)):
                self._awaiting_takeout = True
                self._hand_takeout = True
                self._hand_streak = 0
                self._hand_clear_streak = 0
                self._emit(
                    "hand_at_board", {"occupancy": self._occupancy_throws}
                )
        else:
            self._hand_streak = 0

        # TRACKING ohne Kandidaten faellt nach wenigen leeren Frames auf
        # IDLE zurueck. Sonst bleibt die Anzeige dauerhaft auf
        # "erwarte ruhige Lage" stehen, wenn ein kurzer Blob (Hand,
        # Rauschen) die Verfolgung gestartet und sich wieder aufgeloest hat.
        if (
            self.state == "TRACKING"
            and not candidates
            and self._empty_streak >= int(self.cfg["stable_frames"])
        ):
            self.state = "IDLE"
            self._tracking_since = 0
            self._emit("detector_idle", {})

        # TRACKING-Timeout: haengt die Verfolgung (z. B. flackernde
        # Kandidaten werden nie stabil bestaetigt), Spuren verwerfen und
        # zurueck auf IDLE. Ein steckender Dart bekommt mit frischen Spuren
        # eine zweite Chance statt fuer immer zu haengen.
        if (
            self.state == "TRACKING"
            and self._tracking_since
            and self._state_calls - self._tracking_since
            > int(self.cfg.get("tracking_timeout_frames", 300))
        ):
            self.state = "IDLE"
            self._tracking_since = 0
            self._tracks.clear()
            self._confirmed.clear()
            self._stable_streak = 0
            logger.info("tracking timeout -> idle (tracks cleared)")
            self._emit("detector_idle", {"reason": "tracking_timeout"})

        # Baseline-Sanitaet: zeigt eine Kamera anhaltend hohe Motion bei
        # leerem Board (z. B. Belichtungsdrift nach Kamera-Neustart), die
        # Baseline dieser Kamera neu lernen, statt fuer immer Rauschen als
        # Kandidaten zu produzieren. Nur bei leerem Board (keine Darts!).
        if (
            self._occupancy_throws == 0
            and not self._awaiting_takeout
            and not self._scored_points
            and not hand_present
        ):
            bad_limit = float(self.cfg.get("baseline_bad_motion", 6.0))
            bad_frames = int(self.cfg.get("baseline_bad_motion_frames", 300))
            for cid, motion in list(self._motion_levels.items()):
                if motion > bad_limit:
                    self._bad_motion_streaks[cid] = (
                        self._bad_motion_streaks.get(cid, 0) + 1
                    )
                    if self._bad_motion_streaks[cid] >= bad_frames:
                        # Nie neu lernen, wenn clusterbare Darts im Board
                        # stecken: Die Baseline wuerde sie "einbrennen" und
                        # die Kamera waere danach blind fuer sie.
                        if (
                            self._stable_streak < 50
                            and self._best_cluster(candidates) is None
                        ):
                            self._relearn_camera_baseline(cid)
                        else:
                            self._bad_motion_streaks[cid] = 0
                else:
                    self._bad_motion_streaks[cid] = 0

        # Ein Dart ist ruhig im Board -> werten. Das gilt auch im Zustand
        # STUCK, denn ein Durchgang besteht aus drei Darts, die stecken
        # bleiben; nur der jeweils neue Dart wird gewertet.
        current_motion = max(self._motion_levels.values()) if self._motion_levels else 0.0
        # Referenz-Fallback vorab auswerten (alle 3 Schritte): Er muss auch
        # laufen, wenn die normale Kandidaten-Streak leer ist - z. B. wenn
        # die verschmolzene Spur eines gruppierten Darts als benutzt gilt
        # oder die Spitze jenseits des Kandidaten-Radius liegt (Miss).
        # Die Doppel-Bestaetigung unten schuetzt vor Phantom-Endpunkten.
        ref_best = None
        ref_ready = False
        if (
            self.state in ("TRACKING", "STUCK")
            and not self._awaiting_takeout
            and self._occupancy_throws < int(self.cfg["max_darts_per_turn"])
            and self._cooldown == 0
            and self._state_calls % 3 == 0
        ):
            reference_points = self._reference_tip_points(exclude_scored=False)
            if len({pt[0] for pt in reference_points}) >= int(
                self.cfg["min_cameras"]
            ):
                ref_best = self._best_cluster(
                    reference_points,
                    radius_mm=float(
                        self.cfg.get("reference_fusion_radius_mm", 38.0)
                    ),
                    allow_duplicate=True,
                )
                ref_ready = ref_best is not None
        if (
            self.state in ("TRACKING", "STUCK")
            and not self._awaiting_takeout
            and self._occupancy_throws < int(self.cfg["max_darts_per_turn"])
            # Die Mindest-Kameraanzahl prueft _best_cluster pro Cluster selbst.
            # Kein Gate auf candidates: Der Referenz-Fallback muss auch
            # laufen, wenn die normalen Kandidaten nur aus einer Kamera
            # kommen (sonst bleibt ein Dart ungezahlt, dessen Spitze nur
            # dort als eigener Blob sichtbar ist).
            and (
                self._stable_streak >= int(self.cfg["stable_frames"])
                or ref_ready
            )
            and self._cooldown == 0
            and current_motion <= float(self.cfg["confirm_max_motion"])
            # Hand/Arm im Bild blockiert die Wertung (kein Phantom-Wurf);
            # anhaltend loest sie oben den Hand-Takeout aus.
            and max(self._hand_fractions.values(), default=0.0)
            <= float(self.cfg.get("hand_mask_fraction", 0.03))
        ):
            best = self._best_cluster(candidates)
            if best is not None and not self._cluster_has_new_pixels(best[1]):
                # Frische Spuren (entstanden NACH dem letzten Wurf) sind
                # echte neue Objekte - z. B. ein Dart, dessen Schaft fast
                # deckungsgleich ueber dem vorherigen liegt und deshalb
                # wenig neue Pixel im kleinen Fenster zeigt. Nur alte
                # Spuren (Schaft-Phantome) werden hier verworfen.
                fresh_members = sum(
                    1 for m in best[1] if m[1] > self._score_track_watermark
                )
                if fresh_members >= int(self.cfg["min_cameras"]):
                    logger.debug(
                        "normal cluster accepted via fresh tracks label=%s x=%.1f y=%.1f fresh=%d",
                        best[0].get("label"),
                        best[0].get("x", 0.0),
                        best[0].get("y", 0.0),
                        fresh_members,
                    )
                else:
                    # Alter Schaft als Phantom-Cluster: nicht werten, der
                    # Diff-Fallback darf es mit echten neuen Pixeln versuchen.
                    logger.debug(
                        "normal cluster rejected (no new pixels) label=%s x=%.1f y=%.1f",
                        best[0].get("label"),
                        best[0].get("x", 0.0),
                        best[0].get("y", 0.0),
                    )
                    best = None
            # ref_best: oben vor dem Gate berechnet (Movement-Pfad wie bei
            # autodarts: Endpunkte der neuen Komponenten sind die echte
            # Spitze in der Ebene und gewinnen bei klar engerer Streuung).
            # Wiederholungs-Dart auf (fast) derselben Stelle wie ein
            # gewerteter Dart (enge Gruppierung): Der Referenz-Cluster darf
            # den Punkt treffen, wird dann aber erst nach Zeitabstand +
            # starken neuen Pixeln gezaehlt (Gate unten). Punkte auf
            # zurueckgenommenen (suppressed) Darts bleiben immer gesperrt.
            ref_near_scored = False
            ref_near_suppressed = False
            if ref_best is not None:
                dup_radius = float(self.cfg["scored_dup_radius_mm"])
                rcx, rcy = float(ref_best[0]["x"]), float(ref_best[0]["y"])
                # Wiederholungs-Zone: 45 mm um gewertete Punkte. Endpunkte
                # eines neuen Darts auf derselben Stelle (oder Loch/Wackeln
                # des alten) landen typischerweise in diesem Bereich.
                ref_near_scored = any(
                    math.hypot(rcx - sx, rcy - sy) <= 45.0
                    for sx, sy in self._scored_points
                )
                ref_near_suppressed = any(
                    math.hypot(rcx - sx, rcy - sy) <= dup_radius
                    for sx, sy in self._suppressed_points
                )
            via_ref_only = False
            if ref_best is not None and not ref_near_suppressed and (
                best is None
                or (
                    not ref_near_scored
                    and self._cluster_spread(ref_best) < self._cluster_spread(best) - 1.0
                    and math.hypot(
                        ref_best[0]["x"] - best[0]["x"],
                        ref_best[0]["y"] - best[0]["y"],
                    )
                    <= 45.0
                )
            ):
                via_ref_only = best is None
                best = ref_best
            elif (
                best is not None
                and self._reference_gray
                and self._state_calls % 3 != 0
            ):
                # Kurz warten, bis der Movement-Check mitentscheiden kann.
                best = None
            if best is not None and via_ref_only:
                # Loch-Pixel (Dart gerade entfernt) und wandernde Pixel
                # (Wackeln/Finger) duerfen keinen Referenz-Treffer ausloesen:
                # Der Treffer muss sich von der leeren Baseline unterscheiden
                # (Dart ist physisch da) und zeitlich still sein.
                if not self._cluster_differs_from_baseline(
                    best[1]
                ) or not self._cluster_is_still(best[1]):
                    logger.debug(
                        "ref cluster blocked (baseline/still) label=%s x=%.1f y=%.1f",
                        best[0].get("label"),
                        best[0].get("x", 0.0),
                        best[0].get("y", 0.0),
                    )
                    self._ref_pending = None
                    self._ref_pending_count = 0
                    best = None
            if best is not None and via_ref_only and ref_near_scored:
                # Dart auf derselben Stelle wie ein gewerteter: nur zaehlen,
                # wenn seit dem letzten Wurf genug Zeit vergangen ist (kein
                # Federn/Wackeln des alten Darts) und der neue Dart deutliche
                # neue Pixel im Umkreis des Treffers hat.
                repeat_ready = (
                    self._state_calls - self._last_score_call
                    >= int(self.cfg.get("repeat_dart_min_frames", 30))
                    and self._cluster_has_new_pixels(best[1], radius=42, fraction=0.02)
                )
                if not repeat_ready:
                    logger.debug(
                        "repeat dart blocked label=%s x=%.1f y=%.1f calls_since=%d",
                        best[0].get("label"),
                        best[0].get("x", 0.0),
                        best[0].get("y", 0.0),
                        self._state_calls - self._last_score_call,
                    )
                    best = None
            if best is not None and via_ref_only:
                # Reiner Referenz-Treffer (ohne bestaetigte Spur) muss sich
                # zweimal hintereinander am selben Punkt zeigen - eine
                # wandernde Hand/Finger erzeugt sonst Phantom-Endpunkte.
                fx, fy = float(best[0]["x"]), float(best[0]["y"])
                if (
                    self._ref_pending is not None
                    and math.hypot(fx - self._ref_pending[0], fy - self._ref_pending[1])
                    <= 12.0
                ):
                    self._ref_pending_count += 1
                else:
                    self._ref_pending = (fx, fy)
                    self._ref_pending_count = 1
                if self._ref_pending_count < 2:
                    best = None
                else:
                    self._ref_pending = None
                    self._ref_pending_count = 0
            elif best is not None:
                self._ref_pending = None
                self._ref_pending_count = 0
            if best is not None:
                fused, members = best
                self.state = "STUCK"
                self._last_dart = fused
                self._removal_streak = 0
                self._cooldown = int(self.cfg["cooldown_frames"])
                accepted = True
                if self.on_dart is not None:
                    try:
                        # False/ Exception = Engine hat den Wurf abgelehnt
                        # (z. B. kein aktives Match). Dann zaehlt der Treffer
                        # nicht und darf spaeter erneut versucht werden.
                        accepted = self.on_dart(fused) is not False
                    except Exception as exc:
                        print(f"[WARN] on_dart: {exc}")
                        accepted = False
                if accepted:
                    self._scored_points.append((fused["x"], fused["y"]))
                    self._last_score_call = self._state_calls
                    self._score_track_watermark = self._track_seq
                    self._occupancy_throws += 1
                    if self._occupancy_throws >= int(self.cfg["max_darts_per_turn"]):
                        # Durchgang komplett: erst nach dem Entnehmen aller
                        # Darts wird wieder gewertet.
                        self._awaiting_takeout = True
                    self._mark_used(fused, members, candidates)
                    self._update_reference_after_score(fused, members, candidates)
                    fused["awaiting_takeout"] = self._awaiting_takeout
                    logger.info(
                        "dart scored label=%s x=%.1f y=%.1f votes=%s occ=%d",
                        fused.get("label"),
                        fused["x"],
                        fused["y"],
                        fused.get("votes"),
                        self._occupancy_throws,
                    )
                    self._emit("dart_stuck", fused)

        # Herausziehen der Darts -> Reset für den nächsten Durchgang.
        # Früher wurde nur die GLOBAL mittlere Bewegung geprüft. Beim Entfernen
        # der Darts ändert sich aber nur ein kleiner Bildbereich, der Mittelwert
        # blieb bei ~0.5 und der Detektor blieb dauerhaft in STUCK -> keine
        # weiteren Würfe wurden gezählt. Jetzt genügt es, dass der bestätigte
        # Dart-Track verschwindet (oder alternativ starke Bewegung).
        if self.state == "STUCK" or self._awaiting_takeout:
            # Takeout-Failsafe: Haengt die Sperre zu lange (z. B. weil
            # Artefakt-Spuren die Naehe-Pruefung dauerhaft fuettern), nach
            # Ablauf automatisch freigeben. Gewertete Punkte/Used-Spuren
            # bleiben, gesteckte Darts werden nicht doppelt gezaehlt.
            if self._awaiting_takeout and not self._awaiting_was:
                self._awaiting_since_call = self._state_calls
            self._awaiting_was = self._awaiting_takeout
            if (
                self._awaiting_takeout
                and self._state_calls - self._awaiting_since_call
                > int(self.cfg.get("takeout_timeout_frames", 900))
            ):
                logger.info(
                    "takeout timeout -> clear awaiting (scored/used bleiben)"
                )
                self._awaiting_takeout = False
                self._awaiting_was = False
                self._hand_takeout = False
                self._hand_clear_streak = 0
                self._emit("takeout_timeout", {})
            motion = max(self._motion_levels.values()) if self._motion_levels else 0.0
            if motion >= float(self.cfg["removal_threshold"]):
                self._removal_streak += 1
            else:
                self._removal_streak = max(0, self._removal_streak - 1)

            dart_gone = self._empty_streak >= int(self.cfg["removal_frames"])

            # Takeout ist auch beendet, wenn keine bestaetigte Spur mehr
            # nahe einem gewerteten Dart liegt (echte Spitzen sind draussen).
            # Das loest, wenn eine leicht verschobene Baseline Rest-Blobs
            # am Ring erzeugt und das Board nie voellig "leer" meldet.
            tips_gone = False
            # Naehe zu gewerteten Darts: Es zaehlen nur die Spuren der
            # gewerteten Darts selbst (Used-UIDs aus dem Scoring), nicht
            # beliebige Spuren - sonst findet sich bei Baseline-Drift immer
            # eine Junk-Spur nahe einem Punkt und der Takeout haengt fuer
            # immer. Eine kurz wackelnde Used-Spur eines steckenden Darts
            # zaehlt dabei weiterhin (Roh-Spuren statt nur bestaetigte),
            # sonst wuerde der Detektor gewertete Darts mitten im Zug
            # vergessen. Fallback ohne Used-UIDs (manuelle Tests):
            # bestaetigte Spuren wie frueher.
            near_scored = False
            if self._scored_points:
                used_now = self._used_tracks
                has_used = any(used_now.values())

                def _any_near(source, only_used):
                    for cid, tracks in source.items():
                        calib = self.calibrations.get(cid)
                        if calib is None:
                            continue
                        used_uids = used_now.get(cid, set())
                        for track in tracks:
                            if only_used and track.uid not in used_uids:
                                continue
                            bx, by = calib.pixel_to_board(track.u, track.v)
                            if math.hypot(bx, by) > DOUBLE_OUTER_R + 45.0:
                                continue
                            if any(
                                math.hypot(bx - sx, by - sy) <= 45.0
                                for sx, sy in self._scored_points
                            ):
                                return True
                    return False

                near_scored = (
                    _any_near(self._tracks, True)
                    if has_used
                    else _any_near(self._confirmed, False)
                )
                if not near_scored:
                    self._tips_gone_streak += 1
                    tips_gone = self._tips_gone_streak >= int(
                        self.cfg["removal_frames"]
                    )
                else:
                    self._tips_gone_streak = 0
            else:
                self._tips_gone_streak = 0

            # Waehrend des Takeouts (Runde beendet) beendet nur das leere
            # Board die Sperre. Bewegung allein darf sie nicht aufheben,
            # sonst werten noch steckende Darts oder die Hand beim
            # Herausziehen einen Phantom-Dart.
            should_reset = (
                dart_gone
                or tips_gone
                or (
                    not self._awaiting_takeout
                    and self._removal_streak >= int(self.cfg["removal_frames"])
                )
            ) and not near_scored
            if should_reset:
                was_stuck = self.state == "STUCK"
                was_hand_takeout = self._hand_takeout
                self.state = "IDLE"
                self._tracks.clear()
                self._confirmed.clear()
                self._used_tracks.clear()
                self._scored_points.clear()
                self._suppressed_points.clear()
                # Neue Referenz = aktuelles (leeres bzw. entnommenes) Bild
                # fuer den ersten Dart der naechsten Aufnahme.
                self._reference_gray = {
                    cid: gray.copy()
                    for cid, gray in self._last_gray.items()
                    if gray is not None
                }
                if was_stuck:
                    self._emit(
                        "darts_removed",
                        {
                            "reason": "dart_gone" if dart_gone else ("tips_gone" if tips_gone else "motion"),
                            "motion": round(motion, 2),
                        },
                    )
                logger.info(
                    "takeout reset dart_gone=%s tips_gone=%s hand=%s",
                    dart_gone,
                    tips_gone,
                    was_hand_takeout,
                )
                self.reset_state_only()
                if was_hand_takeout:
                    # Board ist leer: offene Darts der Aufnahme gelten als
                    # Miss (Server/Engine entscheidet).
                    self._emit(
                        "hand_takeout_empty",
                        {
                            "reason": "dart_gone" if dart_gone else ("tips_gone" if tips_gone else "motion"),
                        },
                    )

        # Hand-Takeout wieder aufheben, wenn die Hand weg ist, aber Darts
        # stecken geblieben sind (z. B. nur beruehrt/korrigiert): normal
        # weiterwerten statt die Aufnahme als Miss zu beenden.
        if self._hand_takeout and self._awaiting_takeout and self._scored_points:
            if hand_present:
                self._hand_clear_streak = 0
            else:
                self._hand_clear_streak += 1
                if self._hand_clear_streak >= int(
                    self.cfg.get("hand_at_board_frames", 8)
                ):
                    still_there = False
                    for source in (self._tracks, self._confirmed):
                        for cid, tracks in source.items():
                            calib = self.calibrations.get(cid)
                            if calib is None:
                                continue
                            for track in tracks:
                                bx, by = calib.pixel_to_board(track.u, track.v)
                                if any(
                                    math.hypot(bx - sx, by - sy) <= 45.0
                                    for sx, sy in self._scored_points
                                ):
                                    still_there = True
                                    break
                            if still_there:
                                break
                        if still_there:
                            break
                    if still_there:
                        self._awaiting_takeout = False
                        self._hand_takeout = False
                        self._hand_clear_streak = 0
                        self._emit("hand_takeout_cancelled", {})

        # Voraus-Bild fuer die Stillstands-Pruefung des Referenz-Pfads
        # merken (flache Referenz: die Arrays werden nicht mutiert).
        self._prev_last_gray = dict(self._last_gray)

    def _reference_tip_points(
        self, exclude_scored: bool = True
    ) -> List[Tuple[str, int, float, float, float]]:
        """Endpunkte der seit dem letzten Wurf neuen Pixel je Kamera.

        Vergleicht das aktuelle Graubild mit der Referenz vom Zeitpunkt des
        letzten gewerteten Darts. Die verbleibenden Komponenten gehoeren
        (bis auf Wackeln alter Darts) zum neuen Dart; die beiden Endpunkte
        ihrer Hauptachse sind Spitze und Flight-Ende. Die Spitze steckt in
        der Boardebene und projiziert sich aus allen Kameras auf denselben
        Punkt, das Flight-Ende (ausserhalb der Ebene) nicht. Punkte auf
        bereits gewerteten Darts werden verworfen; Endpunkte ausserhalb
        des Rings bleiben als Miss-Kandidaten erhalten.
        """
        points: List[Tuple[str, int, float, float, float]] = []
        kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))
        for camera_id, reference in list(self._reference_gray.items()):
            calib = self.calibrations.get(camera_id)
            current = self._last_gray.get(camera_id)
            if calib is None or current is None or reference.shape != current.shape:
                continue
            diff = cv2.absdiff(current, reference)
            if diff.ndim == 3:
                diff = cv2.cvtColor(diff, cv2.COLOR_BGR2GRAY)
            _, mask = cv2.threshold(
                diff, int(self.cfg["motion_threshold"]), 255, cv2.THRESH_BINARY
            )
            opened = cv2.morphologyEx(mask, cv2.MORPH_OPEN, kernel, iterations=1)
            count, labels, stats, _centroids = cv2.connectedComponentsWithStats(
                opened, 8
            )
            for idx in range(1, count):
                area = int(stats[idx, cv2.CC_STAT_AREA])
                width = int(stats[idx, cv2.CC_STAT_WIDTH])
                height = int(stats[idx, cv2.CC_STAT_HEIGHT])
                if area < int(self.cfg["min_blob_area"]) or area > int(
                    self.cfg["max_blob_area"]
                ):
                    continue
                if width > int(self.cfg["max_blob_width"]) or height > int(
                    self.cfg["max_blob_height"]
                ):
                    continue
                ys, xs = np.where(labels == idx)
                if len(xs) > 4000:
                    pick = np.linspace(0, len(xs) - 1, 4000).astype(int)
                    xs, ys = xs[pick], ys[pick]
                ox, oy = self._roi_origin.get(camera_id, (0, 0))
                pixels = np.stack([xs + ox, ys + oy], axis=1).astype(np.float64).reshape(-1, 1, 2)
                board = cv2.perspectiveTransform(pixels, calib.H).reshape(-1, 2)
                # Punkte auf bereits gewerteten Darts ausblenden (eng
                # gruppierte Darts bleiben ueber ihre anderen Pixel erhalten).
                # Fuer Wiederholungs-Darts (exclude_scored=False) bleiben sie
                # drin: Die Diff-Pixel stammen dann vom neuen Dart selbst.
                allowed = np.ones(len(board), dtype=bool)
                if exclude_scored:
                    dup_limit = float(self.cfg["scored_dup_radius_mm"])
                    for sx, sy in self._scored_points:
                        allowed &= (
                            np.hypot(board[:, 0] - sx, board[:, 1] - sy) > dup_limit
                        )
                if not np.any(allowed):
                    continue
                pts = board[allowed]
                if len(pts) < 2:
                    endpoints = pts
                else:
                    centred = pts - pts.mean(axis=0)
                    cov = centred.T @ centred
                    eigvals, eigvecs = np.linalg.eigh(cov)
                    axis = eigvecs[:, int(np.argmax(eigvals))]
                    projections = centred @ axis
                    endpoints = pts[
                        [
                            int(np.argmin(projections)),
                            int(np.argmax(projections)),
                        ]
                    ]
                for bx, by in endpoints:
                    if math.hypot(float(bx), float(by)) > 320.0:
                        continue
                    points.append((camera_id, 0, float(bx), float(by), 0.9))
        self._last_reference_points = list(points)
        return points

    @staticmethod
    def _cluster_spread(item) -> float:
        payload, members = item
        return max(
            (math.hypot(m[2] - payload["x"], m[3] - payload["y"]) for m in members),
            default=0.0,
        )

    def _cluster_differs_from_baseline(
        self,
        members: List[Tuple[str, int, float, float, float]],
        radius: int = 42,
        fraction: float = 0.02,
    ) -> bool:
        """Trefferfenster muss sich von der leeren Baseline unterscheiden.

        Beim Herausziehen entsteht im Referenz-Diff ein "Loch" (Dart weg,
        Baseline sichtbar) - das darf keinen neuen Wurf ausloesen. Echte
        neue Darts unterscheiden sich an der Trefferstelle von der Baseline.
        Ohne Baseline (manuelle Tests) nicht blockieren.
        """
        passed = 0
        checked = 0
        threshold = int(self.cfg["motion_threshold"])
        for camera_id, _uid, x, y, _conf in members:
            calib = self.calibrations.get(camera_id)
            base = self._baselines.get(camera_id)
            current = self._last_gray.get(camera_id)
            if calib is None or base is None or current is None:
                continue
            ox, oy = self._roi_origin.get(camera_id, (0, 0))
            if base.shape[:2] != current.shape[:2]:
                h, w = current.shape[:2]
                if base.shape[0] < oy + h or base.shape[1] < ox + w:
                    continue
                base = base[oy : oy + h, ox : ox + w]
            checked += 1
            u, v = calib.board_to_pixel(x, y)
            u, v = u - ox, v - oy
            x0 = max(0, int(u) - radius)
            x1 = min(current.shape[1], int(u) + radius + 1)
            y0 = max(0, int(v) - radius)
            y1 = min(current.shape[0], int(v) + radius + 1)
            if x1 <= x0 or y1 <= y0:
                continue
            diff = cv2.absdiff(current[y0:y1, x0:x1], base[y0:y1, x0:x1])
            if diff.ndim == 3:
                diff = cv2.cvtColor(diff, cv2.COLOR_BGR2GRAY)
            if float(np.mean(diff > threshold)) > fraction:
                passed += 1
        if checked == 0:
            return True
        return passed >= int(self.cfg["min_cameras"])

    def _cluster_is_still(
        self,
        members: List[Tuple[str, int, float, float, float]],
        radius: int = 42,
        fraction: float = 0.02,
    ) -> bool:
        """Fenster um den Treffer muss zwischen zwei Schritten still sein.

        Wackelnde alte Darts / Finger erzeugen wandernde Diff-Pixel; ein
        steckender Dart ist zwischen aufeinanderfolgenden Schritten stabil.
        Ohne vorheriges Bild (manuelle Tests) nicht blockieren.
        """
        passed = 0
        checked = 0
        threshold = int(self.cfg["motion_threshold"])
        for camera_id, _uid, x, y, _conf in members:
            calib = self.calibrations.get(camera_id)
            current = self._last_gray.get(camera_id)
            prev = self._prev_last_gray.get(camera_id)
            if calib is None or current is None or prev is None:
                continue
            if prev.shape != current.shape:
                continue
            checked += 1
            ox, oy = self._roi_origin.get(camera_id, (0, 0))
            u, v = calib.board_to_pixel(x, y)
            u, v = u - ox, v - oy
            x0 = max(0, int(u) - radius)
            x1 = min(current.shape[1], int(u) + radius + 1)
            y0 = max(0, int(v) - radius)
            y1 = min(current.shape[0], int(v) + radius + 1)
            if x1 <= x0 or y1 <= y0:
                continue
            diff = cv2.absdiff(current[y0:y1, x0:x1], prev[y0:y1, x0:x1])
            if diff.ndim == 3:
                diff = cv2.cvtColor(diff, cv2.COLOR_BGR2GRAY)
            if float(np.mean(diff > threshold)) <= fraction:
                passed += 1
        if checked == 0:
            return True
        return passed >= int(self.cfg["min_cameras"])

    def _cluster_has_new_pixels(
        self,
        members: List[Tuple[str, int, float, float, float]],
        radius: int = 14,
        fraction: float = 0.15,
    ) -> bool:
        """Prueft, ob die Clusterpunkte neue Pixel gegen die Referenz zeigen.

        Schaft-Blobs eines frueheren Darts stehen schon in der Referenz und
        duerfen keinen neuen Wurf ausloesen (Phantom-Cluster). Echte Spitzen
        sind neu hinzugekommen. Ohne Referenz wird nicht blockiert.
        """
        passed = 0
        checked = 0
        threshold = int(self.cfg["motion_threshold"])
        for camera_id, _uid, x, y, _conf in members:
            calib = self.calibrations.get(camera_id)
            reference = self._reference_gray.get(camera_id)
            current = self._last_gray.get(camera_id)
            if calib is None or reference is None or current is None:
                continue
            if reference.shape != current.shape:
                continue
            checked += 1
            u, v = calib.board_to_pixel(x, y)
            ox, oy = self._roi_origin.get(camera_id, (0, 0))
            u, v = u - ox, v - oy
            x0 = max(0, int(u) - radius)
            x1 = min(current.shape[1], int(u) + radius + 1)
            y0 = max(0, int(v) - radius)
            y1 = min(current.shape[0], int(v) + radius + 1)
            if x1 <= x0 or y1 <= y0:
                continue
            diff = cv2.absdiff(
                current[y0:y1, x0:x1], reference[y0:y1, x0:x1]
            )
            if diff.ndim == 3:
                diff = cv2.cvtColor(diff, cv2.COLOR_BGR2GRAY)
            if float(np.mean(diff > threshold)) > fraction:
                passed += 1
        if checked == 0:
            return True
        return passed >= int(self.cfg["min_cameras"])

    def _is_scored_duplicate(self, x: float, y: float) -> bool:
        """Liegt der Punkt praktisch auf einem schon gewerteten Dart?"""
        limit = float(self.cfg["scored_dup_radius_mm"])
        return any(
            math.hypot(x - sx, y - sy) <= limit
            for sx, sy in self._scored_points + self._suppressed_points
        )

    def _mark_used(
        self,
        fused: Dict[str, Any],
        members: List[Tuple[str, int, float, float, float]],
        candidates: List[Tuple[str, int, float, float, float]],
    ) -> None:
        """Markiert nur die Spuren des gewerteten Clusters als benutzt.

        Frueher wurden alle bestaetigten Spuren markiert - ein Dart, der bei
        der Auswertung schon im Board steckte, wurde dadurch fuer immer
        unterdrueckt. Jetzt zaehlen nur die Repraesentanten des Clusters plus
        Punkte praktisch auf dem gewerteten Punkt; alle anderen Darts im
        Board bleiben frisch und werden in den folgenden Zyklen gewertet.
        """
        fx, fy = float(fused["x"]), float(fused["y"])
        limit = float(self.cfg["scored_dup_radius_mm"])
        for camera_id, uid, _x, _y, _conf in members:
            self._used_tracks.setdefault(camera_id, set()).add(uid)
        for camera_id, uid, x, y, _conf in candidates:
            if math.hypot(x - fx, y - fy) <= limit:
                self._used_tracks.setdefault(camera_id, set()).add(uid)

    def _update_reference_after_score(self, fused, members, candidates) -> None:
        """Referenz auf aktuelles Bild setzen, wartende Darts darin loeschen.

        Steckt schon ein zweiter Dart im Board, wenn der erste gewertet wird
        (zwei schnelle Wuerfe), steht er sonst in der neuen Referenz und die
        Neu-Pixel-Pruefung blockiert ihn fuer immer. Ein rivalisierender
        Multi-Kamera-Cluster (echte Spitze in der Ebene, eng gestreut) wird
        daher in der Referenzkopie mit Baseline-Pixeln ueberschrieben.
        Schaft-/Flight-Blobs aelterer Darts streuen wegen Parallaxe und
        bilden keinen engen Cluster - sie bleiben in der Referenz und
        loesen nichts aus (Phantom-Schutz bleibt wirksam).
        """
        reference = {
            cid: gray.copy()
            for cid, gray in self._last_gray.items()
            if gray is not None
        }
        member_keys = {(m[0], m[1]) for m in members}
        dup_radius = float(self.cfg["scored_dup_radius_mm"])
        remaining = [
            c
            for c in candidates
            if (c[0], c[1]) not in member_keys
            and math.hypot(c[2] - fused["x"], c[3] - fused["y"]) > dup_radius
        ]
        rival = self._best_cluster(remaining) if remaining else None
        if rival is not None:
            _payload, rival_members = rival
            for cid, uid, _x, _y, _conf in rival_members:
                ref = reference.get(cid)
                if ref is None:
                    continue
                track = next(
                    (t for t in self._confirmed.get(cid, []) if t.uid == uid), None
                )
                if track is None:
                    continue
                ox, oy = self._roi_origin.get(cid, (0, 0))
                cx, cy = int(round(track.u - ox)), int(round(track.v - oy))
                radius = 20
                x0 = max(0, cx - radius)
                x1 = min(ref.shape[1], cx + radius + 1)
                y0 = max(0, cy - radius)
                y1 = min(ref.shape[0], cy + radius + 1)
                if x1 <= x0 or y1 <= y0:
                    continue
                base = self._baselines.get(cid)
                if base is not None and base.shape[:2] != ref.shape[:2]:
                    h, w = ref.shape[:2]
                    base = (
                        base[oy : oy + h, ox : ox + w]
                        if base.shape[0] >= oy + h and base.shape[1] >= ox + w
                        else None
                    )
                if base is not None and base.shape[:2] == ref.shape[:2]:
                    ref[y0:y1, x0:x1] = base[y0:y1, x0:x1]
                else:
                    ref[y0:y1, x0:x1] = 128
        self._reference_gray = reference

    def begin_takeout_wait(self) -> None:
        """Turn ist beendet: keine Wertung mehr, bis das Board leer ist.

        Wird vom Server bei jedem Turn-Ende der Engine aufgerufen - auch
        wenn der letzte Dart manuell eingetragen wurde oder ein Bust die
        Runde frueh beendet hat.
        """
        self._awaiting_takeout = True

    def note_throw_undone(self) -> None:
        """Undo eines Wurfs rueckmelden: Slot freigeben, Dart aber sperren.

        Der zurueckgenommene Punkt wandert in die Suppression: Solange der
        physische Dart steckt, wird er nicht erneut gewertet (sonst wuerde
        Undo -> sofortiges identisches Neu-Werten -> erneutes Undo loopen).
        Spuren und Referenz bleiben unveraendert (Dart ist darin enthalten).
        Die Sperre faellt beim Takeout-Reset (Board leer) wieder weg.
        """
        if self._scored_points:
            self._suppressed_points.append(self._scored_points.pop())
        self._occupancy_throws = max(0, self._occupancy_throws - 1)
        self._awaiting_takeout = False

    def cancel_takeout_wait(self) -> None:
        """Undo eines Wurfs: Takeout-Sperre aufheben, Zaehler um eins senken."""
        if not self._awaiting_takeout:
            return
        self._awaiting_takeout = False
        self._occupancy_throws = max(0, self._occupancy_throws - 1)

    def reset_after_match_cancel(self) -> None:
        """Match wurde abgebrochen: Takeout-Sperre aufheben, Zähler nullen.

        Noch steckende Darts hochwertig sperren (in die Suppression legen),
        damit sie nicht als neue Würfe des nächsten Matches gewertet werden.
        Die Baseline bleibt unverändert (Darts könnten noch stecken).
        """
        if self._scored_points:
            self._suppressed_points.extend(self._scored_points)
            self._scored_points = []
        self.reset_state_only()

    def _relearn_camera_baseline(self, camera_id: str) -> None:
        """Baseline einer Kamera verwerfen (wird beim _motion_and_candidates
        neu gelernt). Nur auf leerem Board aufrufen (siehe _state_step)."""
        self._baselines.pop(camera_id, None)
        self._baseline_std.pop(camera_id, None)
        self._reference_gray.pop(camera_id, None)
        self._baseline_buffer[camera_id] = []
        self._warmup_counts[camera_id] = 0
        self._candidate_counts[camera_id] = 0
        self._tracks.pop(camera_id, None)
        self._confirmed.pop(camera_id, None)
        self._bad_motion_streaks[camera_id] = 0
        logger.info("baseline relearn %s", camera_id)
        self._emit("baseline_relearned", {"camera_id": camera_id})

    def reset_state_only(self) -> None:
        """Setzt Zähler zurück, ohne ein 'reset'-Event zu duplizieren."""
        self._stable_streak = 0
        self._empty_streak = 0
        self._removal_streak = 0
        self._tips_gone_streak = 0
        self._occupancy_throws = 0
        self._awaiting_takeout = False
        self._hand_streak = 0
        self._hand_takeout = False
        self._hand_clear_streak = 0
        self._ref_pending = None
        self._ref_pending_count = 0
        self._tracking_since = 0
        self._bad_motion_streaks = {}

    def _emit(self, kind: str, payload: Dict[str, Any]) -> None:
        if self.on_event is not None:
            try:
                self.on_event(kind, payload)
            except Exception as exc:
                print(f"[WARN] on_event({kind}): {exc}")


# Kleine Hilfsfunktion: Anzahl gesetzter Pixel um ein Kandidaten-Zentrum.
def stats_distance(labels: np.ndarray, mask: np.ndarray, point: Tuple[float, float]) -> int:
    u, v = int(round(point[0])), int(round(point[1]))
    h, w = labels.shape
    if not (0 <= u < w and 0 <= v < h):
        return 0
    label = labels[v, u]
    if label == 0:
        return 0
    return int(np.count_nonzero(labels == label))


__all__ = [
    "DEFAULT_CONFIG",
    "DetectorConfig",
    "CameraWorker",
    "CameraManager",
    "CameraCalibration",
    "Track",
    "DartDetector",
    "classify_point",
    "dart_label",
    "SEGMENT_ORDER",
]
