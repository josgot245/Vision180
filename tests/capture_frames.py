"""Einmalig drei Kamera-Frames speichern (für Sichtprüfung/Kalibrierung)."""
from __future__ import annotations

import os
import sys

import cv2

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "captures")
os.makedirs(OUT, exist_ok=True)

for index in range(3):
    cap = cv2.VideoCapture(index, cv2.CAP_DSHOW)
    cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, 1280)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 720)
    cap.set(cv2.CAP_PROP_FPS, 30)
    ok, frame = cap.read()
    if ok:
        path = os.path.join(OUT, f"cam_{index}.jpg")
        cv2.imwrite(path, frame, [int(cv2.IMWRITE_JPEG_QUALITY), 90])
        print(path, frame.shape)
    else:
        print(f"Kamera {index}: kein Frame")
    cap.release()
