"""Analysiert gespeicherte Live-Frames auf dunkle, dartähnliche Objekte."""
from __future__ import annotations

import cv2
import numpy as np

for camera_id in ["cam_top", "cam_left", "cam_right"]:
    frame = cv2.imread(f"tests/live/{camera_id}.jpg")
    if frame is None:
        continue
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    h, w = gray.shape
    # Lokaler Hintergrund: stark geglättet. Dunkle Objekte heben sich ab.
    bg = cv2.GaussianBlur(gray, (0, 0), 35)
    dark = cv2.subtract(bg, gray)
    _, mask = cv2.threshold(dark, 35, 255, cv2.THRESH_BINARY)
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, kernel)
    count, labels, stats, centroids = cv2.connectedComponentsWithStats(mask, 8)
    blobs = []
    for i in range(1, count):
        area = int(stats[i, cv2.CC_STAT_AREA])
        bw = int(stats[i, cv2.CC_STAT_WIDTH])
        bh = int(stats[i, cv2.CC_STAT_HEIGHT])
        if area < 25 or bw > 120 or bh > 200:
            continue
        blobs.append((area, bw, bh, round(centroids[i][0]), round(centroids[i][1])))
    blobs.sort(reverse=True)
    print(f"{camera_id}: luma={gray.mean():.1f} dark_blobs={blobs[:8]}")
