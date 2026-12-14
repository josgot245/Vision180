"""Misst Helligkeit/Belichtung für alle Kameras und mehrere Exposure-Werte."""
from __future__ import annotations

import cv2
import numpy as np

EXPOSURES = [-12, -10, -8, -6, -4, -2, 0, 2, 4]


def luminance(frame: np.ndarray) -> float:
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    return float(np.mean(gray))


props = {
    "auto_exposure": getattr(cv2, "CAP_PROP_AUTO_EXPOSURE", None),
    "exposure": cv2.CAP_PROP_EXPOSURE,
    "gain": cv2.CAP_PROP_GAIN,
    "brightness": cv2.CAP_PROP_BRIGHTNESS,
    "contrast": cv2.CAP_PROP_CONTRAST,
    "gamma": cv2.CAP_PROP_GAMMA,
    "auto_wb": getattr(cv2, "CAP_PROP_AUTO_WB", None),
    "wb": getattr(cv2, "CAP_PROP_WB_TEMPERATURE", None),
}

for index in range(3):
    cap = cv2.VideoCapture(index, cv2.CAP_DSHOW)
    cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, 1280)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 720)
    cap.set(cv2.CAP_PROP_FPS, 30)
    cap.set(cv2.CAP_PROP_BRIGHTNESS, 50)
    cap.set(cv2.CAP_PROP_CONTRAST, 50)
    cap.set(cv2.CAP_PROP_GAMMA, 100)
    if props["auto_wb"] is not None:
        cap.set(props["auto_wb"], 0)
    if props["wb"] is not None:
        cap.set(props["wb"], 5000)

    readback = {name: cap.get(prop) for name, prop in props.items() if prop is not None}
    print(f"\n=== Kamera {index} ===")
    print("readback:", readback)

    for exposure in EXPOSURES:
        cap.set(cv2.CAP_PROP_EXPOSURE, float(exposure))
        values = []
        for _ in range(4):
            ok, frame = cap.read()
            if ok:
                values.append(luminance(frame))
        exp_read = cap.get(cv2.CAP_PROP_EXPOSURE)
        print(
            f"  exposure set={exposure:>3} read={exp_read:>6.1f} "
            f"luma={np.mean(values):6.1f} min={min(values):6.1f} max={max(values):6.1f}"
        )
    cap.release()
