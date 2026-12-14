"""
game/x01.py
===========

X01: 121/170/301/501/701/901, Straight/Double/Master In,
Straight/Double/Master Out, Bust-Logik und Checkout-Vorschläge.
"""

from __future__ import annotations

from functools import lru_cache
from typing import Any, Dict, List, Optional, Tuple

from .base import GameMode, ThrowData, TurnContext

VALID_STARTS = (121, 170, 301, 501, 701, 901)

#: Alle möglichen Ausgänge für die Checkout-Suche.
_OUTCOMES: Tuple[Tuple[int, int], ...] = tuple(
    (segment, multiplier)
    for segment in range(1, 21)
    for multiplier in (1, 2, 3)
) + ((25, 1), (25, 2))

_FINALS: Tuple[Tuple[int, int], ...] = tuple(
    (segment, 2) for segment in range(1, 21)
) + ((25, 2),)


def _label(segment: int, multiplier: int) -> str:
    if segment == 25:
        return "BULL" if multiplier == 2 else "25"
    return f"{ {1: 'S', 2: 'D', 3: 'T'}[multiplier] }{segment}"


def _value(segment: int, multiplier: int) -> int:
    if segment == 25:
        return 50 if multiplier == 2 else 25
    return segment * multiplier


# Winmau-Checkout-Tabelle ("Little" Richard Ashdown): bevorzugte Routen.
# "Bull" = inneres Bull (50), "25" = aeusseres Bull (25), nackte Zahlen = Single.
_TABLE_ROUTES: Dict[int, str] = {
    # 2-Dart-Finishes
    41: "S9 D16", 42: "S10 D16", 43: "S3 D20", 44: "S4 D20", 45: "S13 D16",
    46: "S6 D20", 47: "S7 D20", 48: "S16 D16", 49: "S17 D16", 50: "S18 D16",
    51: "S19 D16", 52: "S20 D16", 53: "S13 D20", 54: "S14 D20", 55: "S15 D20",
    56: "S16 D20", 57: "S17 D20", 58: "S18 D20", 59: "S19 D20", 60: "S20 D20",
    61: "T15 D8", 62: "T10 D16", 63: "T13 D12", 64: "T16 D8", 65: "T19 D4",
    66: "T14 D12", 67: "T17 D8", 68: "T20 D4", 69: "T19 D6", 70: "T18 D8",
    71: "T13 D16", 72: "T16 D12", 73: "T19 D8", 74: "T14 D16", 75: "T17 D12",
    76: "T20 D8", 77: "T19 D10", 78: "T18 D12", 79: "T19 D11", 80: "T20 D10",
    81: "T19 D12", 82: "BULL D16", 83: "T17 D16", 84: "T20 D12", 85: "T15 D20",
    86: "T18 D16", 87: "T17 D18", 88: "T20 D14", 89: "T19 D16", 90: "T20 D15",
    91: "T17 D20", 92: "T20 D16", 93: "T19 D18", 94: "T18 D20", 95: "T19 D19",
    96: "T20 D18", 97: "T19 D20", 98: "T20 D19", 100: "T20 D20",
    # 3-Dart-Finishes
    99: "T19 S10 D16", 101: "T20 S9 D16", 102: "T16 S14 D20",
    103: "T19 S6 D20", 104: "T16 S16 D20", 105: "T20 S13 D16",
    106: "T20 S6 D20", 107: "T19 S10 D20", 108: "T20 S16 D16",
    109: "T20 S17 D16", 110: "T20 S10 D20", 111: "T19 S14 D20",
    112: "T20 S20 D16", 113: "T19 S16 D20", 114: "T20 S14 D20",
    115: "T20 S15 D20", 116: "T20 S16 D20", 117: "T20 S17 D20",
    118: "T20 S18 D20", 119: "T19 S12 BULL", 120: "T20 S20 D20",
    121: "T20 S11 BULL", 122: "T18 S18 BULL", 123: "T19 S16 BULL",
    124: "T20 S14 BULL", 125: "25 T20 D20", 126: "T19 S19 BULL",
    127: "T20 S17 BULL", 128: "S18 T20 BULL", 129: "S19 T20 BULL",
    130: "T20 S20 BULL", 131: "T20 T13 D16", 132: "25 T19 BULL",
    133: "T20 T19 D8", 134: "T20 T14 D16", 135: "25 T20 BULL",
    136: "T20 T20 D8", 137: "T20 T19 D10", 138: "T20 T18 D12",
    139: "T19 T14 D20", 140: "T20 T20 D10", 141: "T20 T19 D12",
    142: "T20 T14 D20", 143: "T20 T17 D16", 144: "T20 T20 D12",
    145: "T20 T15 D20", 146: "T20 T18 D16", 147: "T20 T17 D18",
    148: "T20 T20 D14", 149: "T20 T19 D16", 150: "T20 T18 D18",
    151: "T20 T17 D20", 152: "T20 T20 D16", 153: "T20 T19 D18",
    154: "T20 T18 D20", 155: "T20 T19 D19", 156: "T20 T20 D18",
    157: "T20 T19 D20", 158: "T20 T20 D19", 160: "T20 T20 D20",
    161: "T20 T17 BULL", 164: "T20 T18 BULL", 167: "T20 T19 BULL",
    170: "T20 T20 BULL",
}


