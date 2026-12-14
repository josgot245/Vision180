"""
game/training.py
================

Trainingsmodi: Around the Clock / Round the World, Shanghai, Count-Up.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from .base import GameMode, ThrowData, TurnContext

CLOCK_TARGETS = list(range(1, 21)) + [25]


class AroundTheClockMode(GameMode):
    mode_id = "around_the_clock"

    def reset(self) -> None:
        super().reset()
        self.required_multiplier = int(self.settings.get("multiplier", 1))
        self.targets = list(CLOCK_TARGETS)
        self.progress: Dict[int, int] = {pid: 0 for pid in self.players}
        self.hits: Dict[int, int] = {pid: 0 for pid in self.players}

    def apply(self, throw: ThrowData, ctx: TurnContext) -> None:
        pid = ctx.player_id
        index = self.progress[pid]
        if index >= len(self.targets):
            return
        target = self.targets[index]
        if throw.segment == target and throw.multiplier == self.required_multiplier:
            self.progress[pid] += 1
            self.hits[pid] += 1
            self.messages.append(f"clock {target} cleared")
            if self.progress[pid] >= len(self.targets):
                self.finished = True
                self.winner_id = pid
                self.turn_over = True
                self.messages.append("game_shot")

    def snapshot(self) -> Dict[str, Any]:
        return {
            **super().snapshot(),
            "targets": self.targets,
            "multiplier": self.required_multiplier,
            "progress": self.progress,
            "hits": self.hits,
        }


class ShanghaiMode(GameMode):
    mode_id = "shanghai"

    def reset(self) -> None:
        super().reset()
        self.current_round = 1
        self.total: Dict[int, int] = {pid: 0 for pid in self.players}
        self.marks: Dict[int, Dict[str, bool]] = {
            pid: {"single": False, "double": False, "triple": False}
            for pid in self.players
        }
        self.round_hits: Dict[int, Dict[int, int]] = {pid: {} for pid in self.players}

    def begin_turn(self, player_id: int, round_no: int) -> None:
        super().begin_turn(player_id, round_no)
        self.current_round = min(20, max(1, round_no))
        self.marks[player_id] = {"single": False, "double": False, "triple": False}

    def apply(self, throw: ThrowData, ctx: TurnContext) -> None:
        pid = ctx.player_id
        target = self.current_round
        self.total[pid] += throw.score
        if throw.segment == target:
            key = {1: "single", 2: "double", 3: "triple"}.get(throw.multiplier)
            if key:
                self.marks[pid][key] = True
                self.round_hits[pid][target] = self.round_hits[pid].get(target, 0) + 1
        if all(self.marks[pid].values()):
            self.finished = True
            self.winner_id = pid
            self.turn_over = True
            self.messages.append("shanghai")

    def snapshot(self) -> Dict[str, Any]:
        return {
            **super().snapshot(),
            "round": self.current_round,
            "total": self.total,
            "marks": self.marks,
        }


class CountUpMode(GameMode):
    mode_id = "count_up"

    def reset(self) -> None:
        super().reset()
        self.max_rounds = int(self.settings.get("rounds", 8))
        self.total: Dict[int, int] = {pid: 0 for pid in self.players}
        self.turn_scores: Dict[int, List[int]] = {pid: [] for pid in self.players}

    def begin_turn(self, player_id: int, round_no: int) -> None:
        super().begin_turn(player_id, round_no)
        self._turn_sum = 0

    def apply(self, throw: ThrowData, ctx: TurnContext) -> None:
        pid = ctx.player_id
        self.total[pid] += throw.score
        self._turn_sum = getattr(self, "_turn_sum", 0) + throw.score
        if ctx.is_last_dart:
            self.turn_scores[pid].append(self._turn_sum)
            self.messages.append(f"turn {self._turn_sum}")
        if ctx.round_no >= self.max_rounds and ctx.is_last_dart:
            best = max(self.total.values())
            winners = [p for p, value in self.total.items() if value == best]
            if len(winners) == 1:
                self.winner_id = winners[0]
            self.finished = True
            self.turn_over = True
            self.messages.append("game_shot")

    def snapshot(self) -> Dict[str, Any]:
        return {
            **super().snapshot(),
            "rounds": self.max_rounds,
            "total": self.total,
            "turn_scores": self.turn_scores,
        }


__all__ = ["AroundTheClockMode", "ShanghaiMode", "CountUpMode", "CLOCK_TARGETS"]
