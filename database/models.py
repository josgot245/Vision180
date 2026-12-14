"""
database/models.py
==================

Vollständige, lokale SQLite-Datenbankmodelle für ein Dart-Scoring-System.

Inhalt
------
* Enums für Spielmodi, In/Out-Modi und Wurfquellen
* SQLAlchemy-2.0-Declarative-Modelle:
      Player, Match, MatchPlayer, Leg, DartThrow,
      CalibrationProfile, DetectionEvent
* init_db() / make_session_factory() inkl. SQLite-PRAGMAs (WAL, Foreign Keys)
* Ein kleiner Repository-Helfer für die wichtigsten Schreib/Lese-Operationen

Alle Daten bleiben ausschließlich lokal in ``darts_local.db``. Es gibt keine
Netzwerkabhängigkeiten und keine Cloud-Komponenten.

Autor: lokales Dart-Scoring-Projekt
"""

from __future__ import annotations

import os
from datetime import date, datetime, timezone
from enum import Enum
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    JSON,
    String,
    Text,
    UniqueConstraint,
    create_engine,
    event,
    func,
    select,
)
from sqlalchemy.engine import Engine
from sqlalchemy.orm import (
    DeclarativeBase,
    Mapped,
    Session,
    mapped_column,
    relationship,
    sessionmaker,
)


# --------------------------------------------------------------------------- #
# Hilfsfunktionen / Enums
# --------------------------------------------------------------------------- #

def utcnow() -> datetime:
    """Zeitstempel in UTC (timezone-aware) für alle Tabellen."""
    return datetime.now(timezone.utc)


class GameMode(str, Enum):
    """Unterstützte Spielmodi (kann später erweitert werden)."""

    X01 = "x01"
    CRICKET = "cricket"
    TACTICS = "tactics"
    AROUND_THE_CLOCK = "around_the_clock"
    SHANGHAI = "shanghai"
    COUNT_UP = "count_up"
    BOBS_27 = "bobs_27"
    KILLER = "killer"


class InMode(str, Enum):
    """X01-Startbedingungen."""

    STRAIGHT = "straight"
    DOUBLE = "double"
    MASTER = "master"


class OutMode(str, Enum):
    """X01-Beendigungsbedingungen."""

    STRAIGHT = "straight"
    DOUBLE = "double"
    MASTER = "master"  # Master Out = Double Out + Bull muss Double-Bull sein


class ScoreStyle(str, Enum):
    """Cricket/Tactics-Varianten."""

    STANDARD = "standard"
    CUT_THROAT = "cut_throat"
    NO_SCORE = "no_score"


class ThrowSource(str, Enum):
    """Woher ein Wurf stammt."""

    AUTO = "auto"        # automatisch erkannt (Kamera-Fusion)
    MANUAL = "manual"    # manuell in der UI korrigiert/eingegeben
    BOT = "bot"          # Dart-Bot
    SIM = "sim"          # Simulationsmodus ohne Hardware


class Base(DeclarativeBase):
    """Gemeinsame Deklarationsbasis für alle Tabellen."""


def json_value(value: Any) -> Any:
    """ORM-Werte in JSON-kompatible Typen umwandeln.

    FastAPI wandelt Datetimes in HTTP-Responses selbst um. Starlettes
    ``WebSocket.send_json`` nutzt aber ``json.dumps`` ohne diese Konvertierung
    - ein rohes ``datetime`` lässt damit die Verbindung beim ``hello``-Event
    sofort abbrechen.
    """
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    return value


class SerializerMixin:
    """Einfaches Serialisieren eines ORM-Objekts in ein Dict (für API/WS)."""

    def as_dict(self, exclude: Iterable[str] = ()) -> Dict[str, Any]:
        skip = set(exclude)
        return {
            column.name: json_value(getattr(self, column.name))
            for column in self.__table__.columns
            if column.name not in skip
        }


# --------------------------------------------------------------------------- #
# Spieler
# --------------------------------------------------------------------------- #

