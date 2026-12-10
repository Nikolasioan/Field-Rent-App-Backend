"""Leagues: an organizer runs a competition of teams in one sport with fixtures, results and statistics."""

import uuid
from datetime import datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, TimestampMixin, UUIDPrimaryKeyMixin
from app.db.types import pg_enum
from app.modules.fields.models import Sport


class LeagueFormat(StrEnum):
    ROUND_ROBIN = "round_robin"  # everyone plays everyone (once or home and away)
    KNOCKOUT = "knockout"  # single elimination bracket
    GROUPS_KNOCKOUT = "groups_knockout"  # round-robin groups, then a bracket of the best teams
    CUSTOM = "custom"  # the organizer adds every match by hand


class MatchStage(StrEnum):
    LEAGUE = "league"  # counts in the single league table
    GROUP = "group"  # counts in its group table
    KNOCKOUT = "knockout"  # bracket match, must produce a winner


class MatchStatus(StrEnum):
    SCHEDULED = "scheduled"
    COMPLETED = "completed"
    POSTPONED = "postponed"
    CANCELLED = "cancelled"


class EventType(StrEnum):
    """Football match events. Assists are attached to the goal they set up."""

    GOAL = "goal"
    PENALTY_GOAL = "penalty_goal"
    OWN_GOAL = "own_goal"  # player belongs to the conceding team
    YELLOW_CARD = "yellow_card"
    RED_CARD = "red_card"  # straight red; a second yellow is recorded as a second yellow_card


class LeagueRole(StrEnum):
    """Who someone is in a league. Ordered from most to least rights."""

    MAIN = "main"  # everything, including league settings, coordinators and deleting the league
    COORDINATOR = "coordinator"  # runs the competition: teams, fixtures, results, requests, members
    MEMBER = "member"  # sees the league (private leagues), manages their own team if they have one

    @property
    def rank(self) -> int:
        return {LeagueRole.MAIN: 3, LeagueRole.COORDINATOR: 2, LeagueRole.MEMBER: 1}[self]

    @property
    def runs_league(self) -> bool:
        return self in (LeagueRole.MAIN, LeagueRole.COORDINATOR)


class JoinRequestStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    DECLINED = "declined"


class League(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "leagues"
    __table_args__ = (
        Index("ix_leagues_public_sport", "is_public", "sport"),
        CheckConstraint("max_teams IS NULL OR max_teams BETWEEN 2 AND 32", name="max_teams_range"),
    )

    # Who created the league. Rights come from LeagueMember roles; the league outlives its creator.
    organizer_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )
    # A venue can host the league; matches may then be played on its fields.
    company_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("companies.id", ondelete="SET NULL"), index=True
    )
    name: Mapped[str] = mapped_column(String(100))
    season: Mapped[str | None] = mapped_column(String(40))
    description: Mapped[str | None] = mapped_column(Text)
    sport: Mapped[Sport] = mapped_column(pg_enum(Sport, "sport"))
    format: Mapped[LeagueFormat] = mapped_column(pg_enum(LeagueFormat, "league_format"))
    # Public leagues are listed and readable by anyone; private ones only by the organizer and members.
    is_public: Mapped[bool] = mapped_column(Boolean, default=True)
    # Public leagues: people may ask to join with their team; the organizer approves each request.
    accepts_requests: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    # Private leagues: anyone who enters this code joins. Null when the organizer turned it off.
    invite_code: Mapped[str | None] = mapped_column(String(8), unique=True)
    # The organizer's own cap on teams (2 to MAX_TEAMS). Null: only the app-wide limit applies.
    max_teams: Mapped[int | None] = mapped_column(SmallInteger)
    timezone: Mapped[str] = mapped_column(String(64), default="Europe/Athens")
    # Validated per sport and format by app.modules.leagues.rules (points, sets, periods, cards…).
    settings: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)

    teams: Mapped[list["Team"]] = relationship(
        back_populates="league", cascade="all, delete-orphan", order_by="Team.seed"
    )


