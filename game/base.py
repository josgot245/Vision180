"""
game/base.py
============

Gemeinsame Datentypen und abstrakte Basisklasse aller Spielmodi.

Ein Modus bekommt pro Dart ein ``ThrowData`` und einen ``TurnContext``.
Er ändert ausschließlich seinen eigenen Zustand und meldet über
``messages``/``turn_over``/``finished``/``winner_id`` zurück, was passiert ist.
Die Turn-/Leg-/Set-Logik liegt zentral in ``GameEngine``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


def _as_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _as_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


@dataclass
class ThrowData:
    """Normalisierter Dart (unabhängig davon, ob er von Kamera/Bot/UI kommt)."""

    segment: int = 0
    multiplier: int = 0
    x: float = 0.0
    y: float = 0.0
    confidence: float = 1.0
    source: str = "auto"
    raw: Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.segment = _as_int(self.segment)
        self.multiplier = _as_int(self.multiplier)
        self.x = _as_float(self.x)
        self.y = _as_float(self.y)
        self.confidence = _as_float(self.confidence, 1.0)
        if self.segment == 0:
            self.multiplier = 0
        elif self.segment == 25:
            self.multiplier = 2 if self.multiplier == 2 else 1
        elif self.multiplier not in (1, 2, 3):
            self.multiplier = 1
        if self.segment not in range(0, 26):
            self.segment = 0
            self.multiplier = 0

    @property
    def score(self) -> int:
        if self.segment == 0:
            return 0
        if self.segment == 25:
            return 50 if self.multiplier == 2 else 25
        return self.segment * self.multiplier

    @property
    def label(self) -> str:
        if self.segment == 0:
            return "MISS"
        if self.segment == 25:
            return "BULL" if self.multiplier == 2 else "25"
        return f"{ {1: 'S', 2: 'D', 3: 'T'}[self.multiplier] }{self.segment}"

    @classmethod
    def from_any(cls, value: Any) -> "ThrowData":
        if isinstance(value, cls):
            return value
        if isinstance(value, dict):
            return cls(
                segment=value.get("segment", 0),
                multiplier=value.get("multiplier", 0),
                x=value.get("x", 0.0),
                y=value.get("y", 0.0),
                confidence=value.get("confidence", 1.0),
                source=value.get("source", "auto"),
                raw=dict(value.get("raw") or {}),
            )
        return cls(
            segment=getattr(value, "segment", 0),
            multiplier=getattr(value, "multiplier", 0),
            x=getattr(value, "x", 0.0),
            y=getattr(value, "y", 0.0),
            confidence=getattr(value, "confidence", 1.0),
            source=getattr(value, "source", "auto"),
        )

    def as_dict(self) -> Dict[str, Any]:
        return {
            "segment": self.segment,
            "multiplier": self.multiplier,
            "score": self.score,
            "label": self.label,
            "x": round(self.x, 3),
            "y": round(self.y, 3),
            "confidence": round(self.confidence, 3),
            "source": self.source,
        }


@dataclass
class TurnContext:
    """Kontext des gerade zu verarbeitenden Darts."""

    player_id: int
    round_no: int
    dart_no: int          # 1..3
    throw_index: int = 0  # 0..2 innerhalb der Aufnahme
    is_last_dart: bool = False


class GameMode:
    """Basisklasse. Jeder Modus implementiert ``apply`` und ``snapshot``."""

    mode_id = "base"

    def __init__(
        self, players: List[int], settings: Optional[Dict[str, Any]] = None
    ) -> None:
        self.players: List[int] = list(players)
        self.settings: Dict[str, Any] = dict(settings or {})
        self.messages: List[str] = []
        self.turn_over: bool = False
        self.finished: bool = False
        self.winner_id: Optional[int] = None
        self.reset()

    def reset(self) -> None:
        self.messages = []
        self.turn_over = False
        self.finished = False
        self.winner_id = None

    def begin_turn(self, player_id: int, round_no: int) -> None:
        """Wird von der Engine vor jeder Aufnahme aufgerufen (optional)."""
        self.turn_over = False
        self.messages = []

    def apply(self, throw: ThrowData, ctx: TurnContext) -> None:
        raise NotImplementedError

    def snapshot(self) -> Dict[str, Any]:
        return {
            "mode": self.mode_id,
            "finished": self.finished,
            "winner_id": self.winner_id,
        }

    def checkout(self) -> List[str]:
        """Optional: Checkout-Vorschläge (nur X01)."""
        return []

    def pop_messages(self) -> List[str]:
        messages = list(self.messages)
        self.messages.clear()
        return messages


__all__ = ["GameMode", "ThrowData", "TurnContext"]
