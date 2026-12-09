"""Volleyball: best of five (or three) sets, rally scoring, FIVB table points."""

from typing import Any, ClassVar, Literal

from pydantic import Field

from app.modules.fields.models import Sport
from app.modules.leagues.rules.base import (
    LeaderCategory,
    MatchContext,
    Outcome,
    SettingsBase,
    SideResult,
    SportRules,
    TableExtras,
    TableRow,
    forbid,
    invalid,
    pairs,
    ratio,
    stat_total,
)
from app.modules.leagues.schemas import ResultIn, Side


class VolleyballSettings(SettingsBase):
    best_of: Literal[3, 5] = 5
    set_points: int = Field(25, ge=15, le=30)
    deciding_set_points: int = Field(15, ge=10, le=30)


def valid_set(winner: int, loser: int, target: int) -> bool:
    """A set goes to `target` with a two-point lead; past it, the lead is exactly two."""
    if winner < target or winner - loser < 2:
        return False
    return winner == target or winner - loser == 2


class VolleyballRules(SportRules):
    sport = Sport.VOLLEYBALL
    settings_model = VolleyballSettings
    scoring_keys = frozenset({"best_of", "set_points", "deciding_set_points"})
    stat_keys = ("points", "aces", "blocks")
    score_unit = "sets"
    leader_categories: ClassVar[tuple[LeaderCategory, ...]] = (
        LeaderCategory("points", per_game=True),
        LeaderCategory("aces", per_game=True),
        LeaderCategory("blocks", per_game=True),
    )

    def evaluate(self, settings: SettingsBase, result: ResultIn, ctx: MatchContext) -> Outcome:
        assert isinstance(settings, VolleyballSettings)
        forbid(result, "periods", "penalties", "events", "home_score", "away_score")
        sets = pairs(result.sets)
        to_win = settings.best_of // 2 + 1
        won = {Side.HOME: 0, Side.AWAY: 0}
        for index, (h, a) in enumerate(sets, start=1):
            if max(won.values()) == to_win:
                raise invalid("The match was already decided before this set", "sets")
            target = settings.deciding_set_points if index == settings.best_of else settings.set_points
            if not valid_set(max(h, a), min(h, a), target):
                raise invalid(f"Set {index} ({h}-{a}) is not valid: play to {target} with a two-point lead", "sets")
            won[Side.HOME if h > a else Side.AWAY] += 1
        if max(won.values()) != to_win:
            raise invalid(f"Enter every set until a team wins {to_win}", "sets")

        stats = self._check_stats(result, ctx)
        for record in stats:
            if record.stats.get("aces", 0) + record.stats.get("blocks", 0) > record.stats.get("points", 0):
                raise invalid("A player's aces and blocks are part of their points", "player_stats")
        rallies_home = sum(h for h, _ in sets)
        rallies_away = sum(a for _, a in sets)
        if (
            stat_total(stats, ctx.home_team_id, "points") > rallies_home
            or stat_total(stats, ctx.away_team_id, "points") > rallies_away
        ):
            raise invalid("Players' points add up to more than the team won", "player_stats")

        home, away = won[Side.HOME], won[Side.AWAY]
        return Outcome(
            home_score=home,
            away_score=away,
            winner=Side.HOME if home > away else Side.AWAY,
            detail={"sets": [list(s) for s in sets]},
            stats=stats,
        )

    def walkover(self, settings: SettingsBase, winner: Side) -> Outcome:
        assert isinstance(settings, VolleyballSettings)
        to_win = settings.best_of // 2 + 1
        one = [settings.set_points, 0] if winner is Side.HOME else [0, settings.set_points]
        home, away = (to_win, 0) if winner is Side.HOME else (0, to_win)
        return Outcome(
            home_score=home,
            away_score=away,
            winner=winner,
            detail={"walkover": winner.value, "sets": [list(one) for _ in range(to_win)]},
        )

    def match_points(self, settings: SettingsBase, result: SideResult) -> int:
        # FIBA/CEV: a clear win (3-0, 3-1 or 2-0) is worth 3, a deciding-set win 2 and a deciding-set loss 1.
        assert isinstance(settings, VolleyballSettings)
        decided_in_last_set = result.scored + result.conceded == settings.best_of
        if result.outcome == "W":
            return 2 if decided_in_last_set else 3
        return 1 if decided_in_last_set and not result.walkover_loss else 0

    def table_extras(self, result: SideResult) -> TableExtras:
        index = 0 if result.side is Side.HOME else 1
        sets: list[list[int]] = result.detail.get("sets", [])
        return TableExtras(
            sets_won=result.scored,
            sets_lost=result.conceded,
            rallies_won=sum(s[index] for s in sets),
            rallies_lost=sum(s[1 - index] for s in sets),
        )

    def sort_key(self, row: TableRow) -> tuple[Any, ...]:
        x = row.extras
        return (
            -row.points,
            -row.won,
            -ratio(x.sets_won, x.sets_lost),
            -ratio(x.rallies_won, x.rallies_lost),
            row.name.casefold(),
        )
