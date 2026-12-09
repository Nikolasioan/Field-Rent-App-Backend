"""ORM objects to response bodies."""

import uuid
from collections.abc import Iterable

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.fields.models import Field
from app.modules.leagues.models import LeagueFormat, Match, Team
from app.modules.leagues.schemas import LeagueStatus, MatchOut, TeamBrief, TeamOut


def team_brief(team: Team) -> TeamBrief:
    return TeamBrief(id=team.id, name=team.name, short_name=team.short_name, color=team.color)


def team_out(team: Team, *, organizer: bool, player_count: int | None = None) -> TeamOut:
    return TeamOut(
        id=team.id,
        name=team.name,
        short_name=team.short_name,
        color=team.color,
        seed=team.seed,
        group_label=team.group_label,
        captain_name=team.captain_name,
        # A captain's phone is for the organizer, never for the public.
        contact_phone=team.contact_phone if organizer else None,
        player_count=len(team.players) if player_count is None else player_count,
    )


async def field_names(session: AsyncSession, matches: Iterable[Match]) -> dict[uuid.UUID, str]:
    ids = {m.field_id for m in matches if m.field_id is not None}
    if not ids:
        return {}
    rows = (await session.execute(select(Field.id, Field.name).where(Field.id.in_(ids)))).all()
    return {row.id: row.name for row in rows}


def match_out(match: Match, teams: dict[uuid.UUID, Team], fields: dict[uuid.UUID, str]) -> MatchOut:
    home = teams.get(match.home_team_id) if match.home_team_id else None
    away = teams.get(match.away_team_id) if match.away_team_id else None
    return MatchOut(
        id=match.id,
        league_id=match.league_id,
        stage=match.stage,
        round=match.round,
        group_label=match.group_label,
        bracket_index=match.bracket_index,
        next_match_id=match.next_match_id,
        home_team=team_brief(home) if home else None,
        away_team=team_brief(away) if away else None,
        scheduled_at=match.scheduled_at,
        field_id=match.field_id,
        field_name=fields.get(match.field_id) if match.field_id else None,
        location=match.location,
        status=match.status,
        home_score=match.home_score,
        away_score=match.away_score,
        winner_team_id=match.winner_team_id,
        detail=match.detail or {},
    )


def league_status(fmt: LeagueFormat, matches: int, done: int, knockout: int) -> LeagueStatus:
    if matches == 0:
        return LeagueStatus.DRAFT
    if fmt is LeagueFormat.GROUPS_KNOCKOUT and knockout == 0:
        return LeagueStatus.ACTIVE  # the bracket is still to come
    return LeagueStatus.FINISHED if done == matches else LeagueStatus.ACTIVE
