"""Request and response bodies of the leagues API."""

import uuid
from datetime import datetime, time
from enum import StrEnum
from typing import Annotated, Any, Literal

from pydantic import EmailStr, Field, StringConstraints, field_validator, model_validator

from app.core.schemas import (
    ApiDate,
    LongText,
    NaiveOrAwareDatetime,
    Name,
    Phone,
    RequestModel,
    ResponseModel,
    ShortText,
    SingleLine,
)
from app.modules.fields.models import Sport
from app.modules.leagues.models import (
    EventType,
    JoinRequestStatus,
    LeagueFormat,
    LeagueRole,
    MatchStage,
    MatchStatus,
)

ShortName = Annotated[str, StringConstraints(min_length=1, max_length=4, pattern=r"^[A-Za-z0-9Α-Ωα-ω]+$")]
HexColor = Annotated[str, StringConstraints(pattern=r"^#[0-9A-Fa-f]{6}$")]
TeamName = Annotated[str, StringConstraints(min_length=1, max_length=60), SingleLine]
Season = Annotated[str, StringConstraints(min_length=1, max_length=40), SingleLine]
Position = Annotated[str, StringConstraints(min_length=1, max_length=30), SingleLine]
Location = Annotated[str, StringConstraints(min_length=1, max_length=120), SingleLine]
Score = Annotated[int, Field(ge=0, le=999)]


class LeagueStatus(StrEnum):
    DRAFT = "draft"  # teams are being added, no fixtures yet
    ACTIVE = "active"
    FINISHED = "finished"


class Side(StrEnum):
    HOME = "home"
    AWAY = "away"

    @property
    def other(self) -> "Side":
        return Side.AWAY if self is Side.HOME else Side.HOME


# ---------------------------------------------------------------- leagues


# Organizer-set team cap; the app-wide ceiling is service.MAX_TEAMS (kept equal to 32).
MaxTeams = Annotated[int, Field(ge=2, le=32)]


class LeagueCreate(RequestModel):
    name: Name
    season: Season | None = None
    description: LongText | None = None
    sport: Sport
    format: LeagueFormat
    is_public: bool = True
    company_id: uuid.UUID | None = None
    max_teams: MaxTeams | None = None
    timezone: Annotated[str, StringConstraints(min_length=3, max_length=64)] = "Europe/Athens"
    settings: dict[str, Any] = Field(default_factory=dict)

    @field_validator("settings")
    @classmethod
    def _small(cls, value: dict[str, Any]) -> dict[str, Any]:
        if len(value) > 20:
            raise ValueError("Too many settings")
        return value


class LeagueUpdate(RequestModel):
    name: Name | None = None
    season: Season | None = None
    description: LongText | None = None
    is_public: bool | None = None
    accepts_requests: bool | None = None
    company_id: uuid.UUID | None = None
    max_teams: MaxTeams | None = None  # null removes the organizer's limit
    settings: dict[str, Any] | None = None

    @field_validator("settings")
    @classmethod
    def _small(cls, value: dict[str, Any] | None) -> dict[str, Any] | None:
        if value is not None and len(value) > 20:
            raise ValueError("Too many settings")
        return value


class CompanyBrief(ResponseModel):
    id: uuid.UUID
    name: str
    city: str


class LeagueSummaryOut(ResponseModel):
    id: uuid.UUID
    name: str
    season: str | None
    sport: Sport
    format: LeagueFormat
    status: LeagueStatus
    is_public: bool
    is_organizer: bool
    is_member: bool = False  # belongs to the league with any role; shows under My leagues
    my_role: LeagueRole | None = None  # main, coordinator or member
    team_count: int
    max_teams: int | None = None  # the organizer's cap; null: no cap of their own
    company: CompanyBrief | None
    created_at: datetime


