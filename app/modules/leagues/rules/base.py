"""The contract every sport implements.

A sport's rules turn the organizer's raw input into a validated, normalized outcome, award table
points and decide how teams are ranked. Everything here is pure (no database), so it is easy to test.
"""

import uuid
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, ClassVar, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.core.errors import ValidationFailed
from app.modules.fields.models import Sport
from app.modules.leagues.models import EventType
from app.modules.leagues.schemas import ResultIn, ScorePair, Side


class SettingsBase(BaseModel):
    """Format options shared by every sport."""

    model_config = ConfigDict(extra="forbid")

    legs: Literal[1, 2] = 1  # round robin: once, or home and away
    groups: int = Field(2, ge=2, le=8)  # groups format: number of groups
    advance_per_group: Literal[1, 2, 4] = 2  # groups format: teams per group reaching the bracket


# Settings that shape the fixture list: locked once the schedule exists.
FORMAT_KEYS = frozenset({"legs", "groups", "advance_per_group"})


@dataclass(frozen=True)
class MatchContext:
    home_team_id: uuid.UUID
    away_team_id: uuid.UUID
    home_players: frozenset[uuid.UUID]
    away_players: frozenset[uuid.UUID]
    knockout: bool  # a winner is required

    def side_of_team(self, team_id: uuid.UUID) -> Side | None:
        if team_id == self.home_team_id:
            return Side.HOME
        if team_id == self.away_team_id:
            return Side.AWAY
        return None

    def team_of(self, side: Side) -> uuid.UUID:
        return self.home_team_id if side is Side.HOME else self.away_team_id

    def players_of(self, side: Side) -> frozenset[uuid.UUID]:
        return self.home_players if side is Side.HOME else self.away_players

    def side_of_player(self, player_id: uuid.UUID) -> Side | None:
        if player_id in self.home_players:
            return Side.HOME
        if player_id in self.away_players:
            return Side.AWAY
        return None


@dataclass
class EventRecord:
    type: EventType
    team_id: uuid.UUID
    player_id: uuid.UUID | None
    assist_player_id: uuid.UUID | None
    minute: int | None


@dataclass
class StatRecord:
    player_id: uuid.UUID
    team_id: uuid.UUID
    stats: dict[str, int]


@dataclass
class Outcome:
    home_score: int
    away_score: int
    winner: Side | None
    detail: dict[str, Any]
    events: list[EventRecord] = field(default_factory=list)
    stats: list[StatRecord] = field(default_factory=list)


@dataclass(frozen=True)
class SideResult:
    """One team's view of a completed match, as the standings see it."""

    scored: int
    conceded: int
    detail: dict[str, Any]
    side: Side

    @property
    def walkover_loss(self) -> bool:
        return self.detail.get("walkover") == self.side.other.value

    @property
    def outcome(self) -> Literal["W", "D", "L"]:
        winner = self.detail.get("winner")
        if winner is not None:  # knockout decided on penalties
            return "W" if winner == self.side.value else "L"
        if self.scored > self.conceded:
            return "W"
        return "D" if self.scored == self.conceded else "L"


@dataclass
class TableExtras:
    sets_won: int = 0
    sets_lost: int = 0
    games_won: int = 0
    games_lost: int = 0
    rallies_won: int = 0
    rallies_lost: int = 0


@dataclass(frozen=True)
class LeaderCategory:
    key: str  # a season-total statistic (see statistics.player_totals)
    per_game: bool = False  # also rank-worthy as an average


@dataclass
class TableRow:
    """Accumulated standings of one team; the sport decides the ranking order."""

    team_id: uuid.UUID
    name: str
    played: int = 0
    won: int = 0
    drawn: int = 0
    lost: int = 0
    scored: int = 0
    conceded: int = 0
    points: int = 0
    extras: TableExtras = field(default_factory=TableExtras)
    form: list[str] = field(default_factory=list)

    @property
    def diff(self) -> int:
        return self.scored - self.conceded


