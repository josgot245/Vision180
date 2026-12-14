"""
game/party.py
=============

Partyspiele: Bob's 27 und Killer.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from .base import GameMode, ThrowData, TurnContext


class Bobs27Mode(GameMode):
    mode_id = "bobs_27"

    def reset(self) -> None:
        super().reset()
        self.start_value = 27
        self.value: Dict[int, int] = {pid: self.start_value for pid in self.players}
        self.turn_start_value: Dict[int, int] = {
            pid: self.start_value for pid in self.players
        }
        self.best: Dict[int, int] = {pid: 0 for pid in self.players}

    def begin_turn(self, player_id: int, round_no: int) -> None:
        super().begin_turn(player_id, round_no)
        self.turn_start_value[player_id] = self.value[player_id]

    def apply(self, throw: ThrowData, ctx: TurnContext) -> None:
        pid = ctx.player_id
        if self.finished:
            return
        if throw.multiplier != 2 or throw.segment == 0:
            self.value[pid] = self.start_value
            self.turn_over = True
            self.messages.append("bust")
            return
        new_value = self.value[pid] - throw.score
        if new_value < 0 or new_value == 1:
            self.value[pid] = self.start_value
            self.turn_over = True
            self.messages.append("bust")
            return
        self.value[pid] = new_value
        self.best[pid] = max(self.best[pid], throw.score)
        if new_value == 0:
            self.finished = True
            self.winner_id = pid
            self.turn_over = True
            self.messages.append("game_shot")

    def snapshot(self) -> Dict[str, Any]:
        return {
            **super().snapshot(),
            "start_value": self.start_value,
            "value": self.value,
            "best": self.best,
        }


class KillerMode(GameMode):
    mode_id = "killer"

    def reset(self) -> None:
        super().reset()
        self.lives = int(self.settings.get("lives", 3))
        self.life: Dict[int, int] = {pid: self.lives for pid in self.players}
        # Jeder Spieler bekommt ein Double-Ziel (20, 19, 18, ...).
        defaults = [20, 19, 18, 16, 15, 14, 13, 12, 11, 10]
        self.target: Dict[int, int] = {
            pid: defaults[i % len(defaults)] for i, pid in enumerate(self.players)
        }
        self.hits: Dict[int, int] = {pid: 0 for pid in self.players}

    def apply(self, throw: ThrowData, ctx: TurnContext) -> None:
        pid = ctx.player_id
        if throw.multiplier != 2 or throw.segment == 0:
            return
        target_hit = throw.segment
        victims = [
            other
            for other in self.players
            if other != pid and self.life[other] > 0 and self.target[other] == target_hit
        ]
        for victim in victims:
            self.life[victim] -= 1
            self.hits[pid] += 1
            self.messages.append(f"hit {target_hit} -> {victim}")
        alive = [p for p in self.players if self.life[p] > 0]
        if len(alive) <= 1:
            self.finished = True
            self.winner_id = alive[0] if alive else None
            self.turn_over = True
            self.messages.append("game_shot")

    def snapshot(self) -> Dict[str, Any]:
        return {
            **super().snapshot(),
            "lives": self.lives,
            "life": self.life,
            "target": self.target,
            "hits": self.hits,
            "alive": [p for p in self.players if self.life[p] > 0],
        }


__all__ = ["Bobs27Mode", "KillerMode"]
