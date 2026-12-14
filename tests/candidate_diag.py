"""Zeigt, welche Blobs ohne Dart als Kandidaten durchkommen."""
from __future__ import annotations

import os
import sys

import cv2
import httpx
import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from vision.detector import DetectorConfig

BASE = "http://127.0.0.1:8000"
cfg = DetectorConfig.from_file(os.path.join(ROOT, "config", "vision.json"))


def get_frames(cid: str, n: int = 40):
    out = []
    with httpx.Client(timeout=20) as c:
        for _ in range(n):
            raw = c.get(f"{BASE}/api/frame/{cid}.jpg").content
            img = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR)
            if img is not None:
                out.append(img)
    return out


for cid in ("cam_top", "cam_left", "cam_right"):
    frames = get_frames(cid)
    grays = [cv2.GaussianBlur(cv2.cvtColor(f, cv2.COLOR_BGR2GRAY), (5, 5), 0)
             for f in frames]
    base = np.median(np.stack(grays[:30]), axis=0).astype(np.uint8)
    std = np.std(np.stack(grays[:30]), axis=0).astype(np.float32)
    gray = np.median(np.stack(grays[-5:]), axis=0).astype(np.uint8)
    diff = cv2.absdiff(gray, base)
    _, mask = cv2.threshold(diff, int(cfg["motion_threshold"]), 255, cv2.THRESH_BINARY)
    before = int(np.count_nonzero(mask))
    mask[std > float(cfg["max_baseline_std"])] = 0
    after = int(np.count_nonzero(mask))
    h, w = mask.shape
    margin = float(cfg["roi_margin"])
    roi = np.zeros_like(mask)
    x0, y0 = int(w * margin), int(h * margin)
    x1, y1 = int(w * (1 - margin)), int(h * (1 - margin))
    roi[y0:y1, x0:x1] = mask[y0:y1, x0:x1]
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))
    opened = cv2.morphologyEx(roi, cv2.MORPH_OPEN, kernel, iterations=1)
    count, labels, stats, cents = cv2.connectedComponentsWithStats(opened, 8)
    print(f"\n=== {cid} ===")
    print(f"diff mean={diff.mean():.2f} max={diff.max()} "
          f"mask pixels before={before} after-std={after} "
          f"std percentiles={[round(float(np.percentile(std,p)),1) for p in (50,75,90,99)]}")
    print(f"components={count-1}")
    rows = []
    for i in range(1, count):
        area = int(stats[i, cv2.CC_STAT_AREA])
        bw, bh = int(stats[i, cv2.CC_STAT_WIDTH]), int(stats[i, cv2.CC_STAT_HEIGHT])
        cx, cy = cents[i]
        ok = (area >= int(cfg["min_blob_area"]) and area <= int(cfg["max_blob_area"])
              and bw <= int(cfg["max_blob_width"]) and bh <= int(cfg["max_blob_height"]))
        rows.append((area, bw, bh, round(float(cx)), round(float(cy)), ok))
    rows.sort(reverse=True)
    for r in rows[:15]:
        print(f"  area={r[0]:5d} w={r[1]:3d} h={r[2]:3d} at=({r[3]:4d},{r[4]:4d}) keep={r[5]}")
