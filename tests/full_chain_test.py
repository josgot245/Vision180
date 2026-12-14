"""Komplette Kette: echte Kameraframes + synthetischer Dart -> Detector ->
Engine -> DB. Exakt die Verdrahtung aus api/server.py start_vision()."""
from __future__ import annotations

import os
import sys
import time

import cv2
import httpx
import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from api.server import AppState
from vision.detector import DartDetector, DetectorConfig

BASE = "http://127.0.0.1:8000"
CIDS = ("cam_top", "cam_left", "cam_right")


def get_frames(cid: str, n: int = 40):
    out = []
    with httpx.Client(timeout=20) as c:
        for _ in range(n):
            raw = c.get(f"{BASE}/api/frame/{cid}.jpg").content
            img = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR)
            if img is not None:
                out.append(img)
    return out


settings = {
    "db_path": os.path.join(ROOT, "darts_local.db"),
    "audio": {"enabled": False},
    "vision": {"enabled": False},
    "game": {"restore_last_match": True},
}
state = AppState(settings, ROOT)
print("Match:", state.engine.state()["match_id"], "Spieler:",
      [p["name"] for p in state.engine.state()["players"]])
assert state.engine.state()["match_id"] is not None

thrown = []


def on_dart(payload):
    thrown.append(payload)
    state.engine.add_throw({**payload, "source": "auto"})


cfg = DetectorConfig.from_file(os.path.join(ROOT, "config", "vision.json"))
detector = DartDetector(cfg, repository=state.repo, on_dart=on_dart)
print("Kalibrierungen:", sorted(detector.calibrations))

frames = {cid: get_frames(cid) for cid in CIDS}
print("Frames:", {cid: len(f) for cid, f in frames.items()})
for cid in CIDS:
    stack = np.stack([cv2.GaussianBlur(cv2.cvtColor(f, cv2.COLOR_BGR2GRAY), (5, 5), 0)
                      for f in frames[cid][:30]])
    detector._baselines[cid] = np.median(stack, axis=0).astype(np.uint8)
    detector._baseline_std[cid] = np.std(stack, axis=0).astype(np.float32)

# Dart auf T20 in allen Kameras (dunkler Punkt an der Spitze).
for i in range(20):
    for cid in CIDS:
        f = frames[cid][i].copy()
        u, v = detector.calibrations[cid].board_to_pixel(0, 103)
        cv2.circle(f, (int(round(u)), int(round(v))), 6, (10, 10, 10), -1)
        _, centers, motion = detector._motion_and_candidates(cid, f)
        detector._motion_levels[cid] = motion
        detector._update_tracks(cid, centers)
    detector._state_step()

print("Erkannte Würfe:", [(t["label"], t["votes"]) for t in thrown])
engage = state.engine.state()
print("Engine:", {"remaining": engage.get("remaining"), "turn_total": engage["turn_total"],
                  "throws": len(engage["throws"])})
assert len(thrown) >= 1, "Detektor hat keinen Dart erkannt"
assert engage["turn_total"] > 0, "Engine hat den Wurf nicht gewertet"
assert len(engage["throws"]) >= 1, "Wurf nicht in der DB"

state.shutdown()
print("\nKOMPLETTE KETTE OK")
