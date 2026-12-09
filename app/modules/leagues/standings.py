"""League tables: accumulate completed matches into ranked rows, using the sport's points and tie-breakers."""

import uuid
from collections.abc import Iterable, Sequence
from datetime import UTC, datetime

from app.modules.leagues.models import Match, MatchStage, MatchStatus, Team
from app.modules.leagues.rules.base import SettingsBase, SideResult, SportRules, TableRow
from app.modules.leagues.schemas import Side

FORM_LENGTH = 5
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


def chronological(matches: Iterable[Match]) -> list[Match]:
    """Played order: kick-off time when known, then stage and round."""
    stage_order = {MatchStage.LEAGUE: 0, MatchStage.GROUP: 0, MatchStage.KNOCKOUT: 1}
    return sorted(
        matches,
        key=lambda m: (
            stage_order[m.stage],
            m.round,
            m.scheduled_at or m.completed_at or _EPOCH,
            m.bracket_index or 0,
        ),
    )


def is_played(match: Match) -> bool:
    return (
        match.status is MatchStatus.COMPLETED
        and match.home_team_id is not None
        and match.away_team_id is not None
        and match.home_score is not None
        and match.away_score is not None
    )


def side_result(match: Match, side: Side) -> SideResult:
    assert match.home_score is not None and match.away_score is not None
    home = side is Side.HOME
    return SideResult(
        scored=match.home_score if home else match.away_score,
        conceded=match.away_score if home else match.home_score,
        detail=match.detail or {},
        side=side,
    )


def build_table(
    rules: SportRules, settings: SettingsBase, teams: Sequence[Team], matches: Iterable[Match]
) -> list[TableRow]:
    """Ranked rows for `teams`, counting only table matches (league or group stage) between them."""
    rows = {team.id: TableRow(team_id=team.id, name=team.name) for team in teams}
    for match in chronological(matches):
        if match.stage is MatchStage.KNOCKOUT or not is_played(match):
            continue
        assert match.home_team_id is not None and match.away_team_id is not None
        for side, team_id in ((Side.HOME, match.home_team_id), (Side.AWAY, match.away_team_id)):
            row = rows.get(team_id)
            if row is None:
                continue
            result = side_result(match, side)
            outcome = result.outcome
            row.played += 1
            row.won += outcome == "W"
            row.drawn += outcome == "D"
            row.lost += outcome == "L"
            row.scored += result.scored
            row.conceded += result.conceded
            row.points += rules.match_points(settings, result)
            extras = rules.table_extras(result)
            row.extras.sets_won += extras.sets_won
            row.extras.sets_lost += extras.sets_lost
            row.extras.games_won += extras.games_won
            row.extras.games_lost += extras.games_lost
            row.extras.rallies_won += extras.rallies_won
            row.extras.rallies_lost += extras.rallies_lost
            row.form = [*row.form, outcome][-FORM_LENGTH:]
    return sorted(rows.values(), key=rules.sort_key)


def team_form(team_id: uuid.UUID, matches: Iterable[Match]) -> list[str]:
    """Last results of a team in every stage (knockout too), oldest first."""
    form: list[str] = []
    for match in chronological(matches):
        if not is_played(match) or team_id not in (match.home_team_id, match.away_team_id):
            continue
        side = Side.HOME if match.home_team_id == team_id else Side.AWAY
        form.append(side_result(match, side).outcome)
    return form[-FORM_LENGTH:]
