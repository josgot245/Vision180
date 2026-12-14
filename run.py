"""
run.py – Einstiegspunkt für das komplett lokale Dart-Scoring-System.

Start:
    python run.py                 # echte Kameras gemäß config/vision.json
    python run.py --simulate      # synthetische Frames, keine Hardware nötig
    python run.py --port 8080
    python run.py --selftest      # nur Tests ausführen, kein Server
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


def load_settings() -> dict:
    path = os.path.join(ROOT, "config", "settings.json")
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def autodarts_running() -> bool:
    """Prüft, ob autodarts-desktop gerade die Kameras hält."""
    if os.name != "nt":
        return False
    try:
        result = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq autodarts-desktop.exe"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return "autodarts-desktop.exe" in (result.stdout or "").lower()
    except Exception:
        return False


def main() -> None:
    parser = argparse.ArgumentParser(description="Lokales Dart-Scoring-System")
    parser.add_argument("--host", default=None)
    parser.add_argument("--port", type=int, default=None)
    parser.add_argument("--simulate", action="store_true", help="Kameras simulieren")
    parser.add_argument("--no-vision", action="store_true", help="Kamera-Pipeline deaktivieren")
    parser.add_argument("--selftest", action="store_true", help="Tests ausführen und beenden")
    args = parser.parse_args()

    if args.selftest:
        import unittest

        suite = unittest.defaultTestLoader.discover(
            os.path.join(ROOT, "tests"), pattern="test_*.py"
        )
        result = unittest.TextTestRunner(verbosity=2).run(suite)
        sys.exit(0 if result.wasSuccessful() else 1)

    settings = load_settings()
    vision = settings.setdefault("vision", {})
    if args.simulate:
        vision["simulate"] = True
        vision["enabled"] = True
    if args.no_vision:
        vision["enabled"] = False

    # autodarts hält die Kameras exklusiv. Niemals gewaltsam beenden und
    # niemals gleichzeitig öffnen: sonst bleibt autodarts in einem falschen
    # Zustand ("takeout in progress") hängen.
    if (
        vision.get("enabled", True)
        and not args.simulate
        and autodarts_running()
    ):
        print(
            "\n  [WARNUNG] autodarts-desktop läuft und belegt die Kameras.\n"
            "  Vision180 startet ohne Kamera-Erkennung, damit autodarts\n"
            "  unverändert weiterläuft. Für die eigene Erkennung autodarts\n"
            "  zuerst schließen und erneut starten.\n"
        )
        vision["enabled"] = False

    from api.server import create_app

    app = create_app(settings, ROOT)
    import uvicorn

    host = args.host or settings.get("server", {}).get("host", "127.0.0.1")
    port = args.port or int(settings.get("server", {}).get("port", 8000))
    print(f"\n  Vision180 läuft auf http://{host}:{port}\n")
    uvicorn.run(app, host=host, port=port, log_level="info")


if __name__ == "__main__":
    main()
