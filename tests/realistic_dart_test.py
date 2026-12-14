"""Synthetische Darts mit Schaft/Flight in echten Frames - realistischere Probe."""
from __future__ import annotations

import math
import os
import sys
import time

import cv2
import httpx
import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from database.models import DartsRepository
from vision.detector import DartDetector, DetectorConfig

BASE = "http://127.0.0.1:8000"
CIDS = ("cam_top", "cam_left", "cam_right")


def get_frames(cid, n=40):
    out = []
    with httpx.Client(timeout=20) as c:
        for _ in range(n):
            raw = c.get(f"{BASE}/api/frame/{cid}.jpg").content
            img = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR)
            if img is not None:
                out.append(img)
            time.sleep(0.03)
    return out


def draw_dart(frame, u, v, angle_deg):
    """Dartspitze bei (u,v), Schaft zeigt in Richtung angle_deg."""
    a = math.radians(angle_deg)
    dx, dy = math.sin(a), -math.cos(a)
    tip = (int(round(u)), int(round(v)))
    end = (int(round(u + 26 * dx)), int(round(v + 26 * dy)))
    cv2.line(frame, tip, end, (15, 12, 10), 2, cv2.LINE_AA)
    # Flight am hinteren Ende
    cx, cy = u + 30 * dx, v + 30 * dy
    fw = math.radians(angle_deg + 90)
    fx, fy = math.sin(fw), -math.cos(fw)
    p1 = (int(cx + 7 * fx), int(cy + 7 * fy))
    p2 = (int(cx - 7 * fx), int(cy - 7 * fy))
    cv2.line(frame, p1, p2, (25, 20, 18), 5, cv2.LINE_AA)
    return tip


for angle in (0, 45, 120, 210, 300):
    cfg = DetectorConfig.from_file(os.path.join(ROOT, "config", "vision.json"))
    repo = DartsRepository(os.path.join(ROOT, "darts_local.db"))
    thrown = []
    d = DartDetector(cfg, repository=repo, on_dart=thrown.append)
    frames = {cid: get_frames(cid) for cid in CIDS}
    for cid in CIDS:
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
    print(f"angle={angle:3d}: throws={[(t['label'], t['votes'], len(t['outliers'])) for t in thrown]} "
          f"candidates={d._candidate_counts} state={d.state}")
    repo.dispose()
