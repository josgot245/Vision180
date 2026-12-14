"""Testet die komplette Erkennungskette mit echten Frames + synthetischem Dart.

Zeigt, an welcher Stelle die Kette hängt: Kalibrierung -> Baseline ->
Kandidaten -> Tracks -> Fusion -> Wurf.
"""
from __future__ import annotations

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


def frames_for(camera_id: str, count: int = 40) -> list[np.ndarray]:
    out = []
    with httpx.Client(timeout=20) as client:
        for _ in range(count):
            raw = client.get(f"{BASE}/api/frame/{camera_id}.jpg").content
            img = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR)
            if img is not None:
                out.append(img)
            time.sleep(0.03)
    return out


def main() -> None:
    cfg = DetectorConfig.from_file(os.path.join(ROOT, "config", "vision.json"))
    repo = DartsRepository(os.path.join(ROOT, "darts_local.db"))
    thrown: list = []
    events: list = []
    detector = DartDetector(
        cfg, repository=repo,
        on_dart=lambda p: thrown.append(p),
        on_event=lambda k, p: events.append((k, p)),
    )
    print("Kalibrierungen:", sorted(detector.calibrations))
    for cid in CIDS:
        cal = detector.calibrations.get(cid)
        if cal is None:
            print(f"  {cid}: KEINE Kalibrierung")
            continue
        pts = {label: tuple(round(v, 1) for v in cal.board_to_pixel(*p))
               for label, p in {
                   "T20": (0, 103), "BULL": (0, 0), "D20": (0, 168),
                   "RIGHT": (168, 0), "LEFT": (-168, 0), "BOTTOM": (0, -168),
               }.items()}
        print(f"  {cid}: {pts}")

    captured = {cid: frames_for(cid) for cid in CIDS}
    print("Frames:", {cid: len(f) for cid, f in captured.items()})
    if any(len(f) < 20 for f in captured.values()):
        print("Zu wenig Frames - Server/Kameras prüfen")
        return

    # Baseline direkt aus den ersten 30 Frames lernen (wie im Live-Betrieb).
    for cid in CIDS:
        stack = np.stack([cv2.GaussianBlur(cv2.cvtColor(f, cv2.COLOR_BGR2GRAY), (5, 5), 0)
                          for f in captured[cid][:30]])
        detector._baselines[cid] = np.median(stack, axis=0).astype(np.uint8)
        detector._baseline_std[cid] = np.std(stack, axis=0).astype(np.float32)

    print("\n--- Phase 1: leere Frames (Fehlalarme?) ---")
    for i in range(20):
        for cid in CIDS:
            frame = captured[cid][i]
            _, centers, motion = detector._motion_and_candidates(cid, frame)
            detector._motion_levels[cid] = motion
            detector._update_tracks(cid, centers)
        detector._state_step()
    print("Kandidaten:", detector._candidate_counts)
    print("Tracks:", {cid: len(t) for cid, t in detector._tracks.items()})
    print("State:", detector.state, "Würfe:", len(thrown))

    detector.reset()
    detector._baselines = {}
    for cid in CIDS:
        stack = np.stack([cv2.GaussianBlur(cv2.cvtColor(f, cv2.COLOR_BGR2GRAY), (5, 5), 0)
                          for f in captured[cid][:30]])
        detector._baselines[cid] = np.median(stack, axis=0).astype(np.uint8)
        detector._baseline_std[cid] = np.std(stack, axis=0).astype(np.float32)

    print("\n--- Phase 2: synthetischer Dart auf T20 in allen Kameras ---")
    for i in range(30):
        for cid in CIDS:
            frame = captured[cid][i].copy()
            cal = detector.calibrations.get(cid)
            if cal is not None:
                u, v = cal.board_to_pixel(0, 103)
                cv2.circle(frame, (int(round(u)), int(round(v))), 6, (10, 10, 10), -1)
            _, centers, motion = detector._motion_and_candidates(cid, frame)
            detector._motion_levels[cid] = motion
            detector._update_tracks(cid, centers)
        detector._state_step()
        if i in (5, 10, 15, 20, 25, 29):
            print(f"  frame {i}: candidates={detector._candidate_counts} "
                  f"confirmed={ {c: len(t) for c, t in detector._confirmed.items()} } "
                  f"streak={detector._stable_streak} state={detector.state} "
                  f"motion={ {c: round(m, 1) for c, m in detector._motion_levels.items()} }")
    print("Würfe:", thrown)
    print("Events:", [k for k, _ in events if k in
                      ("motion_started", "dart_stuck", "fusion_rejected", "darts_removed")][:20])
    repo.dispose()


if __name__ == "__main__":
    main()
