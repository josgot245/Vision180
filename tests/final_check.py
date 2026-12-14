"""Schnellprüfung des kompletten Systems gegen den laufenden Server.

Aufruf:
    python tests/final_check.py

Prüft Health, Match, Kameras, Kalibrierung, Detektor-Baselines und SQLite.
Es werden keine Würfe erzeugt und keine Daten verändert.
"""
from __future__ import annotations

import os
import sqlite3
import sys

import httpx

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BASE = "http://127.0.0.1:8000"
CIDS = ("cam_top", "cam_left", "cam_right")

results: list[tuple[bool, str]] = []


def check(ok: bool, label: str, detail: str = "") -> None:
    results.append((bool(ok), label + (f" – {detail}" if detail else "")))


with httpx.Client(timeout=10) as client:
    try:
        health = client.get(f"{BASE}/api/health").json()
        check(health.get("ok") is True, "Server/Health")
    except Exception as exc:
        check(False, "Server/Health", str(exc))
        print("\n".join(f"{'OK  ' if ok else 'FAIL'} {m}" for ok, m in results))
        raise SystemExit(1)

    snap = client.get(f"{BASE}/api/snapshot").json()
    state, detector = snap["state"], snap["detector"]
    check(state.get("match_id") is not None, "Aktives Match",
          f"match_id={state.get('match_id')}")
    check(len(state.get("players", [])) >= 2, "Spieler",
          ", ".join(p["name"] for p in state.get("players", [])))

    cams = detector.get("cameras", {})
    for cid in CIDS:
        cam = cams.get(cid, {})
        check(cam.get("opened") is True, f"Kamera {cid}",
              f"{cam.get('fourcc')} {cam.get('width')}x{cam.get('height')}@{cam.get('fps', 0):.0f}")

    calibrated = set(detector.get("calibrated", []))
    check(calibrated == set(CIDS), "Kalibrierung (3 Kameras)",
          ", ".join(sorted(calibrated)))

    debug = detector.get("debug", {})
    ready = set(debug.get("baseline_ready", []))
    check(ready == set(CIDS), "Detektor-Baselines", ", ".join(sorted(ready)))
    check(detector.get("state") == "IDLE", "Detektor bereit",
          f"state={detector.get('state')}")

    frames_ok = 0
    for cid in CIDS:
        raw = client.get(f"{BASE}/api/frame/{cid}.jpg").content
        frames_ok += 1 if len(raw) > 5000 else 0
    check(frames_ok == 3, "Live-Frames", f"{frames_ok}/3")

db_path = os.path.join(ROOT, "darts_local.db")
with sqlite3.connect(db_path) as conn:
    counts = {
        "players": conn.execute("SELECT COUNT(*) FROM players").fetchone()[0],
        "matches": conn.execute("SELECT COUNT(*) FROM matches").fetchone()[0],
        "throws": conn.execute("SELECT COUNT(*) FROM throws").fetchone()[0],
        "calibrations": conn.execute("SELECT COUNT(*) FROM calibration_profiles").fetchone()[0],
    }
check(counts["calibrations"] >= 3, "Kalibrierungen in SQLite",
      str(counts["calibrations"]))
check(counts["throws"] == 0, "Testwürfe aufgeräumt", f"throws={counts['throws']}")

for ok, msg in results:
    print(f"{'OK  ' if ok else 'FAIL'} {msg}")
failed = sum(1 for ok, _ in results if not ok)
print(f"\n{len(results) - failed}/{len(results)} Prüfungen OK")
sys.exit(1 if failed else 0)
