"""Stellt die Kameras auf autodarts-Standardwerte zurück.

Aufruf:
    python tests/restore_autodarts_cameras.py

Das Skript nutzt die lokale autodarts-API auf 127.0.0.1:3180. Es setzt alle
drei Kameras auf ihre Default-Werte zurück und beendet/startet die Erkennung,
damit ein hängender Zustand "takeout in progress" verschwindet.

Notwendig, falls unser Detektor vorher manuelle Belichtung/WB gesetzt hat:
Diese Werte bleiben im DirectShow-Treiber gespeichert und überleben den
Prozess-Exit.
"""
from __future__ import annotations

import json
import sys
import time
import urllib.request

BASE = "http://127.0.0.1:3180"
TIMEOUT = 10


def request(path: str, method: str = "GET", body: bytes | None = None):
    req = urllib.request.Request(
        BASE + path,
        data=body,
        method=method,
        headers={"Content-Type": "application/json"} if body else {},
    )
    with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
        raw = resp.read()
    if not raw:
        return None
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return raw.decode("utf-8", "replace")


def main() -> int:
    try:
        state = request("/api/state")
    except Exception as exc:
        print(f"FEHLER: autodarts-API nicht erreichbar: {exc}")
        return 1
    print(f"Vorher: {state.get('status')} / {state.get('event')}")

    for cam in range(3):
        try:
            request(f"/api/cams/controls/{cam}/reset", "POST", b"{}")
            print(f"Kamera {cam}: Controls zurückgesetzt")
        except Exception as exc:
            print(f"Kamera {cam}: FEHLER {exc}")

    try:
        request("/api/stop", "PUT", b"{}")
        request("/api/start", "PUT", b"{}")
    except Exception as exc:
        print(f"FEHLER beim Neustart der Erkennung: {exc}")
        return 1

    # start/stop laufen asynchron; kurz auf den stabilen Zustand warten.
    for _ in range(20):
        state = request("/api/state")
        if state.get("status") == "throw" and state.get("event") == "started":
            break
        time.sleep(0.5)
    print(f"Nachher: {state.get('status')} / {state.get('event')}")
    ok = state.get("status") == "throw" and state.get("event") == "started"
    print("OK" if ok else "WEITERHIN HÄNGEND")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
