"""Hardware-Probe: listet Kameras und testet MJPG/1280x720/30fps.

    python tests/camera_probe.py
"""
from __future__ import annotations

import sys

import cv2

BACKENDS = [
    ("DSHOW", cv2.CAP_DSHOW),
    ("MSMF", cv2.CAP_MSMF),
    ("AUTO", None),
]


def fourcc_str(value: float) -> str:
    code = int(value)
    return "".join(chr((code >> (8 * i)) & 0xFF) for i in range(4))


def probe() -> None:
    print("OpenCV:", cv2.__version__)
    print("Video I/O backends:")
    for line in cv2.getBuildInformation().splitlines():
        if "Video I/O:" in line or "FFMPEG:" in line or "DirectShow:" in line or "Media Foundation:" in line:
            print(" ", line.strip())

    for name, backend in BACKENDS:
        print(f"\n=== {name} ===")
        for index in range(4):
            cap = cv2.VideoCapture(index, backend) if backend is not None else cv2.VideoCapture(index)
            if not cap.isOpened():
                cap.release()
                print(f"  [{index}] nicht geöffnet")
                continue
            cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
            cap.set(cv2.CAP_PROP_FRAME_WIDTH, 1280)
            cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 720)
            cap.set(cv2.CAP_PROP_FPS, 30)
            ok1, frame = cap.read()
            w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
            h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
            fps = float(cap.get(cv2.CAP_PROP_FPS))
            codec = fourcc_str(cap.get(cv2.CAP_PROP_FOURCC))
            print(
                f"  [{index}] backend={cap.getBackendName()} codec={codec!r} "
                f"{w}x{h}@{fps:.1f} frame={'ok' if ok1 and frame is not None else 'FAIL'} "
                f"shape={frame.shape if ok1 and frame is not None else None}"
            )
            cap.release()


if __name__ == "__main__":
    probe()
