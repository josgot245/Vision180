"""End-to-End-Test gegen den laufenden Server: Wurf -> Engine -> DB -> UI-State."""
from __future__ import annotations

import httpx

BASE = "http://127.0.0.1:8000"

with httpx.Client(timeout=20) as c:
    before = c.get(f"{BASE}/api/match/state").json()
    print("vorher:", {
        "match_id": before["match_id"],
        "active": before["active_player_id"],
        "remaining": before.get("scores", before.get("remaining")),
        "turn_total": before["turn_total"],
        "dart_no": before["dart_no"],
    })

    r = c.post(f"{BASE}/api/throw/manual", json={"segment": 20, "multiplier": 3, "x": 0, "y": 103})
    print("Wurf HTTP", r.status_code, r.json().get("label"), r.json().get("score"))
    assert r.status_code == 200, r.text

    after = c.get(f"{BASE}/api/match/state").json()
    print("nachher:", {
        "remaining": after.get("scores", after.get("remaining")),
        "turn_total": after["turn_total"],
        "dart_no": after["dart_no"],
        "throws": len(after["throws"]),
    })

    throws = c.get(f"{BASE}/api/throws").json()
    print("DB-Würfe:", len(throws), [t.get("label") for t in throws[-3:]])
    assert len(throws) >= 1

    # Aufräumen: nur für den Testzweck den Wurf entfernen.
    r = c.post(f"{BASE}/api/throw/undo")
    print("Undo HTTP", r.status_code)
    throws = c.get(f"{BASE}/api/throws").json()
    print("DB-Würfe nach Undo:", len(throws))