def ratio(won: int, lost: int) -> float:
    if lost == 0:
        return float("inf") if won else 0.0
    return won / lost


class SportRules(ABC):
    sport: ClassVar[Sport]
    settings_model: ClassVar[type[SettingsBase]]
    # Scoring settings: locked once a result exists, because old results were validated against them.
    scoring_keys: ClassVar[frozenset[str]] = frozenset()
    stat_keys: ClassVar[tuple[str, ...]] = ()
    leader_categories: ClassVar[tuple[LeaderCategory, ...]] = ()
    allows_draws: ClassVar[bool] = False
    has_suspensions: ClassVar[bool] = False
    # What home_score/away_score count, so the client can label them.
    score_unit: ClassVar[Literal["goals", "points", "sets"]]

    # ------------------------------------------------------------ settings

    def parse_settings(self, raw: dict[str, Any]) -> SettingsBase:
        try:
            return self.settings_model.model_validate(raw)
        except ValidationError as exc:
            details = [
                {"field": "settings." + ".".join(str(p) for p in err["loc"]), "message": err["msg"]}
                for err in exc.errors()
            ]
            raise ValidationFailed("Invalid league settings", code="invalid_settings", details=details) from exc

    def default_settings(self) -> dict[str, Any]:
        return self.settings_model().model_dump()

    # ------------------------------------------------------------ results

    @abstractmethod
    def evaluate(self, settings: SettingsBase, result: ResultIn, ctx: MatchContext) -> Outcome:
        """Validate a submitted result and normalize it. Raise ValidationFailed on anything inconsistent."""

    @abstractmethod
    def walkover(self, settings: SettingsBase, winner: Side) -> Outcome:
        """The result awarded when one team does not show up."""

    # ------------------------------------------------------------ standings

    @abstractmethod
    def match_points(self, settings: SettingsBase, result: SideResult) -> int: ...

    def table_extras(self, result: SideResult) -> TableExtras:
        return TableExtras()

    @abstractmethod
    def sort_key(self, row: TableRow) -> tuple[Any, ...]:
        """Ascending sort key; use negatives for "more is better"."""

    # ------------------------------------------------------------ shared validation helpers

    def _check_stats(self, result: ResultIn, ctx: MatchContext) -> list[StatRecord]:
        if not self.stat_keys:
            if result.player_stats:
                raise invalid("Player statistics are not recorded in this sport", "player_stats")
            return []
        seen: set[uuid.UUID] = set()
        records = []
        for line in result.player_stats:
            side = ctx.side_of_player(line.player_id)
            if side is None:
                raise invalid("A player in the statistics is not in either team", "player_stats")
            if line.player_id in seen:
                raise invalid("A player appears twice in the statistics", "player_stats")
            seen.add(line.player_id)
            unknown = set(line.stats) - set(self.stat_keys)
            if unknown:
                raise invalid(f"Unknown statistic: {sorted(unknown)[0]}", "player_stats")
            stats = {key: value for key, value in line.stats.items() if value}
            records.append(StatRecord(player_id=line.player_id, team_id=ctx.team_of(side), stats=stats))
        return records


def invalid(message: str, field_name: str | None = None) -> ValidationFailed:
    details = [{"field": field_name, "message": message}] if field_name else None
    return ValidationFailed(message, code="invalid_result", details=details)


def pairs(items: list[ScorePair] | None) -> list[tuple[int, int]]:
    return [(p.home, p.away) for p in items or []]


def forbid(result: ResultIn, *names: str) -> None:
    """Reject parts of the result body that do not belong to this sport."""
    for name in names:
        value = getattr(result, name)
        if value not in (None, []):
            raise invalid(f"'{name}' is not used in this sport", name)


def stat_total(records: list[StatRecord], team_id: uuid.UUID, key: str) -> int:
    return sum(r.stats.get(key, 0) for r in records if r.team_id == team_id)
