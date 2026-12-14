"""Analysiert die Referenzbilder aus C:\\Users\\Josh\\Pictures\\dartsc numerisch."""
from __future__ import annotations

import os

import cv2
import numpy as np

SRC = r"C:\Users\Josh\Pictures\dartsc"
CHARS = ' .:-=+*#%@'


def ascii_map(gray: np.ndarray, rows: int = 22, cols: int = 60, hi: float = 255.0) -> str:
    h, w = gray.shape
    out = []
    for y in range(rows):
        line = []
        for x in range(cols):
            block = gray[y * h // rows:(y + 1) * h // rows,
                         x * w // cols:(x + 1) * w // cols]
            v = float(np.mean(block))
            i = int(np.clip(v / hi * (len(CHARS) - 1), 0, len(CHARS) - 1))
            line.append(CHARS[i])
        out.append(''.join(line))
    return '\n'.join(out)


for name in sorted(os.listdir(SRC)):
    path = os.path.join(SRC, name)
    img = cv2.imread(path, cv2.IMREAD_COLOR)
    if img is None:
        print(f"\n=== {name}: nicht lesbar ===")
        continue
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    print(f"\n=== {name}: {img.shape[1]}x{img.shape[0]} "
          f"mean={gray.mean():.1f} std={gray.std():.1f} ===")
    print(ascii_map(gray))
