"""Vergleicht dunkle Blobs vs. absdiff nach Flacker-Filterung."""
from __future__ import annotations

import sys
import time
from collections import deque

import cv2
import numpy as np

sys.path.insert(0, ".")
from vision.detector import DetectorConfig, CameraManager  # noqa: E402

cfg = DetectorConfig.from_file("config/vision.json")
manager = CameraManager(cfg)
manager.start()
time.sleep(1.0)

buffers = {cid: [] for cid in manager.workers}
recent = {cid: deque(maxlen=int(cfg["temporal_median_frames"])) for cid in manager.workers}
for _ in range(int(cfg["baseline_warmup"])):
    manager.frames(); time.sleep(0.033)
for _ in range(int(cfg["baseline_frames"])):
    for cid, frame in manager.frames().items():
        buffers[cid].append(cv2.GaussianBlur(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY), (5, 5), 0))
    time.sleep(0.033)
baselines = {cid: np.median(np.stack(b), axis=0).astype(np.uint8) for cid, b in buffers.items() if b}
baseline_std = {cid: np.std(np.stack(b), axis=0).astype(np.float32) for cid, b in buffers.items() if b}

threshold = int(cfg["motion_threshold"])
margin = float(cfg["roi_margin"])
kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))


def comps_of(source, base, gray):
    h, w = source.shape
    x0, y0, x1, y1 = int(w*margin), int(h*margin), int(w*(1-margin)), int(h*(1-margin))
    roi = np.zeros_like(source); roi[y0:y1, x0:x1] = source[y0:y1, x0:x1]
    opened = cv2.morphologyEx(roi, cv2.MORPH_OPEN, kernel, iterations=1)
    count, labels, stats, cents = cv2.connectedComponentsWithStats(opened, 8)
    out = []
    for i in range(1, count):
        area = int(stats[i, cv2.CC_STAT_AREA]); bw = int(stats[i, cv2.CC_STAT_WIDTH]); bh = int(stats[i, cv2.CC_STAT_HEIGHT])
        if area < int(cfg["min_blob_area"]) or area > int(cfg["max_blob_area"]): continue
        if bw > int(cfg["max_blob_width"]) or bh > int(cfg["max_blob_height"]): continue
        out.append((area, bw, bh, round(cents[i][0]), round(cents[i][1])))
    return sorted(out, reverse=True)


for sample in range(4):
    print(f"\n--- sample {sample} ---")
    for cid, frame in manager.frames().items():
        base = baselines[cid]
        gray = cv2.GaussianBlur(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY), (5, 5), 0)
        recent[cid].append(gray)
        if len(recent[cid]) >= int(cfg["temporal_median_frames"]):
            gray = np.median(np.stack(recent[cid], axis=0), axis=0).astype(np.uint8)
        _, dark_mask = cv2.threshold(cv2.subtract(base, gray), threshold, 255, cv2.THRESH_BINARY)
        _, abs_mask = cv2.threshold(cv2.absdiff(gray, base), threshold, 255, cv2.THRESH_BINARY)
        abs_mask[baseline_std[cid] > float(cfg["max_baseline_std"])] = 0
        dc = comps_of(dark_mask, base, gray)
        ac = comps_of(abs_mask, base, gray)
        print(f"  {cid}: dark={len(dc)} {dc[:3]} | abs={len(ac)} {ac[:3]}")
    time.sleep(0.2)
manager.stop()