class Player(SerializerMixin, Base):
    """Lokales Spielerprofil."""

    __tablename__ = "players"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(80), nullable=False, unique=True)
    color: Mapped[str] = mapped_column(String(16), nullable=False, default="#4dd2ff")
    avatar: Mapped[Optional[str]] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )

    match_links: Mapped[List["MatchPlayer"]] = relationship(
        back_populates="player", cascade="all, delete-orphan"
    )
    throws: Mapped[List["DartThrow"]] = relationship(back_populates="player")

    def __repr__(self) -> str:  # pragma: no cover - nur Debug
        return f"<Player {self.id}: {self.name!r}>"


# --------------------------------------------------------------------------- #
# Match / Leg / Zuordnung
# --------------------------------------------------------------------------- #

class Match(SerializerMixin, Base):
    """Ein Spiel (Match) mit konfigurierbaren Regeln und mehreren Legs/Sets."""

    __tablename__ = "matches"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    mode: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    variant: Mapped[str] = mapped_column(String(80), nullable=False, default="")
    settings: Mapped[Dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="running")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, index=True
    )
    finished_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    winner_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("players.id", ondelete="SET NULL"), nullable=True
    )

    player_links: Mapped[List["MatchPlayer"]] = relationship(
        back_populates="match", cascade="all, delete-orphan"
    )
    legs: Mapped[List["Leg"]] = relationship(back_populates="match", cascade="all, delete-orphan")
    throws: Mapped[List["DartThrow"]] = relationship(back_populates="match", cascade="all, delete-orphan")

    @property
    def player_ids(self) -> List[int]:
        return [link.player_id for link in sorted(self.player_links, key=lambda l: l.seat)]

    def __repr__(self) -> str:  # pragma: no cover
        return f"<Match {self.id}: {self.mode}/{self.variant}>"


class MatchPlayer(SerializerMixin, Base):
    """N:M-Zuordnung Spieler <-> Match inkl. Sitzreihenfolge."""

    __tablename__ = "match_players"
    __table_args__ = (UniqueConstraint("match_id", "player_id", name="uq_match_player"),)

    match_id: Mapped[int] = mapped_column(
        ForeignKey("matches.id", ondelete="CASCADE"), primary_key=True
    )
    player_id: Mapped[int] = mapped_column(
        ForeignKey("players.id", ondelete="CASCADE"), primary_key=True
    )
    seat: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    match: Mapped[Match] = relationship(back_populates="player_links")
    player: Mapped[Player] = relationship(back_populates="match_links")


class Leg(SerializerMixin, Base):
    """Ein Leg innerhalb eines Sets."""

    __tablename__ = "legs"
    __table_args__ = (
        UniqueConstraint("match_id", "set_index", "leg_index", name="uq_leg_order"),
        Index("ix_legs_match", "match_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    match_id: Mapped[int] = mapped_column(
        ForeignKey("matches.id", ondelete="CASCADE"), nullable=False
    )
    set_index: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    leg_index: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    winner_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("players.id", ondelete="SET NULL"), nullable=True
    )
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    finished_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))

    match: Mapped[Match] = relationship(back_populates="legs")
    throws: Mapped[List["DartThrow"]] = relationship(back_populates="leg")

    def __repr__(self) -> str:  # pragma: no cover
        return f"<Leg {self.id}: set={self.set_index} leg={self.leg_index}>"


# --------------------------------------------------------------------------- #
# Dart-by-Dart Logging
# --------------------------------------------------------------------------- #

