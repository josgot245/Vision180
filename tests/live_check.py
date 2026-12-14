"""Live-Check: Endpunkte, Kamera-Status, Schnellkalibrierung, WebSocket."""
from __future__ import annotations

import asyncio
import json
import time

import httpx
import websockets

BASE = "http://127.0.0.1:8000"


async def check_ws(seconds: float = 6.0) -> None:
    counts: dict[str, int] = {}
    errors: list[str] = []
    started = time.time()
    try:
        async with websockets.connect("ws://127.0.0.1:8000/ws", open_timeout=10) as ws:
            while time.time() - started < seconds:
                try:
                    raw = await asyncio.wait_for(ws.recv(), timeout=seconds + 1)
                except asyncio.TimeoutError:
                    break
                msg = json.loads(raw)
                event = msg.get("event", "?")
                counts[event] = counts.get(event, 0) + 1
    except Exception as exc:
        errors.append(f"{type(exc).__name__}: {exc}")
    print("WS events:", counts)
    print("WS errors:", errors)


def main() -> None:
    time.sleep(6)
    with httpx.Client(timeout=30) as client:
        print("health /api:", client.get(BASE + "/api/health").json())
        print("health alias:", client.get(BASE + "/health").json())
        status = client.get(BASE + "/api/detector/status").json()
        print("calibrated:", status.get("calibrated"))
        for cid, cam in (status.get("cameras") or {}).items():
            print(f"  {cid}: opened={cam.get('opened')} "
                  f"luma={cam.get('auto_level', {}).get('luma')}")
        print("frame bytes:", len(client.get(BASE + "/api/frame/cam_top.jpg").content))
        quick = client.post(BASE + "/api/calibration/cam_top/quick",
                            json={"center": [640, 360], "outer": [640, 260]})
        print("quick status:", quick.status_code)
        print("quick radius/angle:", quick.json().get("radius"), quick.json().get("angle_deg"))
        print("calibrated after quick:",
              client.get(BASE + "/api/detector/status").json().get("calibrated"))
    asyncio.run(check_ws())


if __name__ == "__main__":
    main()
