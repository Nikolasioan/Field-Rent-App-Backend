"""Basketball: quarters (or halves) plus overtimes, box scores, no draws."""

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
    TableRow,
    forbid,
    invalid,
    pairs,
    stat_total,
)
from app.modules.leagues.schemas import ResultIn, Side


class BasketballSettings(SettingsBase):
    periods: Literal[2, 4] = 4  # four quarters (FIBA/NBA) or two halves
    foul_limit: Literal[5, 6] = 5  # personal fouls before fouling out: FIBA 5, NBA 6
    # FIBA standings: 2 for a win, 1 for a loss, 0 for a forfeit.
    points_win: int = Field(2, ge=0, le=10)
    points_loss: int = Field(1, ge=0, le=10)
    points_forfeit: int = Field(0, ge=0, le=10)


class BasketballRules(SportRules):
    sport = Sport.BASKETBALL
    settings_model = BasketballSettings
    scoring_keys = frozenset({"periods", "foul_limit"})
    stat_keys = ("points", "rebounds", "assists", "steals", "blocks", "fouls")
    score_unit = "points"
    leader_categories: ClassVar[tuple[LeaderCategory, ...]] = (
        LeaderCategory("points", per_game=True),
        LeaderCategory("rebounds", per_game=True),
        LeaderCategory("assists", per_game=True),
        LeaderCategory("steals", per_game=True),
        LeaderCategory("blocks", per_game=True),
    )

    def evaluate(self, settings: SettingsBase, result: ResultIn, ctx: MatchContext) -> Outcome:
        assert isinstance(settings, BasketballSettings)
        forbid(result, "sets", "penalties", "events", "home_score", "away_score")
        periods = pairs(result.periods)
        regulation = settings.periods
        if len(periods) < regulation:
            raise invalid(f"Enter the score of all {regulation} periods", "periods")
        if any(h > 200 or a > 200 for h, a in periods):
            raise invalid("A period score is not realistic", "periods")
        home = away = 0
        for index, (h, a) in enumerate(periods):
            if index >= regulation and home != away:
                raise invalid("Overtime is only played when the score is tied", "periods")
            home, away = home + h, away + a
        if home == away:
            raise invalid("Basketball games cannot end in a tie; add an overtime period", "periods")

        stats = self._check_stats(result, ctx)
        for record in stats:
            if record.stats.get("fouls", 0) > settings.foul_limit:
                raise invalid(f"A player cannot commit more than {settings.foul_limit} fouls", "player_stats")
        if stat_total(stats, ctx.home_team_id, "points") > home or stat_total(stats, ctx.away_team_id, "points") > away:
            raise invalid("Players' points add up to more than the team's score", "player_stats")

        return Outcome(
            home_score=home,
            away_score=away,
            winner=Side.HOME if home > away else Side.AWAY,
            detail={"periods": [list(p) for p in periods], "regulation_periods": regulation},
            stats=stats,
        )

    def walkover(self, settings: SettingsBase, winner: Side) -> Outcome:
        # FIBA: a forfeited game is awarded 20-0.
        home, away = (20, 0) if winner is Side.HOME else (0, 20)
        return Outcome(home_score=home, away_score=away, winner=winner, detail={"walkover": winner.value})

    def match_points(self, settings: SettingsBase, result: SideResult) -> int:
        assert isinstance(settings, BasketballSettings)
        if result.outcome == "W":
            return settings.points_win
        return settings.points_forfeit if result.walkover_loss else settings.points_loss

    def sort_key(self, row: TableRow) -> tuple[Any, ...]:
        return (-row.points, -row.won, -row.diff, -row.scored, row.name.casefold())