class LeagueOut(LeagueSummaryOut):
    description: str | None
    timezone: str
    organizer_name: str
    settings: dict[str, Any]
    teams: list["TeamOut"]
    has_schedule: bool
    has_results: bool
    match_count: int
    completed_count: int
    # Groups format: every group match is played and the bracket can be drawn.
    can_start_knockout: bool
    knockout_started: bool
    is_following: bool = False  # the signed-in person gets this league's notifications
    share_url: str | None = None  # public leagues only: a link that opens the league in the app
    # Joining. accepts_requests: the organizer lets teams ask to join (public leagues only).
    accepts_requests: bool = False
    join_closed: Literal["schedule", "full"] | None = None  # why no team can come in right now
    can_request: bool = False  # this person may send a join request now
    my_request: "JoinRequestBrief | None" = None  # this person's latest request
    # Organizer only.
    pending_requests: int = 0
    member_count: int = 0
    invite_code: str | None = None


class ScheduleIn(RequestModel):
    start_date: ApiDate | None = None
    days_between_rounds: int = Field(7, ge=1, le=60)
    kickoff_time: time | None = None
    shuffle: bool = False  # random draw instead of seed order


# ---------------------------------------------------------------- teams & players


class TeamCreate(RequestModel):
    name: TeamName
    short_name: ShortName | None = None
    color: HexColor | None = None
    seed: int | None = Field(None, ge=1, le=999)
    captain_name: Name | None = None
    contact_phone: Phone | None = None


class TeamUpdate(RequestModel):
    name: TeamName | None = None
    short_name: ShortName | None = None
    color: HexColor | None = None
    seed: int | None = Field(None, ge=1, le=999)
    captain_name: Name | None = None
    contact_phone: Phone | None = None


class TeamOut(ResponseModel):
    id: uuid.UUID
    name: str
    short_name: str | None
    color: str | None
    seed: int
    group_label: str | None
    captain_name: str | None
    contact_phone: str | None = None  # organizer and the team's manager only
    player_count: int = 0
    managed_by_me: bool = False  # the signed-in person brought this team in and keeps its players
    has_manager: bool = False


class PlayerCreate(RequestModel):
    name: Name
    number: int | None = Field(None, ge=0, le=99)
    position: Position | None = None


class PlayerUpdate(RequestModel):
    name: Name | None = None
    number: int | None = Field(None, ge=0, le=99)
    position: Position | None = None


class PlayerOut(ResponseModel):
    id: uuid.UUID
    name: str
    number: int | None
    position: str | None
    suspended_matches: int = 0  # football: matches still to serve
    yellow_cards: int = 0
    red_cards: int = 0
    stats: dict[str, int] = Field(default_factory=dict)  # season totals
    appearances: int = 0


class TeamDetailOut(TeamOut):
    league_id: uuid.UUID
    league_name: str
    sport: Sport
    timezone: str
    is_organizer: bool
    can_edit_players: bool = False  # organizer, or the member who manages the team
    players: list[PlayerOut]
    form: list[str]  # last five results, oldest first: W, D or L
    matches: list["MatchOut"]
    is_following: bool = False


# ---------------------------------------------------------------- matches


class ScorePair(RequestModel):
    home: Score
    away: Score


class EventIn(RequestModel):
    """Football event. team_id is the team of the player (an own goal counts for the opponent)."""

    type: EventType
    team_id: uuid.UUID
    player_id: uuid.UUID | None = None
    assist_player_id: uuid.UUID | None = None
    minute: int | None = Field(None, ge=0, le=150)


class PlayerStatIn(RequestModel):
    player_id: uuid.UUID
    stats: Annotated[
        dict[Annotated[str, StringConstraints(max_length=20)], Annotated[int, Field(ge=0, le=300)]],
        Field(max_length=10),
    ]


