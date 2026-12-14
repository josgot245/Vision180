"""Realistischer Dart: Schaft und Flight sind verbunden (ein Blob)."""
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
from vision.detector import CameraCalibration, DartDetector, DetectorConfig
from database.models import DartsRepository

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
    """Dartspitze bei (u,v), durchgehender dunkler Schaft + Flight am Ende."""
    a = math.radians(angle_deg)
    dx, dy = math.sin(a), -math.cos(a)
    tip = (int(round(u)), int(round(v)))
    end = (int(round(u + 32 * dx)), int(round(v + 32 * dy)))
    cv2.line(frame, tip, end, (12, 10, 9), 3, cv2.LINE_AA)
    # Flight direkt am Schaftende (verbunden)
    cx, cy = u + 30 * dx, v + 30 * dy
    fw = math.radians(angle_deg + 90)
    fx, fy = math.sin(fw), -math.cos(fw)
    p1 = (int(cx + 6 * fx), int(cy + 6 * fy))
    p2 = (int(cx - 6 * fx), int(cy - 6 * fy))
    cv2.line(frame, p1, p2, (18, 14, 12), 4, cv2.LINE_AA)


cfg = DetectorConfig.from_file(os.path.join(ROOT, "config", "vision.json"))
frames = {cid: frames_for(cid) for cid in CIDS}
repo = DartsRepository(os.path.join(ROOT, "darts_local.db"))

results = []
for angle in (0, 45, 90, 135, 180, 225, 270, 315):
    d = DartDetector(cfg, repository=None)
    thrown = []
    d.on_dart = thrown.append
    for cid in CIDS:
        p = repo.get_calibration(cid)
        d.calibrations[cid] = CameraCalibration(cid, np.asarray(p.homography, dtype=np.float64))
        stack = np.stack([cv2.GaussianBlur(cv2.cvtColor(f, cv2.COLOR_BGR2GRAY), (5, 5), 0)
                          for f in frames[cid][:30]])
        d._baselines[cid] = np.median(stack, axis=0).astype(np.uint8)
        d._baseline_std[cid] = np.std(stack, axis=0).astype(np.float32)
    for i in range(20):
        for cid in CIDS:
            f = frames[cid][i].copy()
            u, v = d.calibrations[cid].board_to_pixel(0, 103)
            draw_dart(f, u, v, angle)
            _, centers, motion = d._motion_and_candidates(cid, f)
            d._motion_levels[cid] = motion
            d._update_tracks(cid, centers)
        d._state_step()
    label = thrown[0]["label"] if thrown else "-"
    results.append((angle, label, d.state))
    print(f"angle={angle:3d}: label={label:6s} state={d.state} "
          f"cands={d._candidate_counts}")

repo.dispose()
ok = sum(1 for _, l, _ in results if l == "T20")
print(f"\nT20 erkannt: {ok}/{len(results)}")