class Team(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """A team, or a single player / pair in tennis and padel."""

    __tablename__ = "league_teams"
    __table_args__ = (UniqueConstraint("league_id", "name", name="uq_league_teams_league_name"),)

    league_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("leagues.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(60))
    short_name: Mapped[str | None] = mapped_column(String(4))
    color: Mapped[str | None] = mapped_column(String(7))  # #RRGGBB
    seed: Mapped[int] = mapped_column(SmallInteger, default=0)  # draw order / seeding
    group_label: Mapped[str | None] = mapped_column(String(2))
    captain_name: Mapped[str | None] = mapped_column(String(100))
    contact_phone: Mapped[str | None] = mapped_column(String(32))
    # The member who brought the team in through a join request; they keep its players up to date.
    manager_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), index=True
    )

    league: Mapped[League] = relationship(back_populates="teams")
    players: Mapped[list["Player"]] = relationship(
        back_populates="team", cascade="all, delete-orphan", order_by="Player.number"
    )


class Player(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "league_players"
    __table_args__ = (
        CheckConstraint("number IS NULL OR number BETWEEN 0 AND 99", name="number_range"),
        Index("ix_league_players_team", "team_id"),
    )

    team_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("league_teams.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(100))
    number: Mapped[int | None] = mapped_column(SmallInteger)
    position: Mapped[str | None] = mapped_column(String(30))

    team: Mapped[Team] = relationship(back_populates="players")


class Match(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "league_matches"
    __table_args__ = (
        CheckConstraint("home_team_id IS NULL OR home_team_id <> away_team_id", name="different_teams"),
        Index("ix_league_matches_league_round", "league_id", "stage", "round"),
    )

    league_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("leagues.id", ondelete="CASCADE"))
    stage: Mapped[MatchStage] = mapped_column(pg_enum(MatchStage, "match_stage"))
    round: Mapped[int] = mapped_column(SmallInteger)
    group_label: Mapped[str | None] = mapped_column(String(2))
    # Knockout teams are unknown until earlier rounds finish.
    home_team_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("league_teams.id", ondelete="CASCADE")
    )
    away_team_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("league_teams.id", ondelete="CASCADE")
    )
    # Bracket wiring: the winner moves to next_match as its home or away team.
    bracket_index: Mapped[int | None] = mapped_column(SmallInteger)
    next_match_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("league_matches.id", ondelete="SET NULL")
    )
    next_slot: Mapped[str | None] = mapped_column(String(4))  # "home" | "away"

    scheduled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    field_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("fields.id", ondelete="SET NULL"))
    location: Mapped[str | None] = mapped_column(String(120))
    status: Mapped[MatchStatus] = mapped_column(pg_enum(MatchStatus, "match_status"), default=MatchStatus.SCHEDULED)

    # Result, normalized by the sport rules: goals (football), points (basketball) or sets won.
    home_score: Mapped[int | None] = mapped_column(SmallInteger)
    away_score: Mapped[int | None] = mapped_column(SmallInteger)
    winner_team_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("league_teams.id", ondelete="SET NULL")
    )
    # Sport detail: periods, set scores, penalty shoot-out, walkover flag.
    detail: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    events: Mapped[list["MatchEvent"]] = relationship(
        cascade="all, delete-orphan", order_by="MatchEvent.minute.nulls_last()"
    )
    player_stats: Mapped[list["PlayerMatchStat"]] = relationship(cascade="all, delete-orphan")


class MatchEvent(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "league_match_events"
    __table_args__ = (
        CheckConstraint("minute IS NULL OR minute BETWEEN 0 AND 150", name="minute_range"),
        Index("ix_league_match_events_match", "match_id"),
    )

    match_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("league_matches.id", ondelete="CASCADE"))
    type: Mapped[EventType] = mapped_column(pg_enum(EventType, "match_event_type"))
    team_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("league_teams.id", ondelete="CASCADE"))
    player_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("league_players.id", ondelete="SET NULL")
    )
    assist_player_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("league_players.id", ondelete="SET NULL")
    )
    minute: Mapped[int | None] = mapped_column(SmallInteger)


