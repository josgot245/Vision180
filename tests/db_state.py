"""Zeigt den aktuellen Datenbankzustand ( Matches / Würfe )."""
from __future__ import annotations

import sqlite3

c = sqlite3.connect("darts_local.db")
c.row_factory = sqlite3.Row
print("Tabellen:", [r[0] for r in c.execute(
    "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")])
for t in ("players", "matches", "match_players", "legs", "throws", "calibration_profiles"):
    print(f"  {t}: {c.execute(f'SELECT COUNT(*) FROM {t}').fetchone()[0]} Zeilen")
print("\nSpieler:")
for r in c.execute("SELECT id, name FROM players"):
    print(dict(r))
print("\nMatches:")
for r in c.execute("SELECT * FROM matches ORDER BY id DESC LIMIT 10"):
    print(dict(r))
print("\nLegs:")
for r in c.execute("SELECT * FROM legs ORDER BY id DESC LIMIT 10"):
    print(dict(r))
print("\nWürfe:")
for r in c.execute("SELECT id, match_id, leg_id, segment, multiplier, source FROM throws ORDER BY id DESC LIMIT 10"):
    print(dict(r))
c.close()