@lru_cache(maxsize=256)
def checkout_suggestions(remaining: int, limit: int = 6) -> List[str]:
    """
    Findet kurze Checkout-Wege (1–3 Darts), bevorzugt mit wenigen Darts und
    hohen Einzelsegmenten. Reine Python-DP, kein Nachschlagen externer Tabellen.
    """
    routes: List[Tuple[int, Tuple[Tuple[int, int], ...]]] = []
    if remaining <= 0 or remaining > 170:
        return []

    for final in _FINALS:
        if _value(*final) == remaining:
            routes.append((1, (final,)))
    for first in _OUTCOMES:
        rest = remaining - _value(*first)
        for final in _FINALS:
            if _value(*final) == rest:
                routes.append((2, (first, final)))
    for first in _OUTCOMES:
        rest1 = remaining - _value(*first)
        if rest1 <= 1:
            continue
        for second in _OUTCOMES:
            rest2 = rest1 - _value(*second)
            for final in _FINALS:
                if _value(*final) == rest2:
                    routes.append((3, (first, second, final)))

    # Sortierung: wenige Darts zuerst, dann möglichst hohe Zwischenwerte.
    routes.sort(key=lambda r: (r[0], -sum(_value(*o) for o in r[1][:-1])))
    seen: set[str] = set()
    result: List[str] = []
    preferred = _TABLE_ROUTES.get(remaining)
    if preferred is not None and limit > 0:
        # Winmau-Tabelle (Ashdown) als erste Empfehlung, DP-Routen dahinter.
        result.append(preferred)
        seen.add(preferred)
    for _, route in routes:
        if len(result) >= limit:
            break
        text = " ".join(_label(*o) for o in route)
        if text in seen:
            continue
        seen.add(text)
        result.append(text)
    return result


class X01Mode(GameMode):
    mode_id = "x01"

    def __init__(
        self, players: List[int], settings: Optional[Dict[str, Any]] = None
    ) -> None:
        settings = dict(settings or {})
        try:
            start = int(settings.get("start_score", 501))
        except (TypeError, ValueError):
            start = 501
        if start not in VALID_STARTS and start < 2:
            start = 501  # ungültige/negative Startwerte abfangen, else frei erlaubt
        settings["start_score"] = start
        self.start_score = start  # vor super().__init__, da reset() es braucht
        super().__init__(players, settings)
        self.in_mode = str(settings.get("in_mode", "straight")).lower()
        self.out_mode = str(settings.get("out_mode", "double")).lower()
        self.legs = max(1, int(settings.get("legs", 1) or 1))
        self.sets = max(1, int(settings.get("sets", 1) or 1))

    def reset(self) -> None:
        super().reset()
        self.remaining: Dict[int, int] = {pid: self.start_score for pid in self.players}
        self.started: Dict[int, bool] = {pid: False for pid in self.players}
        self.turn_start_remaining: Dict[int, int] = {
            pid: self.start_score for pid in self.players
        }
        self.leg_wins: Dict[int, int] = {pid: 0 for pid in self.players}

    def begin_turn(self, player_id: int, round_no: int) -> None:
        super().begin_turn(player_id, round_no)
        self.turn_start_remaining[player_id] = self.remaining[player_id]

    def apply(self, throw: ThrowData, ctx: TurnContext) -> None:
        pid = ctx.player_id
        if self.finished:
            return

        # --- IN-Bedingung -------------------------------------------------
        if not self.started[pid]:
            ok = False
            if self.in_mode == "straight":
                ok = throw.segment != 0
            elif self.in_mode == "double":
                ok = throw.multiplier == 2 and throw.segment != 0
            elif self.in_mode == "master":
                ok = throw.segment == 25 and throw.multiplier == 2
            if not ok:
                self.messages.append(f"{throw.label} zählt nicht ({self.in_mode} in)")
                return
            self.started[pid] = True
            self.messages.append("in")

        points = throw.score
        new_value = self.remaining[pid] - points
        bust = False

        if new_value < 0:
            bust = True
        elif new_value == 0:
            if self.out_mode != "straight" and throw.multiplier != 2:
                bust = True  # Double/Master Out erfordert einen Double
        elif new_value == 1 and self.out_mode != "straight":
            bust = True  # 1 kann auf Double nicht beendet werden
        if self.out_mode == "master" and new_value == 0:
            # Master Out: Bullseye (50) zählt als Double, Single-Bull nicht.
            if throw.segment == 25 and throw.multiplier != 2:
                bust = True

        if bust:
            self.remaining[pid] = self.turn_start_remaining[pid]
            self.turn_over = True
            self.messages.append("bust")
            return

        self.remaining[pid] = new_value
        if points >= 60:
            self.messages.append(str(points))
        if points == 180:
            self.messages.append("180")
        if new_value == 0:
            self.turn_over = True
            self.finished = True
            self.winner_id = pid
            self.leg_wins[pid] += 1
            self.messages.append("game_shot")

    def checkout(self, player_id: Optional[int] = None) -> List[str]:
        pid = player_id if player_id in self.remaining else next(iter(self.remaining), None)
        if pid is None:
            return []
        return checkout_suggestions(self.remaining[pid])

    def snapshot(self) -> Dict[str, Any]:
        active = self.players[0] if self.players else None
        return {
            **super().snapshot(),
            "start_score": self.start_score,
            "in_mode": self.in_mode,
            "out_mode": self.out_mode,
            "legs": self.legs,
            "sets": self.sets,
            "remaining": self.remaining,
            "started": self.started,
            "checkout": self.checkout(active),
            "leg_wins": self.leg_wins,
        }


__all__ = ["X01Mode", "checkout_suggestions", "VALID_STARTS"]
