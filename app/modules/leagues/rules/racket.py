"""Tennis and padel: sets of games with tie-breaks, optional super tie-break instead of the final set."""

from typing import Any, Literal

from pydantic import Field

from app.modules.fields.models import Sport
from app.modules.leagues.rules.base import (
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
)
from app.modules.leagues.schemas import ResultIn, Side


class RacketSettings(SettingsBase):
    sets_to_win: Literal[1, 2, 3] = 2  # 2 = best of three
    games_per_set: Literal[4, 6] = 6  # 4 for short-set (Fast4-style) leagues
    final_set: Literal["normal", "super_tiebreak"] = "normal"  # super tie-break: first to 10, two clear
    points_win: int = Field(1, ge=0, le=10)
    points_loss: int = Field(0, ge=0, le=10)


def valid_set(winner: int, loser: int, games: int) -> bool:
    """6-0…6-4, 7-5 or 7-6 (tie-break) for six-game sets; 4-0…4-2, 5-3, 5-4 for four."""
    if winner == games:
        return loser <= games - 2
    return winner == games + 1 and loser in (games - 1, games)


def valid_super_tiebreak(winner: int, loser: int) -> bool:
    if winner < 10 or winner - loser < 2:
        return False
    return winner == 10 or winner - loser == 2


class RacketRules(SportRules):
    """Shared by tennis and padel; subclasses only set the sport."""

    settings_model = RacketSettings
    scoring_keys = frozenset({"sets_to_win", "games_per_set", "final_set"})
    score_unit = "sets"

    def evaluate(self, settings: SettingsBase, result: ResultIn, ctx: MatchContext) -> Outcome:
        assert isinstance(settings, RacketSettings)
        forbid(result, "periods", "penalties", "events", "home_score", "away_score", "player_stats")
        sets = pairs(result.sets)
        to_win = settings.sets_to_win
        won = {Side.HOME: 0, Side.AWAY: 0}
        super_tiebreak = False
        for index, (h, a) in enumerate(sets, start=1):
            if max(won.values()) == to_win:
                raise invalid("The match was already decided before this set", "sets")
            deciding = won[Side.HOME] == won[Side.AWAY] == to_win - 1 and to_win > 1
            if deciding and settings.final_set == "super_tiebreak":
                super_tiebreak = True
                if not valid_super_tiebreak(max(h, a), min(h, a)):
                    raise invalid(f"Super tie-break ({h}-{a}) goes to 10 with a two-point lead", "sets")
            elif not valid_set(max(h, a), min(h, a), settings.games_per_set):
                raise invalid(f"Set {index} ({h}-{a}) is not a valid set score", "sets")
            won[Side.HOME if h > a else Side.AWAY] += 1
        if max(won.values()) != to_win:
            raise invalid(f"Enter every set until a side wins {to_win}", "sets")

        home, away = won[Side.HOME], won[Side.AWAY]
        detail: dict[str, Any] = {"sets": [list(s) for s in sets]}
        if super_tiebreak:
            detail["super_tiebreak"] = True
        return Outcome(home_score=home, away_score=away, winner=Side.HOME if home > away else Side.AWAY, detail=detail)

    def walkover(self, settings: SettingsBase, winner: Side) -> Outcome:
        assert isinstance(settings, RacketSettings)
        one = [settings.games_per_set, 0] if winner is Side.HOME else [0, settings.games_per_set]
        to_win = settings.sets_to_win
        home, away = (to_win, 0) if winner is Side.HOME else (0, to_win)
        return Outcome(
            home_score=home,
            away_score=away,
            winner=winner,
            detail={"walkover": winner.value, "sets": [list(one) for _ in range(to_win)]},
        )

    def match_points(self, settings: SettingsBase, result: SideResult) -> int:
        assert isinstance(settings, RacketSettings)
        return settings.points_win if result.outcome == "W" else settings.points_loss

    def table_extras(self, result: SideResult) -> TableExtras:
        index = 0 if result.side is Side.HOME else 1
        sets: list[list[int]] = result.detail.get("sets", [])
        if result.detail.get("super_tiebreak") and sets:
            # A super tie-break counts as one game for its winner (ITF convention).
            last = sets[-1]
            won_last = last[index] > last[1 - index]
            sets = [*sets[:-1], [1, 0] if (won_last == (index == 0)) else [0, 1]]
        return TableExtras(
            sets_won=result.scored,
            sets_lost=result.conceded,
            games_won=sum(s[index] for s in sets),
            games_lost=sum(s[1 - index] for s in sets),
        )

    def sort_key(self, row: TableRow) -> tuple[Any, ...]:
        x = row.extras
        return (
            -row.points,
            -row.won,
            -(x.sets_won - x.sets_lost),
            -(x.games_won - x.games_lost),
            row.name.casefold(),
        )


class TennisRules(RacketRules):
    sport = Sport.TENNIS


class PadelRules(RacketRules):
    sport = Sport.PADEL
