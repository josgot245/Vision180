"""
game/cricket.py
===============

Standard Cricket (15–20 + Bull) und Tactics (10–20 + Bull)
mit Standard-Scoring, Cut-Throat und No-Score.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from .base import GameMode, ThrowData, TurnContext

STANDARD_TARGETS = (15, 16, 17, 18, 19, 20, 25)
TACTICS_TARGETS = (10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 25)


class CricketMode(GameMode):
    mode_id = "cricket"

    def __init__(
        self, players: List[int], settings: Optional[Dict[str, Any]] = None
    ) -> None:
        settings = dict(settings or {})
        self.is_tactics = bool(settings.get("tactics", False))
        super().__init__(players, settings)

    def reset(self) -> None:
        super().reset()
        targets = TACTICS_TARGETS if getattr(self, "is_tactics", False) else STANDARD_TARGETS
        self.targets: List[int] = list(targets)
        self.settings.setdefault("targets", self.targets)
        self.marks: Dict[int, Dict[int, int]] = {
            pid: {target: 0 for target in self.targets} for pid in self.players
        }
        self.points: Dict[int, int] = {pid: 0 for pid in self.players}
        self.rounds: Dict[int, int] = {pid: 0 for pid in self.players}

    def begin_turn(self, player_id: int, round_no: int) -> None:
        super().begin_turn(player_id, round_no)
        self.rounds[player_id] += 1

    def _closed_by(self, target: int) -> List[int]:
        return [pid for pid in self.players if self.marks[pid][target] >= 3]

    def apply(self, throw: ThrowData, ctx: TurnContext) -> None:
        pid = ctx.player_id
        target = throw.segment
        if target not in self.targets:
            return

        added = throw.multiplier if target != 25 else throw.multiplier
        before = self.marks[pid][target]
        self.marks[pid][target] = min(3, before + added)
        effective = self.marks[pid][target] - before  # nur bis 3 zählen als Marks
        if effective:
            self.messages.append(f"+{effective} mark")
        if self.marks[pid][target] == 3 and before < 3:
            self.messages.append(f"closed {target}")

        extra = added - effective  # Marks jenseits der 3 -> Punkte
        if extra > 0:
            opponents_closed = [
                other for other in self.players if other != pid and self.marks[other][target] >= 3
            ]
            if not opponents_closed:
                value = extra * target
                style = str(self.settings.get("style", "standard")).lower()
                if style == "cut_throat":
                    self.points[pid] -= value
                    self.messages.append(f"-{value} cut-throat")
                elif style == "no_score":
                    pass
                else:
                    self.points[pid] += value
                    self.messages.append(f"+{value}")

        # Siegbedingungen
        if all(self.marks[pid][t] >= 3 for t in self.targets):
            style = str(self.settings.get("style", "standard")).lower()
            others = [other for other in self.players if other != pid]
            win = False
            if style == "no_score":
                win = True
            elif style == "cut_throat":
                win = all(self.points[pid] <= self.points[o] for o in others)
            else:
                win = all(self.points[pid] >= self.points[o] for o in others)
            if win:
                self.finished = True
                self.winner_id = pid
                self.turn_over = True
                self.messages.append("game_shot")

    def snapshot(self) -> Dict[str, Any]:
        return {
            **super().snapshot(),
            "targets": self.targets,
            "style": str(self.settings.get("style", "standard")).lower(),
            "tactics": self.is_tactics,
            "marks": self.marks,
            "points": self.points,
            "rounds": self.rounds,
            "closed": {
                pid: [t for t in self.targets if self.marks[pid][t] >= 3]
                for pid in self.players
            },
        }


class TacticsMode(CricketMode):
    mode_id = "tactics"

    def __init__(
        self, players: List[int], settings: Optional[Dict[str, Any]] = None
    ) -> None:
        settings = dict(settings or {})
        settings["tactics"] = True
        super().__init__(players, settings)


__all__ = ["CricketMode", "TacticsMode", "STANDARD_TARGETS", "TACTICS_TARGETS"]
