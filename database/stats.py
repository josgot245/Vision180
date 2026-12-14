"""
database/stats.py
=================

Umfangreiche, lokal berechnete Spielerstatistiken.
Alle Abfragen laufen gegen dieselbe SQLite-Datei; es gibt keine externen
Dienste. Filter: Zeitraum (date_from/date_to, ISO 'YYYY-MM-DD') und Spielmodus.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime
from typing import Any, Dict, Iterable, List, Optional, Tuple

from sqlalchemy import func, select

from .models import DartThrow, Leg, Match, MatchPlayer, Player, ThrowSource


def _parse_date(value: Optional[str], end: bool = False) -> Optional[datetime]:
    if not value:
        return None
    try:
        parsed = date.fromisoformat(str(value)[:10])
    except ValueError:
        return None
    return datetime.combine(parsed, datetime.max.time() if end else datetime.min.time())


def _mode_filter(stmt: Any, mode: Optional[str]) -> Any:
    if mode:
        stmt = stmt.where(Match.mode == mode)
    return stmt


def _date_filter(stmt: Any, date_from: Optional[str], date_to: Optional[str]) -> Any:
    start = _parse_date(date_from)
    end = _parse_date(date_to, end=True)
    if start is not None:
        stmt = stmt.where(Match.created_at >= start)
    if end is not None:
        stmt = stmt.where(Match.created_at <= end)
    return stmt


def _turns(rows: Iterable[Any]) -> Dict[Tuple[int, int], List[Any]]:
    grouped: Dict[Tuple[int, int], List[Any]] = defaultdict(list)
    for row in rows:
        grouped[(row.leg_id, row.round_no)].append(row)
    for key in grouped:
        grouped[key].sort(key=lambda r: r.dart_no)
    return grouped


def player_stats(
    repo: Any,
    player_id: int,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    mode: Optional[str] = None,
) -> Dict[str, Any]:
    """Berechnet alle Statistiken für einen Spieler im gewählten Filter."""
    with repo.Session() as session:
        matches_stmt = (
            select(Match)
            .join(MatchPlayer, MatchPlayer.match_id == Match.id)
            .where(MatchPlayer.player_id == player_id)
        )
        matches_stmt = _date_filter(_mode_filter(matches_stmt, mode), date_from, date_to)
        matches = list(session.scalars(matches_stmt))
        match_ids = [m.id for m in matches]
        modes = {m.id: m.mode for m in matches}
        starts = {m.id: int((m.settings or {}).get("start_score", 501)) for m in matches}

        throws_stmt = (
            select(DartThrow)
            .where(DartThrow.player_id == player_id)
            .order_by(DartThrow.leg_id, DartThrow.round_no, DartThrow.dart_no)
        )
        throws_stmt = _date_filter(_mode_filter(throws_stmt, mode), date_from, date_to)
        if match_ids:
            throws_stmt = throws_stmt.where(DartThrow.match_id.in_(match_ids))
        else:
            throws_stmt = throws_stmt.where(False)
        rows = list(session.scalars(throws_stmt))

        leg_wins = 0
        if match_ids:
            leg_wins = session.scalar(
                select(func.count(Leg.id)).where(
                    Leg.winner_id == player_id, Leg.match_id.in_(match_ids)
                )
            ) or 0
        match_wins = sum(1 for m in matches if m.winner_id == player_id)

    darts = len(rows)
    points = sum(r.score for r in rows)
    turns = _turns(rows)
    turn_scores = [sum(r.score for r in group) for group in turns.values()]
    complete_turns = [sum(r.score for r in group) for group in turns.values() if len(group) == 3]

    result: Dict[str, Any] = {
        "player_id": player_id,
        "filter": {"date_from": date_from, "date_to": date_to, "mode": mode},
        "general": {
            "matches": len(matches),
            "wins": match_wins,
            "win_rate": round(100.0 * match_wins / len(matches), 2) if matches else 0.0,
            "leg_wins": int(leg_wins),
            "darts": darts,
            "total_points": points,
            "three_dart_average": round(3.0 * points / darts, 2) if darts else 0.0,
        },
    }

    # ---- X01 ------------------------------------------------------------ #
    x01_rows = [r for r in rows if modes.get(r.match_id) == "x01"]
    x01_turns = _turns(x01_rows)
    if x01_rows or (mode is None or mode == "x01"):
        averages: List[float] = []
        first9: List[float] = []
        attempts = 0
        checkouts = 0
        highest_finish = 0
        leg_chunks: Dict[int, List[int]] = defaultdict(list)
        by_leg: Dict[int, List[Any]] = defaultdict(list)
        for row in x01_rows:
            by_leg[row.leg_id].append(row)
        for leg_id, leg_rows in sorted(by_leg.items()):
            leg_rows.sort(key=lambda r: (r.round_no, r.dart_no))
            start = starts.get(leg_rows[0].match_id, 501)
            # 3-Dart-Average und First-9 über die ersten neun Darts des Legs
            for i in range(0, len(leg_rows), 3):
                chunk = leg_rows[i : i + 3]
                if len(chunk) == 3:
                    leg_chunks[leg_id].append(sum(r.score for r in chunk))
            # Checkout-Versuche anhand der verbleibenden Punkte pro Aufnahme
            remaining = start
            for (l_id, _), turn_group in sorted(x01_turns.items()):
                if l_id != leg_id:
                    continue
                before = remaining
                total = sum(r.score for r in turn_group)
                if 2 <= before <= 170:
                    attempts += 1
                remaining -= total
                if remaining == 0:
                    checkouts += 1
                    highest_finish = max(highest_finish, total)
                elif remaining < 0:
                    remaining = before  # Bust: Stand vor der Aufnahme
        for chunk_list in leg_chunks.values():
            for chunk in chunk_list:
                averages.append(chunk / 3.0)
        first9 = [
            sum(chunk_list[:3]) / 3.0
            for chunk_list in leg_chunks.values()
            if chunk_list
        ]
        x01_scores = [sum(r.score for r in g) for g in x01_turns.values()]
        result["x01"] = {
            "three_dart_average": round(sum(averages) / len(averages), 2) if averages else 0.0,
            "first_9_average": round(sum(first9) / len(first9), 2) if first9 else 0.0,
            "checkout_attempts": attempts,
            "checkouts": checkouts,
            "checkout_rate": round(100.0 * checkouts / attempts, 2) if attempts else 0.0,
            "highest_finish": highest_finish,
            "highest_turn": max(x01_scores) if x01_scores else 0,
            "60_plus": sum(1 for s in x01_scores if s >= 60),
            "100_plus": sum(1 for s in x01_scores if s >= 100),
            "140_plus": sum(1 for s in x01_scores if s >= 140),
            "170_plus": sum(1 for s in x01_scores if s >= 170),
            "180s": sum(1 for s in x01_scores if s == 180),
        }

    # ---- Cricket / Tactics ---------------------------------------------- #
    cricket_rows = [r for r in rows if modes.get(r.match_id) in ("cricket", "tactics")]
    if cricket_rows or (mode is None or mode in ("cricket", "tactics")):
        marks_by_round: Dict[Tuple[int, int], int] = defaultdict(int)
        first9_marks: Dict[int, List[int]] = defaultdict(list)
        for (leg_id, rnd), group in sorted(_turns(cricket_rows).items()):
            marks = sum(1 for r in group if r.segment != 0) * 0 + sum(
                r.multiplier for r in group if r.segment != 0
            )
            marks_by_round[(leg_id, rnd)] = marks
            first9_marks[leg_id].append(marks)
        total_marks = sum(marks_by_round.values())
        rounds = len(marks_by_round)
        first9_values = [sum(v[:3]) / 3.0 for v in first9_marks.values() if v]
        result["cricket"] = {
            "marks": total_marks,
            "mpr": round(total_marks / rounds, 2) if rounds else 0.0,
            "first_9_mpr": (
                round(sum(first9_values) / len(first9_values), 2) if first9_values else 0.0
            ),
            "rounds_5_9_marks": sum(1 for v in marks_by_round.values() if 5 <= v <= 9),
            "white_horses": sum(1 for v in marks_by_round.values() if v == 0),
        }

    # ---- Weitere Modi ---------------------------------------------------- #
    count_rows = [r for r in rows if modes.get(r.match_id) == "count_up"]
    bobs_rows = [r for r in rows if modes.get(r.match_id) == "bobs_27"]
    result["other"] = {
        "count_up_highscore": max(
            (sum(g) for g in _turns(count_rows).values() if len(g) == 3), default=0
        ),
        "bobs_27_best_double": max((r.score for r in bobs_rows), default=0),
    }

    # ---- Trefferquoten --------------------------------------------------- #
    segment_hits: Dict[int, int] = defaultdict(int)
    double_hits: Dict[int, int] = defaultdict(int)
    for r in rows:
        if r.segment != 0:
            segment_hits[r.segment] += 1
        if r.multiplier == 2:
            double_hits[r.segment] += 1
    result["accuracy"] = {
        "by_segment": dict(sorted(segment_hits.items())),
        "by_double": dict(sorted(double_hits.items())),
        "double_hit_rate": (
            round(100.0 * sum(double_hits.values()) / darts, 2) if darts else 0.0
        ),
    }

    # ---- Heatmap + Verlauf ---------------------------------------------- #
    result["heatmap"] = [
        {"x": round(r.x, 2), "y": round(r.y, 2), "score": r.score, "label": r.label}
        for r in rows
        if r.source != ThrowSource.BOT.value
    ]
    progression: List[Dict[str, Any]] = []
    for (leg_id, _), group in sorted(_turns(rows).items()):
        if len(group) == 3:
            progression.append(
                {
                    "leg_id": leg_id,
                    "round_no": group[0].round_no,
                    "average": round(sum(r.score for r in group) / 3.0, 2),
                }
            )
    result["progression"] = progression
    return result


def all_players_summary(repo: Any) -> List[Dict[str, Any]]:
    return [repo.basic_player_stats(p.id) for p in repo.list_players()]


__all__ = ["player_stats", "all_players_summary"]