class PlayerMatchStat(UUIDPrimaryKeyMixin, Base):
    """Box-score line of one player in one match (basketball, volleyball)."""

    __tablename__ = "league_player_match_stats"
    __table_args__ = (UniqueConstraint("match_id", "player_id", name="uq_player_match_stats_match_player"),)

    match_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("league_matches.id", ondelete="CASCADE"))
    player_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("league_players.id", ondelete="CASCADE")
    )
    team_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("league_teams.id", ondelete="CASCADE"))
    stats: Mapped[dict[str, int]] = mapped_column(JSONB, default=dict)


class LeagueFollow(Base):
    """Someone following a league: new fixture lists, changed matches and results."""

    __tablename__ = "league_follows"

    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    league_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("leagues.id", ondelete="CASCADE"), primary_key=True, index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class TeamFollow(Base):
    """Someone following one team: its match-day reminders, changes to its matches and its results."""

    __tablename__ = "league_team_follows"

    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    team_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("league_teams.id", ondelete="CASCADE"), primary_key=True, index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class LeagueMember(Base):
    """Someone who belongs to a league, with their role. They see it under My leagues and, if it is
    private, may read it. Main coordinators and coordinators run it."""

    __tablename__ = "league_members"

    league_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("leagues.id", ondelete="CASCADE"), primary_key=True
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True, index=True
    )
    role: Mapped[LeagueRole] = mapped_column(
        pg_enum(LeagueRole, "league_role"), default=LeagueRole.MEMBER, server_default=LeagueRole.MEMBER.value
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    # When they got their current role: the longest-serving coordinator is first in line to take over.
    role_since: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class LeagueInvite(UUIDPrimaryKeyMixin, Base):
    """An invitation to a league, addressed to an email: to join a private league as a member, or to
    become a coordinator or main coordinator of any league. Whoever confirmed that email may accept it."""

    __tablename__ = "league_invites"
    __table_args__ = (UniqueConstraint("league_id", "email", name="uq_league_invites_league_email"),)

    league_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("leagues.id", ondelete="CASCADE"))
    email: Mapped[str] = mapped_column(String(254), index=True)  # always lowercase
    role: Mapped[LeagueRole] = mapped_column(
        pg_enum(LeagueRole, "league_role"), default=LeagueRole.MEMBER, server_default=LeagueRole.MEMBER.value
    )
    invited_by_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class JoinRequest(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """A request to enter a public league with a team. Approving it creates the team and its players."""

    __tablename__ = "league_join_requests"
    __table_args__ = (
        # One open request per person per league.
        Index(
            "uq_league_join_requests_pending",
            "league_id",
            "user_id",
            unique=True,
            postgresql_where=text("status = 'pending'"),
        ),
        Index("ix_league_join_requests_league_status", "league_id", "status"),
    )

    league_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("leagues.id", ondelete="CASCADE"))
    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"))
    status: Mapped[JoinRequestStatus] = mapped_column(
        pg_enum(JoinRequestStatus, "join_request_status"), default=JoinRequestStatus.PENDING
    )
    team_name: Mapped[str] = mapped_column(String(60))
    short_name: Mapped[str | None] = mapped_column(String(4))
    color: Mapped[str | None] = mapped_column(String(7))
    contact_phone: Mapped[str | None] = mapped_column(String(32))
    message: Mapped[str | None] = mapped_column(String(300))
    # [{"name": ..., "number": ..., "position": ...}], validated on the way in.
    players: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list)
    decline_reason: Mapped[str | None] = mapped_column(String(200))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    team_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("league_teams.id", ondelete="SET NULL")
    )
