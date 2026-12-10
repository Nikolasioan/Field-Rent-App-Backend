"""Following leagues and teams, to get their fixtures, changes and results as notifications."""

import uuid

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import Conflict, NotFound
from app.modules.leagues.access import can_view, get_visible_league
from app.modules.leagues.models import League, LeagueFollow, Team, TeamFollow
from app.modules.users.models import User

MAX_FOLLOWS = 200  # leagues and teams together, per person


async def _check_room(session: AsyncSession, user: User) -> None:
    leagues = await session.scalar(select(func.count()).where(LeagueFollow.user_id == user.id)) or 0
    teams = await session.scalar(select(func.count()).where(TeamFollow.user_id == user.id)) or 0
    if leagues + teams >= MAX_FOLLOWS:
        raise Conflict(f"You can follow up to {MAX_FOLLOWS} leagues and teams", code="follow_limit")


async def follow_league(session: AsyncSession, league_id: uuid.UUID, user: User) -> None:
    await get_visible_league(session, league_id, user)
    await _check_room(session, user)
    await session.execute(insert(LeagueFollow).values(user_id=user.id, league_id=league_id).on_conflict_do_nothing())


async def unfollow_league(session: AsyncSession, league_id: uuid.UUID, user: User) -> None:
    await session.execute(
        delete(LeagueFollow).where(LeagueFollow.user_id == user.id, LeagueFollow.league_id == league_id)
    )


async def follow_team(session: AsyncSession, team_id: uuid.UUID, user: User) -> None:
    team = await session.get(Team, team_id)
    league = await session.get(League, team.league_id) if team is not None else None
    if league is None or not await can_view(session, league, user):
        raise NotFound("Team not found")
    await _check_room(session, user)
    await session.execute(insert(TeamFollow).values(user_id=user.id, team_id=team_id).on_conflict_do_nothing())


async def unfollow_team(session: AsyncSession, team_id: uuid.UUID, user: User) -> None:
    await session.execute(delete(TeamFollow).where(TeamFollow.user_id == user.id, TeamFollow.team_id == team_id))


async def follows_league(session: AsyncSession, league_id: uuid.UUID, user: User | None) -> bool:
    if user is None:
        return False
    found = await session.scalar(
        select(LeagueFollow.user_id).where(LeagueFollow.user_id == user.id, LeagueFollow.league_id == league_id)
    )
    return found is not None


async def follows_team(session: AsyncSession, team_id: uuid.UUID, user: User | None) -> bool:
    if user is None:
        return False
    found = await session.scalar(
        select(TeamFollow.user_id).where(TeamFollow.user_id == user.id, TeamFollow.team_id == team_id)
    )
    return found is not None


async def unfollow_everything_in(session: AsyncSession, league_id: uuid.UUID, user_id: uuid.UUID) -> None:
    """Someone leaving a private league stops hearing about it and its teams."""
    await session.execute(
        delete(LeagueFollow).where(LeagueFollow.user_id == user_id, LeagueFollow.league_id == league_id)
    )
    await session.execute(
        delete(TeamFollow).where(
            TeamFollow.user_id == user_id,
            TeamFollow.team_id.in_(select(Team.id).where(Team.league_id == league_id)),
        )
    )


async def follow_quietly(
    session: AsyncSession, user_id: uuid.UUID, *, league_id: uuid.UUID | None = None, team_id: uuid.UUID | None = None
) -> None:
    """Follow on someone's behalf when they join, unless they already reached the follow limit."""
    leagues = await session.scalar(select(func.count()).where(LeagueFollow.user_id == user_id)) or 0
    teams = await session.scalar(select(func.count()).where(TeamFollow.user_id == user_id)) or 0
    if leagues + teams >= MAX_FOLLOWS:
        return
    if league_id is not None:
        await session.execute(
            insert(LeagueFollow).values(user_id=user_id, league_id=league_id).on_conflict_do_nothing()
        )
    if team_id is not None:
        await session.execute(insert(TeamFollow).values(user_id=user_id, team_id=team_id).on_conflict_do_nothing())
