"""Prüft, ob die gespeicherten Homografien auf echte Board-Ringe zeigen."""
from __future__ import annotations

import os
import sys

import cv2
import httpx
import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from database.models import DartsRepository
from vision.detector import CameraCalibration

repo = DartsRepository(os.path.join(ROOT, "darts_local.db"))

for cid in ("cam_top", "cam_left", "cam_right"):
    profile = repo.get_calibration(cid)
    if profile is None:
        print(cid, "keine Kalibration")
        continue
    cal = CameraCalibration(cid, np.asarray(profile.homography, dtype=np.float64))
    raw = httpx.get(f"http://127.0.0.1:8000/api/frame/{cid}.jpg", timeout=20).content
    frame = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR)
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    edges = cv2.Canny(cv2.GaussianBlur(gray, (5, 5), 0), 40, 120).astype(np.float32) / 255.0
    h, w = gray.shape
    angles = np.linspace(0, 2 * np.pi, 360, endpoint=False)
    print(f"\n=== {cid} ===")
    for radius_mm in (0, 10, 16, 50, 99, 103, 107, 120, 150, 162, 168, 170, 175, 190):
        xs, ys = [], []
        for a in angles:
            u, v = cal.board_to_pixel(radius_mm * np.cos(a), radius_mm * np.sin(a))
            ui, vi = int(round(u)), int(round(v))
            if 0 <= ui < w and 0 <= vi < h:
                xs.append(ui); ys.append(vi)
        if not xs:
            continue
        vals = edges[ys, xs]
        print(f"  r={radius_mm:4d}mm: n={len(xs):3d} edge_mean={vals.mean():.3f} "
              f"edge>0.2={np.mean(vals > 0.2):.2f}")
repo.dispose()
