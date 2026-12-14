"""
game/bot.py
===========

Lokaler Dart-Bot mit wählbarem Ziel-Average (z. B. 20 bis 100+).
Erzeugt plausible Würfe, ohne externe Daten oder Zufallsdienste.
"""

from __future__ import annotations

import math
import random
from typing import Any, Dict, List, Tuple

from .base import ThrowData

# Häufige Ausgänge und ihre Board-Repräsentation.
_POOL: List[Tuple[int, int, int]] = [
    (20, 3, 60), (20, 2, 40), (20, 1, 20),
    (19, 3, 57), (19, 2, 38), (19, 1, 19),
    (18, 3, 54), (18, 1, 18),
    (17, 3, 51), (17, 1, 17),
    (16, 3, 48), (15, 3, 45),
    (25, 2, 50), (25, 1, 25),
    (14, 3, 42), (13, 3, 39), (12, 3, 36),
    (11, 3, 33), (10, 3, 30),
    (5, 3, 15), (1, 3, 3),
    (0, 0, 0),
]


class DartBot:
    """
    Der Bot mischt Treffer (T20 etc.) mit Fehlwürfen. Die Trefferwahrscheinlichkeit
    wird aus dem Ziel-Average berechnet: p = (target - noise) / (60 - noise).
    """

    def __init__(self, target_average: float = 60.0, noise_average: float = 14.0) -> None:
        self.target_average = float(target_average)
        self.noise_average = float(noise_average)
        self.rng = random.Random()
        self.history: List[int] = []

    @property
    def hit_probability(self) -> float:
        p = (self.target_average - self.noise_average) / max(1.0, 60.0 - self.noise_average)
        return min(1.0, max(0.0, p))

    def set_target(self, target_average: float) -> None:
        self.target_average = float(target_average)

    def _noise_outcome(self) -> Tuple[int, int, int]:
        pool = [item for item in _POOL if item[2] != 60]
        return self.rng.choice(pool)

    def next_throw(self) -> ThrowData:
        if self.rng.random() < self.hit_probability:
            segment, multiplier, _ = (20, 3, 60)
        else:
            segment, multiplier, _ = self._noise_outcome()
        # Koordinaten in der Nähe des Zielsegments (für Heatmap/Anzeige).
        angle = math.radians(9.0 if segment == 20 else self.rng.uniform(0, 360))
        radius = 103.0 if multiplier == 3 else (166.0 if multiplier == 2 else 60.0)
        x = radius * math.sin(angle) + self.rng.gauss(0, 3.0)
        y = radius * math.cos(angle) + self.rng.gauss(0, 3.0)
        return ThrowData(
            segment=segment,
            multiplier=multiplier,
            x=x,
            y=y,
            confidence=1.0,
            source="bot",
        )

    def next_turn(self) -> List[ThrowData]:
        throws = [self.next_throw() for _ in range(3)]
        self.history.extend(t.score for t in throws)
        return throws

    def stats(self) -> Dict[str, Any]:
        if not self.history:
            return {"darts": 0, "average": 0.0}
        return {
            "darts": len(self.history),
            "average": round(sum(self.history) / len(self.history), 2),
            "target": self.target_average,
        }


__all__ = ["DartBot"]
