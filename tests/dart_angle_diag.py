"""Diagnose: warum erkennt der Detektor manche Dart-Winkel nicht?"""
from __future__ import annotations

import math
import os
import sys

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


def frames_for(cid, n=40):
    out = []
    with httpx.Client(timeout=20) as c:
        for _ in range(n):
            raw = c.get(f"{BASE}/api/frame/{cid}.jpg").content
            img = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR)
            if img is not None:
                out.append(img)
    return out


def draw_dart(frame, u, v, angle_deg):
    a = math.radians(angle_deg)
    dx, dy = math.sin(a), -math.cos(a)
    tip = (int(round(u)), int(round(v)))
    end = (int(round(u + 26 * dx)), int(round(v + 26 * dy)))
    cv2.line(frame, tip, end, (15, 12, 10), 2, cv2.LINE_AA)
    cx, cy = u + 30 * dx, v + 30 * dy
    fw = math.radians(angle_deg + 90)
    fx, fy = math.sin(fw), -math.cos(fw)
    p1 = (int(cx + 7 * fx), int(cy + 7 * fy))
    p2 = (int(cx - 7 * fx), int(cy - 7 * fy))
    cv2.line(frame, p1, p2, (25, 20, 18), 5, cv2.LINE_AA)


cfg = DetectorConfig.from_file(os.path.join(ROOT, "config", "vision.json"))
state = AppState({"db_path": os.path.join(ROOT, "darts_local.db"),
                  "audio": {"enabled": False}, "vision": {"enabled": False}}, ROOT)
frames = {cid: frames_for(cid) for cid in CIDS}

for angle in (0, 45, 120, 210, 300):
    d = DartDetector(cfg, repository=None)
    for cid in CIDS:
        stack = np.stack([cv2.GaussianBlur(cv2.cvtColor(f, cv2.COLOR_BGR2GRAY), (5, 5), 0)
                          for f in frames[cid][:30]])
        d._baselines[cid] = np.median(stack, axis=0).astype(np.uint8)
        d._baseline_std[cid] = np.std(stack, axis=0).astype(np.float32)
        # Kalibrierung aus der laufenden App übernehmen
        d.calibrations[cid] = state.detector.calibrations[cid] if state.detector else None
    # Eigene Kalibrierungen laden
    from database.models import DartsRepository
    repo = DartsRepository(os.path.join(ROOT, "darts_local.db"))
    from vision.detector import CameraCalibration
    for cid in CIDS:
        p = repo.get_calibration(cid)
        if p:
            d.calibrations[cid] = CameraCalibration(cid, np.asarray(p.homography, dtype=np.float64))
    repo.dispose()

    for i in range(20):
        for cid in CIDS:
            f = frames[cid][i].copy()
            u, v = d.calibrations[cid].board_to_pixel(0, 103)
            draw_dart(f, u, v, angle)
            _, centers, motion = d._motion_and_candidates(cid, f)
            d._motion_levels[cid] = motion
            d._update_tracks(cid, centers)
        d._state_step()

    pts = []
    for cid in CIDS:
        for t in d._confirmed.get(cid, []):
            x, y = d.calibrations[cid].pixel_to_board(t.u, t.v)
            pts.append((cid, round(x, 1), round(y, 1), round(math.degrees(math.atan2(x, y)), 1)))
    print(f"angle={angle:3d}: state={d.state} confirmed={pts}")
    if len(pts) >= 2:
        xs = [p[1] for p in pts]
        ys = [p[2] for p in pts]
        print(f"   spread x={max(xs)-min(xs):.1f}mm y={max(ys)-min(ys):.1f}mm "
              f"radius_cfg={cfg['fusion_radius_mm']}")
state.shutdown()