class DartThrow(SerializerMixin, Base):
    """
    Exakt ein geworfener Dart.

    Koordinaten sind Board-Millimeter mit Ursprung in der Bullseye-Mitte:
    x = rechts positiv, y = oben positiv. Das permetrische Format erlaubt
    später Heatmaps und eine persistente Korrektur einzelner Würfe.
    """

    __tablename__ = "throws"
    __table_args__ = (
        CheckConstraint("segment BETWEEN 0 AND 25", name="ck_throw_segment"),
        CheckConstraint("multiplier BETWEEN 0 AND 3", name="ck_throw_multiplier"),
        CheckConstraint("dart_no BETWEEN 1 AND 3", name="ck_throw_dart_no"),
        CheckConstraint("round_no >= 1", name="ck_throw_round_no"),
        Index("ix_throws_player_time", "player_id", "created_at"),
        Index("ix_throws_match_leg", "match_id", "leg_id", "round_no", "dart_no"),
        Index("ix_throws_mode_via_match", "match_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    match_id: Mapped[int] = mapped_column(
        ForeignKey("matches.id", ondelete="CASCADE"), nullable=False
    )
    leg_id: Mapped[int] = mapped_column(
        ForeignKey("legs.id", ondelete="CASCADE"), nullable=False
    )
    player_id: Mapped[int] = mapped_column(
        ForeignKey("players.id", ondelete="CASCADE"), nullable=False
    )
    round_no: Mapped[int] = mapped_column(Integer, nullable=False)  # Aufnahme 1..n
    dart_no: Mapped[int] = mapped_column(Integer, nullable=False)   # Dart 1..3

    segment: Mapped[int] = mapped_column(Integer, nullable=False)     # 0, 1..20, 25
    multiplier: Mapped[int] = mapped_column(Integer, nullable=False)  # 0, 1, 2, 3
    score: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    x: Mapped[float] = mapped_column(nullable=False, default=0.0)
    y: Mapped[float] = mapped_column(nullable=False, default=0.0)
    z: Mapped[float] = mapped_column(nullable=False, default=0.0)
    confidence: Mapped[float] = mapped_column(nullable=False, default=1.0)
    source: Mapped[str] = mapped_column(
        String(16), nullable=False, default=ThrowSource.AUTO.value
    )
    busted: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    raw: Mapped[Dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, index=True
    )

    match: Mapped[Match] = relationship(back_populates="throws")
    leg: Mapped[Leg] = relationship(back_populates="throws")
    player: Mapped[Player] = relationship(back_populates="throws")

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        if getattr(self, "segment", None) is None or getattr(self, "multiplier", None) is None:
            return
        self.normalize()

    def normalize(self) -> None:
        """Validiert Segment/Multiplikator und berechnet die Punktzahl neu."""
        if self.segment == 0:
            self.multiplier = 0
            self.score = 0
        elif self.segment == 25:
            # Bull: single = 25, double (Bullseye) = 50, triple gibt es nicht
            self.multiplier = 2 if self.multiplier == 2 else 1
            self.score = 50 if self.multiplier == 2 else 25
        else:
            if not 1 <= self.segment <= 20:
                raise ValueError(f"Ungültiges Segment: {self.segment}")
            self.multiplier = 1 if self.multiplier not in (1, 2, 3) else self.multiplier
            self.score = self.segment * self.multiplier

    @property
    def label(self) -> str:
        """Menschlich lesbare Bezeichnung: T20, D16, BULL, 25, MISS."""
        if self.segment == 0:
            return "MISS"
        if self.segment == 25:
            return "BULL" if self.multiplier == 2 else "25"
        return f"{ {1: 'S', 2: 'D', 3: 'T'}[self.multiplier] }{self.segment}"

    def as_dict(self, exclude: Iterable[str] = ()) -> Dict[str, Any]:
        data = super().as_dict(exclude=exclude)
        data.setdefault("label", self.label)
        return data

    def __repr__(self) -> str:  # pragma: no cover
        return f"<DartThrow {self.id}: {self.label} ({self.x:.1f},{self.y:.1f})>"


# --------------------------------------------------------------------------- #
# Kalibrierung & Diagnose
# --------------------------------------------------------------------------- #

class CalibrationProfile(SerializerMixin, Base):
    """Gespeicherte Homografie pro Kamera (stabile Kamera-ID als Schlüssel)."""

    __tablename__ = "calibration_profiles"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    camera_id: Mapped[str] = mapped_column(String(80), nullable=False, unique=True)
    name: Mapped[str] = mapped_column(String(80), nullable=False, default="")
    homography: Mapped[List[List[float]]] = mapped_column(JSON, nullable=False)
    intrinsics: Mapped[Dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )


class DetectionEvent(SerializerMixin, Base):
    """Diagnose-Log für Bewegungs-/Entfernungs-Erkennung (optional)."""

    __tablename__ = "detection_events"
    __table_args__ = (Index("ix_detection_events_time", "created_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    camera_id: Mapped[str] = mapped_column(String(80), nullable=False, default="")
    kind: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    payload: Mapped[Dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )


# --------------------------------------------------------------------------- #
# Engine / Session factory
# --------------------------------------------------------------------------- #

def init_db(db_path: str = "darts_local.db", echo: bool = False) -> Engine:
    """
    Erstellt die SQLite-Datei (falls nötig) und alle Tabellen.

    WAL + foreign_keys sind wichtig, damit parallele Threads (Kamera, API,
    WebSockets) ohne "database is locked"-Fehler lesen und schreiben können.
    """
    absolute = os.path.abspath(db_path)
    os.makedirs(os.path.dirname(absolute) or ".", exist_ok=True)
    engine = create_engine(
        f"sqlite:///{absolute}",
        echo=echo,
        future=True,
        connect_args={"check_same_thread": False, "timeout": 15},
    )

    @event.listens_for(engine, "connect")
    def _sqlite_pragmas(dbapi_connection: Any, _: Any) -> None:
        cur = dbapi_connection.cursor()
        cur.execute("PRAGMA foreign_keys=ON")
        cur.execute("PRAGMA journal_mode=WAL")
        cur.execute("PRAGMA synchronous=NORMAL")
        cur.execute("PRAGMA busy_timeout=15000")
        cur.close()

    Base.metadata.create_all(engine)
    return engine


def make_session_factory(engine: Engine) -> sessionmaker[Session]:
    """Session-Factory mit expire_on_commit=False für API-Antworten."""
    return sessionmaker(bind=engine, expire_on_commit=False, future=True)


# --------------------------------------------------------------------------- #
# Kompakter Repository-Helfer
# --------------------------------------------------------------------------- #

class DartsRepository:
    """
    Minimaler, aber vollständiger Repository-Layer für die Kernoperationen.
    Die spätere Game-Engine kann hierauf aufbauen; Statistiken laufen über
    normale SQL-Abfragen auf derselben Session.
    """

    def __init__(self, db_path: str = "darts_local.db", echo: bool = False) -> None:
        self.engine = init_db(db_path, echo=echo)
        self.Session = make_session_factory(self.engine)

    def dispose(self) -> None:
        """Gibt offene SQLite-Verbindungen frei (wichtig unter Windows)."""
        self.engine.dispose()

    # -- Spieler ----------------------------------------------------------- #

    def create_player(self, name: str, color: str = "#4dd2ff", avatar: str = "") -> Player:
        with self.Session() as session:
            player = Player(name=name.strip(), color=color, avatar=avatar)
            session.add(player)
            session.commit()
            session.refresh(player)
            return player

    def list_players(self) -> List[Player]:
        with self.Session() as session:
            return list(session.scalars(select(Player).order_by(Player.id)))

    def update_player(self, player_id: int, **changes: Any) -> Optional[Player]:
        allowed = {"name", "color", "avatar"}
        with self.Session() as session:
            player = session.get(Player, player_id)
            if player is None:
                return None
            for key, value in changes.items():
                if key in allowed:
                    setattr(player, key, value)
            session.commit()
            session.refresh(player)
            return player

    def delete_player(self, player_id: int) -> bool:
        with self.Session() as session:
            player = session.get(Player, player_id)
            if player is None:
                return False
            session.delete(player)
            session.commit()
            return True

    # -- Match / Leg ------------------------------------------------------- #

    def create_match(
        self,
        mode: str,
        player_ids: Sequence[int],
        variant: str = "",
        settings: Optional[Dict[str, Any]] = None,
    ) -> Match:
        if len(player_ids) < 1:
            raise ValueError("Mindestens ein Spieler ist erforderlich.")
        with self.Session() as session:
            match = Match(
                mode=mode,
                variant=variant,
                settings=dict(settings or {}),
                status="running",
            )
            session.add(match)
            session.flush()  # id verfügbar machen
            for seat, pid in enumerate(player_ids):
                if session.get(Player, pid) is None:
                    raise ValueError(f"Spieler {pid} existiert nicht.")
                session.add(MatchPlayer(match_id=match.id, player_id=pid, seat=seat))
            session.commit()
            session.refresh(match)
            return match

    def ensure_leg(
        self, match_id: int, leg_index: int = 1, set_index: int = 1
    ) -> Leg:
        with self.Session() as session:
            leg = session.scalar(
                select(Leg).where(
                    Leg.match_id == match_id,
                    Leg.set_index == set_index,
                    Leg.leg_index == leg_index,
                )
            )
            if leg is None:
                leg = Leg(match_id=match_id, leg_index=leg_index, set_index=set_index)
                session.add(leg)
                session.commit()
                session.refresh(leg)
            return leg

    def finish_leg(self, leg_id: int, winner_id: int) -> None:
        with self.Session() as session:
            leg = session.get(Leg, leg_id)
            if leg is not None:
                leg.winner_id = winner_id
                leg.finished_at = utcnow()
                session.commit()

    def finish_match(self, match_id: int, winner_id: int) -> None:
        with self.Session() as session:
            match = session.get(Match, match_id)
            if match is not None:
                match.winner_id = winner_id
                match.status = "finished"
                match.finished_at = utcnow()
                session.commit()

    def cancel_match(self, match_id: int) -> None:
        """Match ohne Sieger abbrechen (bleibt als Historie, Status cancelled)."""
        with self.Session() as session:
            match = session.get(Match, match_id)
            if match is not None:
                match.status = "cancelled"
                match.finished_at = utcnow()
                session.commit()

    # -- Würfe ------------------------------------------------------------- #

    def log_throw(
        self,
        *,
        match_id: int,
        leg_id: int,
        player_id: int,
        round_no: int,
        dart_no: int,
        segment: int,
        multiplier: int,
        x: float = 0.0,
        y: float = 0.0,
        z: float = 0.0,
        confidence: float = 1.0,
        source: str = ThrowSource.AUTO.value,
        busted: bool = False,
        raw: Optional[Dict[str, Any]] = None,
    ) -> DartThrow:
        """Schreibt genau einen Dart in die Datenbank (Dart-by-Dart-Logging)."""
        with self.Session() as session:
            throw = DartThrow(
                match_id=match_id,
                leg_id=leg_id,
                player_id=player_id,
                round_no=round_no,
                dart_no=dart_no,
                segment=segment,
                multiplier=multiplier,
                x=float(x),
                y=float(y),
                z=float(z),
                confidence=float(confidence),
                source=source,
                busted=bool(busted),
                raw=dict(raw or {}),
            )
            session.add(throw)
            session.commit()
            session.refresh(throw)
            return throw

    def list_throws(
        self, match_id: Optional[int] = None, leg_id: Optional[int] = None
    ) -> List[DartThrow]:
        stmt = select(DartThrow).order_by(DartThrow.id)
        if match_id is not None:
            stmt = stmt.where(DartThrow.match_id == match_id)
        if leg_id is not None:
            stmt = stmt.where(DartThrow.leg_id == leg_id)
        with self.Session() as session:
            return list(session.scalars(stmt))

    def correct_throw(
        self, throw_id: int, segment: int, multiplier: int
    ) -> Optional[DartThrow]:
        """Manuelle Korrektur eines einzelnen Darts (UI-Klick aufs Board)."""
        with self.Session() as session:
            throw = session.get(DartThrow, throw_id)
            if throw is None:
                return None
            throw.segment = segment
            throw.multiplier = multiplier
            throw.normalize()
            throw.source = ThrowSource.MANUAL.value
            throw.confidence = 1.0
            session.commit()
            session.refresh(throw)
            return throw

    def delete_throw(self, throw_id: int) -> bool:
        with self.Session() as session:
            throw = session.get(DartThrow, throw_id)
            if throw is None:
                return False
            session.delete(throw)
            session.commit()
            return True

    def mark_throws_busted(self, throw_ids: Sequence[int], busted: bool = True) -> None:
        """Markiert alle Darts einer Aufnahme als Bust (für X01/Bob's 27)."""
        if not throw_ids:
            return
        with self.Session() as session:
            for throw in session.scalars(select(DartThrow).where(DartThrow.id.in_(throw_ids))):
                throw.busted = bool(busted)
            session.commit()

    # -- Statistik-Bausteine ---------------------------------------------- #

    def basic_player_stats(self, player_id: int) -> Dict[str, Any]:
        """Beispielabfrage: Matches, Legs, Darts, 3-Dart-Average."""
        with self.Session() as session:
            matches = session.scalar(
                select(func.count(MatchPlayer.match_id)).where(
                    MatchPlayer.player_id == player_id
                )
            ) or 0
            wins = session.scalar(
                select(func.count(Match.id)).where(Match.winner_id == player_id)
            ) or 0
            leg_wins = session.scalar(
                select(func.count(Leg.id)).where(Leg.winner_id == player_id)
            ) or 0
            darts = session.scalar(
                select(func.count(DartThrow.id)).where(DartThrow.player_id == player_id)
            ) or 0
            points = session.scalar(
                select(func.coalesce(func.sum(DartThrow.score), 0)).where(
                    DartThrow.player_id == player_id
                )
            ) or 0
        return {
            "player_id": player_id,
            "matches": int(matches),
            "wins": int(wins),
            "win_rate": round(100.0 * wins / matches, 2) if matches else 0.0,
            "leg_wins": int(leg_wins),
            "darts": int(darts),
            "three_dart_average": round(3.0 * points / darts, 2) if darts else 0.0,
        }

    def heatmap_points(
        self, player_id: int, limit: int = 5000
    ) -> List[Tuple[float, float, int]]:
        """Punkte für die SVG-Heatmap: (x_mm, y_mm, score)."""
        stmt = (
            select(DartThrow.x, DartThrow.y, DartThrow.score)
            .where(DartThrow.player_id == player_id)
            .order_by(DartThrow.id.desc())
            .limit(limit)
        )
        with self.Session() as session:
            return [(float(r[0]), float(r[1]), int(r[2])) for r in session.execute(stmt)]

    # -- Kalibrierung ------------------------------------------------------ #

    def save_calibration(
        self,
        camera_id: str,
        homography: List[List[float]],
        intrinsics: Optional[Dict[str, Any]] = None,
        name: str = "",
    ) -> CalibrationProfile:
        with self.Session() as session:
            profile = session.scalar(
                select(CalibrationProfile).where(CalibrationProfile.camera_id == camera_id)
            )
            if profile is None:
                profile = CalibrationProfile(camera_id=camera_id)
                session.add(profile)
            profile.homography = homography
            profile.intrinsics = dict(intrinsics or {})
            profile.name = name
            profile.updated_at = utcnow()
            session.commit()
            session.refresh(profile)
            return profile

    def get_calibration(self, camera_id: str) -> Optional[CalibrationProfile]:
        with self.Session() as session:
            return session.scalar(
                select(CalibrationProfile).where(CalibrationProfile.camera_id == camera_id)
            )


__all__ = [
    "Base",
    "GameMode",
    "InMode",
    "OutMode",
    "ScoreStyle",
    "ThrowSource",
    "Player",
    "Match",
    "MatchPlayer",
    "Leg",
    "DartThrow",
    "CalibrationProfile",
    "DetectionEvent",
    "init_db",
    "make_session_factory",
    "DartsRepository",
    "utcnow",
]
