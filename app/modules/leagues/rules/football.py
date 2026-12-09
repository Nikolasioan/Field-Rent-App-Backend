"""Football (5x5, 7x7, 11x11): goals, cards, penalty shoot-outs and suspensions."""

import uuid
from collections import Counter
from typing import Any, ClassVar

from pydantic import Field

from app.modules.fields.models import Sport
from app.modules.leagues.models import EventType
from app.modules.leagues.rules.base import (
    EventRecord,
    LeaderCategory,
    MatchContext,
    Outcome,
    SettingsBase,
    SideResult,
    SportRules,
    TableRow,
    forbid,
    invalid,
)
from app.modules.leagues.schemas import ResultIn, Side

SCORING = (EventType.GOAL, EventType.PENALTY_GOAL)


class FootballSettings(SettingsBase):
    points_win: int = Field(3, ge=0, le=10)
    points_draw: int = Field(1, ge=0, le=10)
    points_loss: int = Field(0, ge=0, le=10)
    # Every N yellow cards a player misses the next match (0 turns it off).
    yellow_cards_for_suspension: int = Field(5, ge=0, le=20)
    # Matches missed after a red card (straight or two yellows).
    red_card_suspension_matches: int = Field(1, ge=0, le=10)


class FootballRules(SportRules):
    sport = Sport.FOOTBALL
    settings_model = FootballSettings
    allows_draws = True
    has_suspensions = True
    score_unit = "goals"
    leader_categories: ClassVar[tuple[LeaderCategory, ...]] = (
        LeaderCategory("goals"),
        LeaderCategory("assists"),
        LeaderCategory("yellow_cards"),
        LeaderCategory("red_cards"),
    )

    def evaluate(self, settings: SettingsBase, result: ResultIn, ctx: MatchContext) -> Outcome:
        forbid(result, "periods", "sets", "player_stats")
        if result.home_score is None or result.away_score is None:
            raise invalid("Enter the score of both teams", "home_score")
        home, away = result.home_score, result.away_score
        events = [self._event(event_in, ctx) for event_in in result.events]
        self._check_goals(events, ctx, home, away)
        self._check_cards(events)

        detail: dict[str, Any] = {}
        winner: Side | None = Side.HOME if home > away else Side.AWAY if away > home else None
        if result.penalties is not None:
            if not ctx.knockout or home != away:
                raise invalid("A penalty shoot-out is only played after a drawn knockout match", "penalties")
            pens = result.penalties
            if pens.home == pens.away:
                raise invalid("A penalty shoot-out cannot end level", "penalties")
            if max(pens.home, pens.away) > 50:
                raise invalid("Penalty shoot-out score is not realistic", "penalties")
            detail["penalties"] = {"home": pens.home, "away": pens.away}
            winner = Side.HOME if pens.home > pens.away else Side.AWAY
            detail["winner"] = winner.value
        elif ctx.knockout and winner is None:
            raise invalid("A drawn knockout match needs the penalty shoot-out score", "penalties")
        return Outcome(home_score=home, away_score=away, winner=winner, detail=detail, events=events)

    def walkover(self, settings: SettingsBase, winner: Side) -> Outcome:
        home, away = (3, 0) if winner is Side.HOME else (0, 3)
        return Outcome(home_score=home, away_score=away, winner=winner, detail={"walkover": winner.value})

    def match_points(self, settings: SettingsBase, result: SideResult) -> int:
        assert isinstance(settings, FootballSettings)
        if result.detail.get("winner") is not None:
            # Knockout matches never reach the table; keep the shoot-out out of league points anyway.
            return settings.points_draw
        outcome = result.outcome
        if outcome == "W":
            return settings.points_win
        if outcome == "D":
            return settings.points_draw
        return settings.points_loss

    def sort_key(self, row: TableRow) -> tuple[Any, ...]:
        return (-row.points, -row.diff, -row.scored, -row.won, row.name.casefold())

    # ------------------------------------------------------------ validation

    @staticmethod
    def _event(event_in: Any, ctx: MatchContext) -> EventRecord:
        side = ctx.side_of_team(event_in.team_id)
        if side is None:
            raise invalid("An event belongs to a team that is not playing", "events")
        players = ctx.players_of(side)
        if event_in.player_id is not None and event_in.player_id not in players:
            raise invalid("An event's player is not in that team", "events")
        if event_in.type in (EventType.YELLOW_CARD, EventType.RED_CARD) and event_in.player_id is None:
            raise invalid("Choose the player who was booked", "events")
        if event_in.assist_player_id is not None:
            if event_in.type is not EventType.GOAL:
                raise invalid("Only goals from open play can have an assist", "events")
            if event_in.assist_player_id not in players:
                raise invalid("The assisting player must be a teammate", "events")
            if event_in.assist_player_id == event_in.player_id:
                raise invalid("A player cannot assist their own goal", "events")
        return EventRecord(
            type=event_in.type,
            team_id=event_in.team_id,
            player_id=event_in.player_id,
            assist_player_id=event_in.assist_player_id,
            minute=event_in.minute,
        )

    @staticmethod
    def _check_goals(events: list[EventRecord], ctx: MatchContext, home: int, away: int) -> None:
        goals = {Side.HOME: 0, Side.AWAY: 0}
        for event in events:
            side = ctx.side_of_team(event.team_id)
            assert side is not None
            if event.type in SCORING:
                goals[side] += 1
            elif event.type is EventType.OWN_GOAL:
                goals[side.other] += 1
        # Scorers may be left out (unknown), but never more goals than the score.
        if goals[Side.HOME] > home or goals[Side.AWAY] > away:
            raise invalid("There are more goals in the events than in the score", "events")

    @staticmethod
    def _check_cards(events: list[EventRecord]) -> None:
        yellows: Counter[uuid.UUID] = Counter()
        reds: Counter[uuid.UUID] = Counter()
        for event in events:
            if event.player_id is None:
                continue
            if event.type is EventType.YELLOW_CARD:
                yellows[event.player_id] += 1
            elif event.type is EventType.RED_CARD:
                reds[event.player_id] += 1
        for player_id in yellows | reds:
            if yellows[player_id] > 2 or reds[player_id] > 1:
                raise invalid("A player can get at most two yellow cards and one red card", "events")
            if yellows[player_id] == 2 and reds[player_id]:
                raise invalid("Two yellow cards already send a player off; remove the red card", "events")
