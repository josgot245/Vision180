"""
api/server.py
=============

Lokaler FastAPI-Server:
* REST für Spieler, Matches, Würfe, Kalibrierung, Statistik, Konfiguration
* WebSocket /ws für Echtzeit-Updates (Wurf, Frame, Caller, Detector-Status)
* statisches Frontend ohne CDN

Der Server lauscht standardmäßig nur auf 127.0.0.1. Es gibt keine
Internetverbindung und keine Cloud-Komponenten.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import logging
import math
import os
import shutil
import subprocess
import threading
import time
from logging.handlers import RotatingFileHandler
from typing import Any, Dict, List, Optional, Set

import cv2
import numpy as np
from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.encoders import jsonable_encoder
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from audio import Caller
from database.models import DartsRepository
from database.stats import player_stats
from game.engine import GameEngine
from vision.detector import DetectorConfig, DartDetector

APP_VERSION = "1.0.1"

logger = logging.getLogger("vision180.server")


# --------------------------------------------------------------------------- #
# Request-Modelle
# --------------------------------------------------------------------------- #

class PlayerCreate(BaseModel):
    name: str
    color: str = "#4dd2ff"
    avatar: str = ""


class PlayerUpdate(BaseModel):
    name: Optional[str] = None
    color: Optional[str] = None
    avatar: Optional[str] = None


class StartMatch(BaseModel):
    mode: str = "x01"
    players: List[int]
    settings: Dict[str, Any] = {}


class ManualThrow(BaseModel):
    segment: int
    multiplier: int
    x: float = 0.0
    y: float = 0.0


class CorrectThrow(BaseModel):
    throw_id: int
    segment: int
    multiplier: int


class BotSettings(BaseModel):
    target_average: float


class CalibrationRequest(BaseModel):
    points: List[List[float]]
    board_points: Optional[List[List[float]]] = None
    intrinsics: Optional[Dict[str, Any]] = None
    name: str = ""


class AutoCalibrationRequest(BaseModel):
    # Klick auf das 20-Feld oben am Board (native Kamerakoordinaten).
    # Ohne Angabe wird angenommen, dass 20 oben liegt.
    orientation: Optional[List[float]] = None


class AutoAllCalibrationRequest(BaseModel):
    orientations: Optional[Dict[str, List[float]]] = None
    only_missing: bool = True


class QuickCalibrationRequest(BaseModel):
    center: List[float]
    outer: List[float]


class SettingsUpdate(BaseModel):
    values: Dict[str, Any]


# --------------------------------------------------------------------------- #
# Anwendungszustand
# --------------------------------------------------------------------------- #

class AppState:
    def __init__(self, settings: Dict[str, Any], root_dir: str) -> None:
        self.settings = settings
        self.root_dir = root_dir
        self._setup_logging()
        self.settings_path = os.path.join(root_dir, "config", "settings.json")

        self.repo = DartsRepository(settings.get("db_path", "darts_local.db"))
        self.clients: Set[WebSocket] = set()
        self.loop: Optional[asyncio.AbstractEventLoop] = None
        self._ws_lock = threading.Lock()

        audio_cfg = settings.get("audio", {})
        self.caller = Caller(
            enabled=bool(audio_cfg.get("enabled", True)),
            language=str(audio_cfg.get("language", "de-DE")),
            emitter=self.emit,
            voice_dir=os.path.join(
                root_dir, str(audio_cfg.get("voice_dir", "audio/voice"))
            ),
            voice_pack=audio_cfg.get("voice_pack"),
        )
        self.engine = GameEngine(
            self.repo,
            emitter=self.emit,
            bot_target_average=float(
                settings.get("game", {}).get("bot_target_average", 60)
            ),
        )
        self.detector: Optional[DartDetector] = None
        self.frame_cache: Dict[str, bytes] = {}
        self._stop = threading.Event()
        self._threads: List[threading.Thread] = []
        self.calib_points: Dict[str, List[List[float]]] = {}

        # Nach einem Server-Neustart darf das letzte laufende Match nicht
        # verloren gehen: ohne aktives Match lehnt GameEngine.add_throw() jeden
        # erkannten Dart mit "Kein aktives Match" ab und es wird nichts
        # gewertet. Standardmäßig das jüngste unfertige Match fortsetzen.
        if bool(settings.get("game", {}).get("restore_last_match", True)):
            self.restore_last_match()

    def _setup_logging(self) -> None:
        """Datei-Log nach logs/vision180.log (rotierend, 2 MB x 3)."""
        try:
            log_dir = os.path.join(self.root_dir, "logs")
            os.makedirs(log_dir, exist_ok=True)
            handler = RotatingFileHandler(
                os.path.join(log_dir, "vision180.log"),
                maxBytes=2_000_000,
                backupCount=3,
                encoding="utf-8",
            )
            handler.setFormatter(
                logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s")
            )
            root = logging.getLogger("vision180")
            root.setLevel(logging.DEBUG)
            if not any(
                isinstance(h, RotatingFileHandler)
                and getattr(h, "baseFilename", "") == handler.baseFilename
                for h in root.handlers
            ):
                root.addHandler(handler)
            root.propagate = False
        except Exception as exc:  # Log darf den Start nie verhindern
            print(f"[WARN] Logging nicht eingerichtet: {exc}")

    # -- Events ------------------------------------------------------------ #

    def restore_last_match(self, match_id: Optional[int] = None) -> Optional[Dict[str, Any]]:
        """Setzt das jüngste laufende Match (oder ein bestimmtes) fort.

        Gibt None zurück, wenn kein passendes Match in der DB liegt.
        Fehler werden bewusst nicht nach oben geworfen: ein defektes altes
        Match darf den Serverstart nicht verhindern.
        """
        from sqlalchemy import select

        from database.models import Match

        target_id = match_id
        if target_id is None:
            with self.repo.Session() as session:
                row = session.scalar(
                    select(Match)
                    .where(Match.status == "running")
                    .order_by(Match.id.desc())
                )
                target_id = row.id if row is not None else None
        if target_id is None:
            return None
        try:
            return self.engine.load_match(target_id)
        except Exception as exc:
            print(f"[WARN] Match {target_id} konnte nicht fortgesetzt werden: {exc}")
            return None


    def emit(self, event: str, payload: Dict[str, Any]) -> None:
        """Thread-sicherer Event-Broadcast (auch aus Kamera-Threads)."""
        try:
            if event != "frame":  # Bilddaten wuerden das Log fluten
                logger.info("event=%s payload=%s", event, str(payload)[:300])
        except Exception:
            pass
        # Turn beendet (3. Dart, Bust, Game Shot oder manuell): Der Detektor
        # wartet auf das Entnehmen aller Darts und wertet bis dahin nichts
        # mehr - auch keine Phantom-Treffer beim Herausziehen.
        if event in ("turn_end", "turn_end_manual"):
            detector = getattr(self, "detector", None)
            if detector is not None:
                detector.begin_takeout_wait()
        if event == "match_cancelled":
            detector = getattr(self, "detector", None)
            if detector is not None:
                detector.reset_after_match_cancel()
        if event == "hand_takeout_empty":
            # Spieler hat die Darts per Hand entnommen, bevor die Aufnahme
            # komplett war: offene Darts als Miss werten, Zug beenden.
            try:
                self.engine.record_remaining_misses()
            except Exception as exc:
                print(f"[WARN] record_remaining_misses: {exc}")
        if event in (
            "call",
            "darts_removed",
            "turn_end",
            "match_started",
            "match_cancelled",
            "leg_started",
            "match_end",
            "state",
        ):
            self.caller.call_event(event, payload)
        # send_json() nutzt reines json.dumps ohne FastAPI-Encoder. Ohne
        # jsonable_encoder brechen Events mit datetime/numpy-Werten die WS.
        message = jsonable_encoder({"event": event, "payload": payload, "ts": time.time()})
        if self.loop is None:
            return
        try:
            asyncio.run_coroutine_threadsafe(self._broadcast(message), self.loop)
        except Exception:
            pass

    async def _broadcast(self, message: Dict[str, Any]) -> None:
        dead: List[WebSocket] = []
        with self._ws_lock:
            clients = list(self.clients)
        for client in clients:
            try:
                await client.send_json(message)
            except Exception:
                dead.append(client)
        if dead:
            with self._ws_lock:
                for client in dead:
                    self.clients.discard(client)

    async def connect(self, websocket: WebSocket) -> None:
        await websocket.accept()
        with self._ws_lock:
            self.clients.add(websocket)
        await websocket.send_json(
            jsonable_encoder({"event": "hello", "payload": self.snapshot(), "ts": time.time()})
        )

    def disconnect(self, websocket: WebSocket) -> None:
        with self._ws_lock:
            self.clients.discard(websocket)

    def snapshot(self) -> Dict[str, Any]:
        return {
            "players": [p.as_dict() for p in self.repo.list_players()],
            "state": self.engine.state(),
            "detector": self.detector.status() if self.detector else {"state": "disabled"},
            "config": self.settings,
        }

    # -- Vision ------------------------------------------------------------ #

    def start_vision(self) -> None:
        vision = self.settings.get("vision", {})
        if not vision.get("enabled", False):
            return
        cfg_path = os.path.join(self.root_dir, vision.get("config_path", "config/vision.json"))
        cfg = DetectorConfig.from_file(cfg_path)
        self.calib_points = {str(c["id"]): [] for c in cfg["cameras"]}

        if vision.get("simulate", False):
            self._start_simulator(cfg)
            return

        def on_dart(payload: Dict[str, Any]) -> bool:
            try:
                self.engine.add_throw({**payload, "source": "auto"})
                return True
            except Exception as exc:
                self.emit("error", {"message": f"Wurf nicht gespeichert: {exc}"})
                return False

        self.detector = DartDetector(
            cfg,
            repository=self.repo,
            on_dart=on_dart,
            on_event=lambda kind, payload: self.emit(kind, payload),
        )
        self.detector.start()

        if vision.get("auto_calibrate_on_start", False):
            thread = threading.Thread(
                target=self._auto_calibrate_on_start, name="auto-calib", daemon=True
            )
            thread.start()
            self._threads.append(thread)

    def _auto_calibrate_on_start(self) -> None:
        """Kalibriert beim Start automatisch, sobald Kamerabilder da sind.

        Läuft im Hintergrund, damit der Server sofort erreichbar bleibt.
        Bereits in der DB gespeicherte Kalibrierungen bleiben unangetastet.
        """
        detector = self.detector
        if detector is None:
            return
        for _ in range(40):  # maximal 10 s auf Bilder warten
            if self._stop.is_set():
                return
            frames = [detector.latest_frame(cid) for cid in detector.manager.workers]
            if frames and all(frame is not None for frame in frames):
                break
            time.sleep(0.25)
        if self._stop.is_set():
            return
        try:
            result = detector.auto_calibrate_all(only_missing=True)
            self._store_calibration_points(result)
            self.emit("auto_calibration_done", result)
        except Exception as exc:
            self.emit("error", {"message": f"Auto-Kalibrierung fehlgeschlagen: {exc}"})

    def _store_calibration_points(self, result: Dict[str, Any]) -> None:
        for camera_id, entry in (result.get("results") or {}).items():
            points = entry.get("points") if isinstance(entry, dict) else None
            if points:
                self.calib_points[camera_id] = points
                self.emit("calibration_points", {
                    "camera_id": camera_id, "points": points
                })

    def _start_simulator(self, cfg: DetectorConfig) -> None:
        """Synthetische Board-Frames, damit UI/API ohne Hardware testbar sind."""
        width, height = int(cfg["width"]), int(cfg["height"])

        def loop() -> None:
            while not self._stop.is_set():
                frame = self._synthetic_board(width, height)
                ok, buffer = cv2.imencode(
                    ".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), 70]
                )
                if ok:
                    for camera_id in self.calib_points:
                        self.frame_cache[camera_id] = buffer.tobytes()
                self._stop.wait(1.0 / 15.0)

        thread = threading.Thread(target=loop, name="vision-simulator", daemon=True)
        thread.start()
        self._threads.append(thread)
        self.emit("simulation", {"enabled": True})

    @staticmethod
    def _synthetic_board(width: int, height: int) -> np.ndarray:
        frame = np.full((height, width, 3), 24, dtype=np.uint8)
        cx, cy = width // 2, height // 2
        radius = int(min(width, height) * 0.42)
        cv2.circle(frame, (cx, cy), radius, (35, 35, 35), -1)
        cv2.circle(frame, (cx, cy), radius, (210, 210, 210), 3)
        for i in range(20):
            angle = math.radians(i * 18.0 - 9.0)
            p1 = (int(cx + radius * math.sin(angle)), int(cy - radius * math.cos(angle)))
            p2 = (
                int(cx + radius * math.sin(angle + math.radians(18))),
                int(cy - radius * math.cos(angle + math.radians(18))),
            )
            cv2.line(frame, (cx, cy), p1, (120, 120, 120), 1)
            cv2.putText(
                frame,
                str(i + 1),
                p2,
                cv2.FONT_HERSHEY_SIMPLEX,
                0.5,
                (200, 200, 200),
                1,
                cv2.LINE_AA,
            )
        cv2.circle(frame, (cx, cy), int(radius * 0.63), (90, 90, 90), 2)
        cv2.circle(frame, (cx, cy), int(radius * 0.05), (0, 0, 220), -1)
        return frame

    def _frame_broadcaster(self) -> None:
        fps = max(1, int(self.settings.get("vision", {}).get("frame_fps", 10)))
        interval = 1.0 / fps
        while not self._stop.is_set():
            for camera_id in list(self.calib_points) or ["cam_top", "cam_left", "cam_right"]:
                raw: Optional[bytes] = None
                if self.detector is not None:
                    raw = self.detector.frame_jpeg(camera_id)
                if raw is None:
                    raw = self.frame_cache.get(camera_id)
                if raw is None:
                    continue
                try:
                    array = np.frombuffer(raw, dtype=np.uint8)
                    image = cv2.imdecode(array, cv2.IMREAD_COLOR)
                    if image is None:
                        continue
                    image = cv2.resize(image, (480, 270))
                    ok, encoded = cv2.imencode(
                        ".jpg", image, [int(cv2.IMWRITE_JPEG_QUALITY), 68]
                    )
                    if not ok:
                        continue
                    self.emit(
                        "frame",
                        {
                            "camera_id": camera_id,
                            "data": base64.b64encode(encoded.tobytes()).decode("ascii"),
                        },
                    )
                except Exception:
                    continue
            self._stop.wait(interval)

    def shutdown(self) -> None:
        self._stop.set()
        if self.detector is not None:
            self.detector.stop()
        for thread in self._threads:
            if thread.is_alive():
                thread.join(timeout=1.5)
        self.repo.dispose()


# --------------------------------------------------------------------------- #
# App-Factory
# --------------------------------------------------------------------------- #

def create_app(settings: Optional[Dict[str, Any]] = None, root_dir: Optional[str] = None) -> FastAPI:
    root = root_dir or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    settings_path = os.path.join(root, "config", "settings.json")
    if settings is None:
        with open(settings_path, "r", encoding="utf-8") as fh:
            settings = json.load(fh)

    state = AppState(settings, root)
    web_dir = os.path.join(root, "web")
    os.makedirs(web_dir, exist_ok=True)

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI):
        state.loop = asyncio.get_running_loop()
        state.start_vision()
        frame_thread = threading.Thread(
            target=state._frame_broadcaster, name="frame-ws", daemon=True
        )
        frame_thread.start()
        state._threads.append(frame_thread)
        state.emit("server_ready", state.snapshot())
        yield
        state.shutdown()

    app = FastAPI(title="Lokales Dart-Scoring-System", lifespan=lifespan)
    app.mount("/static", StaticFiles(directory=web_dir), name="static")

    # -- Health / Snapshot ------------------------------------------------- #

    @app.get("/api/health")
    @app.get("/health")  # Alias für Monitore / alte Bookmarks
    def health() -> Dict[str, Any]:
        return {"ok": True, "time": time.time(), "version": APP_VERSION}

    @app.get("/api/version/check")
    def version_check() -> Dict[str, Any]:
        """Prueft per Git, ob der Remote neuere Commits hat (best effort).

        Ohne Git oder ohne Remote bleibt die Antwort einfach
        update_available=False - die App laeuft voll offline weiter.
        """
        git_exe = shutil.which("git") or next(
            (p for p in (
                r"C:\Program Files\Git\cmd\git.exe",
                os.path.join(os.environ.get("LOCALAPPDATA", ""), r"Programs\Git\cmd\git.exe"),
            ) if p and os.path.exists(p)),
            "git",
        )

        def git(args, timeout=20):
            try:
                r = subprocess.run(
                    [git_exe, *args],
                    cwd=state.root_dir,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=timeout,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                return r.stdout.strip() if r.returncode == 0 else ""
            except Exception:
                return ""

        local = git(["rev-parse", "--short", "HEAD"])
        describe = git(["describe", "--tags", "--always"]) or local or APP_VERSION
        branch = git(["symbolic-ref", "--short", "HEAD"]) or "main"
        remote_url = git(["remote", "get-url", "origin"])
        count = 0
        latest = ""
        if remote_url:
            git(["fetch", "--quiet", "origin", branch], timeout=20)
            ahead = git(["rev-list", "--count", f"HEAD..origin/{branch}"])
            count = int(ahead) if ahead.isdigit() else 0
            if count:
                latest = git(["log", "-1", "--format=%s", f"origin/{branch}"])
        url = ""
        if remote_url.startswith("git@github.com:"):
            url = "https://github.com/" + remote_url.split(":", 1)[1].removesuffix(".git")
        elif remote_url.startswith(("http://", "https://")):
            url = remote_url.removesuffix(".git")
        return {
            "local": describe,
            "commit": local,
            "version": APP_VERSION,
            "branch": branch,
            "update_available": count > 0,
            "new_commits": count,
            "latest_subject": latest,
            "remote_url": url,
        }

    @app.get("/api/snapshot")
    def snapshot() -> Dict[str, Any]:
        return state.snapshot()

    # -- Spieler ----------------------------------------------------------- #

    @app.get("/api/players")
    def list_players() -> List[Dict[str, Any]]:
        return [p.as_dict() for p in state.repo.list_players()]

    @app.post("/api/players", status_code=201)
    def create_player(payload: PlayerCreate) -> Dict[str, Any]:
        if not payload.name.strip():
            raise HTTPException(400, "Name darf nicht leer sein.")
        player = state.repo.create_player(payload.name, payload.color, payload.avatar)
        state.emit("players_changed", state.snapshot())
        return player.as_dict()

    @app.put("/api/players/{player_id}")
    def update_player(player_id: int, payload: PlayerUpdate) -> Dict[str, Any]:
        changes = {k: v for k, v in payload.model_dump().items() if v is not None}
        player = state.repo.update_player(player_id, **changes)
        if player is None:
            raise HTTPException(404, "Spieler nicht gefunden.")
        state.emit("players_changed", state.snapshot())
        return player.as_dict()

    @app.delete("/api/players/{player_id}")
    def delete_player(player_id: int) -> Dict[str, bool]:
        ok = state.repo.delete_player(player_id)
        if not ok:
            raise HTTPException(404, "Spieler nicht gefunden.")
        state.emit("players_changed", state.snapshot())
        return {"ok": True}

    # -- Konfiguration ----------------------------------------------------- #

    @app.get("/api/config")
    def get_config() -> Dict[str, Any]:
        return state.settings

    @app.post("/api/config")
    def update_config(payload: SettingsUpdate) -> Dict[str, Any]:
        def merge(target: Dict[str, Any], source: Dict[str, Any]) -> None:
            for key, value in source.items():
                if isinstance(value, dict) and isinstance(target.get(key), dict):
                    merge(target[key], value)
                else:
                    target[key] = value

        merge(state.settings, payload.values)
        with open(state.settings_path, "w", encoding="utf-8") as fh:
            json.dump(state.settings, fh, indent=2, ensure_ascii=False)
        state.emit("config_changed", state.settings)
        return state.settings

    @app.get("/api/devices")
    def devices() -> List[Dict[str, Any]]:
        from vision.detector import CameraWorker, DetectorConfig

        if state.detector is not None:
            cameras = state.detector.status().get("cameras", {})
            return list(cameras.values())
        cfg_path = os.path.join(
            state.root_dir,
            state.settings.get("vision", {}).get("config_path", "config/vision.json"),
        )
        return CameraWorker.probe_with_config(DetectorConfig.from_file(cfg_path), max_index=4)

    # -- Detector / Kalibrierung ------------------------------------------- #

    @app.get("/api/detector/status")
    def detector_status() -> Dict[str, Any]:
        return state.detector.status() if state.detector else {"state": "disabled"}

    @app.get("/api/detector/debug")
    def detector_debug() -> Dict[str, Any]:
        return state.detector.debug() if state.detector else {"state": "disabled"}

    @app.post("/api/detector/baseline")
    def detector_baseline() -> Dict[str, bool]:
        if state.detector:
            state.detector.capture_baseline()
        return {"ok": True}

    @app.post("/api/detector/reset")
    def detector_reset() -> Dict[str, bool]:
        if state.detector:
            state.detector.reset()
        return {"ok": True}

    @app.post("/api/calibration/{camera_id}")
    def calibrate(camera_id: str, payload: CalibrationRequest) -> Dict[str, Any]:
        if state.detector is None:
            raise HTTPException(400, "Detektor ist nicht aktiv.")
        try:
            result = state.detector.add_calibration(
                camera_id,
                payload.points,
                payload.board_points,
                payload.intrinsics,
                payload.name,
            )
        except Exception as exc:
            raise HTTPException(400, str(exc))
        # Wie bei autodarts: Homografie danach an vielen Ringpunkten verfeinern.
        try:
            frame = state.detector.latest_frame(camera_id)
            if frame is not None:
                refined = state.detector.refine_calibration(camera_id, frame=frame)
                result = {
                    **state.detector.calibrations[camera_id].to_dict(),
                    "refined": refined,
                }
        except Exception:
            pass
        return result

    @app.post("/api/calibration/{camera_id}/quick")
    def quick_calibrate(camera_id: str, payload: QuickCalibrationRequest) -> Dict[str, Any]:
        if state.detector is None:
            raise HTTPException(400, "Detektor ist nicht aktiv.")
        try:
            result = state.detector.quick_calibrate(
                camera_id, payload.center, payload.outer
            )
        except Exception as exc:
            raise HTTPException(400, str(exc))
        state.calib_points[camera_id] = result.get("points", [])
        try:
            frame = state.detector.latest_frame(camera_id)
            if frame is not None:
                result["refined"] = state.detector.refine_calibration(
                    camera_id, frame=frame
                )
        except Exception:
            pass
        return result

    @app.post("/api/calibration/{camera_id}/refine")
    def refine_calibration(camera_id: str) -> Dict[str, Any]:
        """Homografie an Ringkanten nachschärfen (81+ Punkte, wie autodarts)."""
        if state.detector is None:
            raise HTTPException(400, "Detektor ist nicht aktiv.")
        frame = state.detector.latest_frame(camera_id)
        if frame is None:
            raise HTTPException(400, "Kein Kamerabild verfügbar.")
        try:
            return state.detector.refine_calibration(camera_id, frame=frame)
        except Exception as exc:
            raise HTTPException(400, str(exc))

    @app.post("/api/calibration/auto/all")
    def auto_calibrate_all(payload: AutoAllCalibrationRequest = AutoAllCalibrationRequest()) -> Dict[str, Any]:
        if state.detector is None:
            raise HTTPException(400, "Detektor ist nicht aktiv.")
        try:
            result = state.detector.auto_calibrate_all(
                payload.orientations, only_missing=payload.only_missing
            )
            state._store_calibration_points(result)
            return result
        except Exception as exc:
            raise HTTPException(400, str(exc))

    @app.post("/api/calibration/{camera_id}/auto")
    def auto_calibrate(camera_id: str, payload: AutoCalibrationRequest = AutoCalibrationRequest()) -> Dict[str, Any]:
        if state.detector is None:
            raise HTTPException(400, "Detektor ist nicht aktiv.")
        frame = state.detector.latest_frame(camera_id)
        if frame is None:
            raise HTTPException(400, "Kein Kamerabild verfügbar.")
        try:
            result = state.detector.auto_calibrate(
                camera_id, frame, payload.orientation
            )
            state.calib_points[camera_id] = result.get("points", [])
            return result
        except Exception as exc:
            raise HTTPException(400, str(exc))

    @app.get("/api/calibration")
    def calibrations() -> Dict[str, Any]:
        if state.detector is None:
            return {}
        return {
            camera_id: calibration.to_dict()
            for camera_id, calibration in state.detector.calibrations.items()
        }

    @app.post("/api/calibration/{camera_id}/point")
    def add_calibration_point(camera_id: str, point: List[float]) -> Dict[str, Any]:
        points = state.calib_points.setdefault(camera_id, [])
        points.append([float(point[0]), float(point[1])])
        state.emit("calibration_points", {"camera_id": camera_id, "points": list(points)})
        return {"camera_id": camera_id, "points": points}

    @app.post("/api/calibration/{camera_id}/clear")
    def clear_calibration_points(camera_id: str) -> Dict[str, Any]:
        state.calib_points[camera_id] = []
        state.emit("calibration_points", {"camera_id": camera_id, "points": []})
        return {"camera_id": camera_id, "points": []}

    @app.get("/api/frame/composite.jpg")
    def composite_frame() -> Response:
        """Frontalansicht des Boards aus allen Kameras (wie bei autodarts)."""
        raw = state.detector.board_view() if state.detector is not None else None
        if raw is None:
            raise HTTPException(404, "Keine kalibrierte Kamera verfügbar.")
        return Response(content=raw, media_type="image/jpeg")

    @app.get("/api/frame/board/{camera_id}.jpg")
    def board_frame(camera_id: str) -> Response:
        """Eine Kamera auf die Boardebene entzerrt (Kalibrierungs-Prüfung)."""
        raw = (
            state.detector.board_view(camera_id=camera_id)
            if state.detector is not None
            else None
        )
        if raw is None:
            raise HTTPException(404, "Kein kalibriertes Kamerabild verfügbar.")
        return Response(content=raw, media_type="image/jpeg")

    @app.get("/api/frame/{camera_id}.jpg")
    def frame_jpeg(camera_id: str) -> Response:
        raw = None
        if state.detector is not None:
            raw = state.detector.frame_jpeg(camera_id)
        if raw is None:
            raw = state.frame_cache.get(camera_id)
        if raw is None:
            raise HTTPException(404, "Kein Frame verfügbar.")
        return Response(content=raw, media_type="image/jpeg")

    # -- Spiel ------------------------------------------------------------- #

    @app.post("/api/match/start")
    def start_match(payload: StartMatch) -> Dict[str, Any]:
        settings = dict(state.settings.get("game", {}))
        settings.update(payload.settings)
        try:
            result = state.engine.start_match(payload.mode, payload.players, settings)
        except Exception as exc:
            raise HTTPException(400, str(exc))
        return result

    @app.get("/api/match/state")
    def match_state() -> Dict[str, Any]:
        return state.engine.state()

    @app.post("/api/match/resume")
    def resume_match(match_id: Optional[int] = None) -> Dict[str, Any]:
        """Laufendes Match fortsetzen (z. B. nach Server-Neustart)."""
        try:
            result = state.restore_last_match(match_id)
        except Exception as exc:
            raise HTTPException(400, str(exc))
        if result is None:
            raise HTTPException(404, "Kein laufendes Match gefunden.")
        return result

    @app.post("/api/match/cancel")
    def cancel_match() -> Dict[str, Any]:
        """Aktuelles Match ohne Sieger abbrechen (Engine + Detektor zurücksetzen)."""
        try:
            return state.engine.cancel_match()
        except Exception as exc:
            raise HTTPException(400, str(exc))

    @app.get("/api/matches")
    def matches(limit: int = 50) -> List[Dict[str, Any]]:
        from sqlalchemy import select

        from database.models import Match

        with state.repo.Session() as session:
            rows = list(session.scalars(select(Match).order_by(Match.id.desc()).limit(limit)))
        return [m.as_dict() for m in rows]

    @app.post("/api/throw/manual")
    def manual_throw(payload: ManualThrow) -> Dict[str, Any]:
        try:
            return state.engine.manual_throw(
                payload.segment, payload.multiplier, payload.x, payload.y
            )
        except Exception as exc:
            raise HTTPException(400, str(exc))

    @app.post("/api/throw/correct")
    def correct_throw(payload: CorrectThrow) -> Dict[str, Any]:
        try:
            return state.engine.correct_throw(
                payload.throw_id, payload.segment, payload.multiplier
            )
        except Exception as exc:
            raise HTTPException(400, str(exc))

    @app.post("/api/throw/undo")
    def undo_throw() -> Dict[str, Any]:
        result = state.engine.undo_last_throw()
        if state.detector is not None:
            state.detector.note_throw_undone()
        return result

    @app.post("/api/turn/next")
    def next_turn() -> Dict[str, Any]:
        return state.engine.next_turn()

    @app.post("/api/leg/next")
    def next_leg() -> Dict[str, Any]:
        return state.engine.next_leg()

    @app.post("/api/bot/throw")
    def bot_throw() -> Dict[str, Any]:
        try:
            return state.engine.bot_throw()
        except Exception as exc:
            raise HTTPException(400, str(exc))

    @app.post("/api/bot/settings")
    def bot_settings(payload: BotSettings) -> Dict[str, Any]:
        state.engine.bot.set_target(payload.target_average)
        return state.engine.bot.stats()

    @app.get("/api/throws")
    def throws(match_id: Optional[int] = None, leg_id: Optional[int] = None) -> List[Dict[str, Any]]:
        return [t.as_dict() for t in state.repo.list_throws(match_id, leg_id)]

    # -- Statistik --------------------------------------------------------- #

    @app.get("/api/stats/{player_id}")
    def stats(
        player_id: int,
        date_from: Optional[str] = None,
        date_to: Optional[str] = None,
        mode: Optional[str] = None,
    ) -> Dict[str, Any]:
        try:
            return player_stats(state.repo, player_id, date_from, date_to, mode)
        except Exception as exc:
            raise HTTPException(400, str(exc))

    @app.post("/api/audio/test")
    def audio_test() -> Dict[str, bool]:
        state.caller.speak("T20, 60", "test")
        return {"ok": True}

    # -- WebSocket --------------------------------------------------------- #

    @app.websocket("/ws")
    async def websocket_endpoint(websocket: WebSocket) -> None:
        await state.connect(websocket)
        try:
            while True:
                await websocket.receive_text()
        except WebSocketDisconnect:
            state.disconnect(websocket)
        except Exception:
            state.disconnect(websocket)

    # -- Frontend ---------------------------------------------------------- #

    @app.get("/", response_class=FileResponse)
    def index() -> FileResponse:
        return FileResponse(os.path.join(web_dir, "index.html"))

    return app


__all__ = ["create_app", "AppState"]