class ResultIn(RequestModel):
    """One body for every sport; the sport rules decide which parts are required.

    football: home_score/away_score, events, penalties (drawn knockout)
    basketball: periods (quarters + overtimes), player_stats
    volleyball, tennis, padel: sets, player_stats (volleyball)
    """

    home_score: Annotated[int, Field(ge=0, le=99)] | None = None
    away_score: Annotated[int, Field(ge=0, le=99)] | None = None
    periods: list[ScorePair] | None = Field(None, max_length=12)
    sets: list[ScorePair] | None = Field(None, max_length=5)
    penalties: ScorePair | None = None
    events: list[EventIn] = Field(default_factory=list, max_length=120)
    player_stats: list[PlayerStatIn] = Field(default_factory=list, max_length=80)


class WalkoverIn(RequestModel):
    winner: Side


class MatchCreate(RequestModel):
    """Custom format: the organizer adds every match."""

    home_team_id: uuid.UUID
    away_team_id: uuid.UUID
    round: int = Field(1, ge=1, le=200)
    knockout: bool = False  # must produce a winner (no draws), not counted in the table
    scheduled_at: NaiveOrAwareDatetime | None = None
    field_id: uuid.UUID | None = None
    location: Location | None = None


class MatchUpdate(RequestModel):
    scheduled_at: NaiveOrAwareDatetime | None = None
    field_id: uuid.UUID | None = None
    location: Location | None = None
    status: Literal[MatchStatus.SCHEDULED, MatchStatus.POSTPONED, MatchStatus.CANCELLED] | None = None


class TeamBrief(ResponseModel):
    id: uuid.UUID
    name: str
    short_name: str | None
    color: str | None


class MatchOut(ResponseModel):
    id: uuid.UUID
    league_id: uuid.UUID
    stage: MatchStage
    round: int
    group_label: str | None
    bracket_index: int | None
    next_match_id: uuid.UUID | None
    home_team: TeamBrief | None
    away_team: TeamBrief | None
    scheduled_at: datetime | None
    field_id: uuid.UUID | None
    field_name: str | None
    location: str | None
    status: MatchStatus
    home_score: int | None
    away_score: int | None
    winner_team_id: uuid.UUID | None
    detail: dict[str, Any]


class EventOut(ResponseModel):
    id: uuid.UUID
    type: EventType
    team_id: uuid.UUID
    player_id: uuid.UUID | None
    player_name: str | None
    assist_player_id: uuid.UUID | None
    assist_player_name: str | None
    minute: int | None


class PlayerStatOut(ResponseModel):
    player_id: uuid.UUID
    player_name: str
    number: int | None
    team_id: uuid.UUID
    stats: dict[str, int]


class LineupPlayer(ResponseModel):
    id: uuid.UUID
    name: str
    number: int | None
    position: str | None
    suspended: bool


class MatchDetailOut(MatchOut):
    league_name: str
    sport: Sport
    timezone: str
    is_organizer: bool
    events: list[EventOut]
    player_stats: list[PlayerStatOut]
    home_players: list[LineupPlayer]
    away_players: list[LineupPlayer]
    # Result can be removed only while no later bracket match depends on it.
    can_edit_result: bool


# ---------------------------------------------------------------- standings & stats


class StandingRow(ResponseModel):
    position: int
    team: TeamBrief
    played: int
    won: int
    drawn: int
    lost: int
    scored: int  # goals, points or sets
    conceded: int
    diff: int
    points: int
    sets_won: int | None = None
    sets_lost: int | None = None
    games_won: int | None = None  # tennis / padel games
    games_lost: int | None = None
    rallies_won: int | None = None  # volleyball points
    rallies_lost: int | None = None
    form: list[str]
    qualifies: bool = False  # groups format: inside the knockout places


class StandingGroup(ResponseModel):
    label: str | None
    rows: list[StandingRow]


class StandingsOut(ResponseModel):
    sport: Sport
    groups: list[StandingGroup]


class LeaderEntry(ResponseModel):
    player_id: uuid.UUID
    player_name: str
    team: TeamBrief
    value: int
    games: int
    per_game: float | None


class LeaderCategoryOut(ResponseModel):
    key: str
    entries: list[LeaderEntry]


class LeagueStatsOut(ResponseModel):
    sport: Sport
    categories: list[LeaderCategoryOut]
    matches_played: int
    total_scored: int  # goals / points / sets across the league
    average_per_match: float
    suspended: list["SuspensionOut"]


class SuspensionOut(ResponseModel):
    player_id: uuid.UUID
    player_name: str
    team: TeamBrief
    matches: int


# ---------------------------------------------------------------- joining: requests, invites, members


class JoinRequestCreate(RequestModel):
    team_name: TeamName
    short_name: ShortName | None = None
    color: HexColor | None = None
    contact_phone: Phone | None = None
    message: ShortText | None = None
    players: list[PlayerCreate] = Field(default_factory=list, max_length=40)

    @field_validator("players")
    @classmethod
    def _unique_numbers(cls, value: list[PlayerCreate]) -> list[PlayerCreate]:
        numbers = [p.number for p in value if p.number is not None]
        if len(numbers) != len(set(numbers)):
            raise ValueError("Two players wear the same number")
        return value


class JoinRequestDecline(RequestModel):
    reason: Annotated[str, StringConstraints(max_length=200)] | None = None


class JoinRequestBrief(ResponseModel):
    id: uuid.UUID
    status: JoinRequestStatus
    team_name: str
    decline_reason: str | None
    created_at: datetime


class JoinRequestOut(JoinRequestBrief):
    applicant_name: str
    short_name: str | None
    color: str | None
    contact_phone: str | None
    message: str | None
    players: list[PlayerCreate]


class InviteCreate(RequestModel):
    """Invite by email, or (to make them a coordinator) a member of the league by their id."""

    email: EmailStr | None = None
    user_id: uuid.UUID | None = None
    role: LeagueRole = LeagueRole.MEMBER

    @model_validator(mode="after")
    def _one_target(self) -> "InviteCreate":
        if (self.email is None) == (self.user_id is None):
            raise ValueError("Give an email or a member, not both")
        return self

    @field_validator("email")
    @classmethod
    def _lower(cls, value: str | None) -> str | None:
        return value.lower() if value else value


class InviteOut(ResponseModel):
    id: uuid.UUID
    email: str | None  # someone new; None when the invitation is for someone already in the league
    user_id: uuid.UUID | None = None  # set (with their name) for people already in the league
    name: str | None = None
    role: LeagueRole
    created_at: datetime


class MemberOut(ResponseModel):
    user_id: uuid.UUID
    name: str
    role: LeagueRole
    teams: list[str]  # teams they manage in this league
    joined_at: datetime


class RoleChange(RequestModel):
    """Lowering a role (stepping down, or a main coordinator taking a coordinator's role away).
    Raising a role is an invitation the person accepts."""

    role: LeagueRole


class MembersOut(ResponseModel):
    my_role: LeagueRole
    members: list[MemberOut]
    invites: list[InviteOut]  # sent, not answered yet
    invite_code: str | None


class InviteCodeOut(ResponseModel):
    invite_code: str | None


class LeagueInvitationOut(ResponseModel):
    """An invitation as the invited person sees it, before they can open the league."""

    id: uuid.UUID
    league_id: uuid.UUID
    league_name: str
    season: str | None
    sport: Sport
    organizer_name: str
    team_count: int
    role: LeagueRole  # what accepting makes them
    created_at: datetime


class JoinByCodeIn(RequestModel):
    code: Annotated[str, StringConstraints(min_length=4, max_length=12)]


class LeaguePreviewOut(ResponseModel):
    """What a code opens before joining: enough to recognize the league, nothing more."""

    league_id: uuid.UUID
    league_name: str
    season: str | None
    sport: Sport
    organizer_name: str
    team_count: int
    already_member: bool
