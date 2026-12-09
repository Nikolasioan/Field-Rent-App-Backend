"""Loading leagues and their parts with the right permissions.

Anyone may read a league (private leagues are unlisted, not secret: they open by link). Only its
organizer may change it; for anyone else every write answers 404, so ids cannot be probed.
"""

import uuid
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.errors import NotFound
from app.modules.leagues.models import League, Match, Player, Team
from app.modules.leagues.rules import SportRules, get_rules
from app.modules.leagues.rules.base import SettingsBase
from app.modules.users.models import User, UserRole


def is_organizer(league: League, user: User | None) -> bool:
    return user is not None and (league.organizer_id == user.id or user.role is UserRole.ADMIN)


@dataclass
class LeagueContext:
    """A league with everything needed to compute tables and statistics."""

    league: League
    teams: list[Team]
    matches: list[Match]
    rules: SportRules
    settings: SettingsBase

    @property
    def team_map(self) -> dict[uuid.UUID, Team]:
        return {team.id: team for team in self.teams}

    @property
    def player_team(self) -> dict[uuid.UUID, uuid.UUID]:
        return {player.id: team.id for team in self.teams for player in team.players}

    @property
    def player_map(self) -> dict[uuid.UUID, Player]:
        return {player.id: player for team in self.teams for player in team.players}


async def get_league(session: AsyncSession, league_id: uuid.UUID, *, for_update: bool = False) -> League:
    stmt = select(League).where(League.id == league_id)
    if for_update:
        stmt = stmt.with_for_update()
    league = await session.scalar(stmt)
    if league is None:
        raise NotFound("League not found")
    return league


async def get_organized_league(
    session: AsyncSession, league_id: uuid.UUID, user: User, *, for_update: bool = True
) -> League:
    """The league, locked for the rest of the transaction so concurrent edits are serialized."""
    league = await get_league(session, league_id, for_update=for_update)
    if not is_organizer(league, user):
        raise NotFound("League not found")
    return league


async def load_context(session: AsyncSession, league: League) -> LeagueContext:
    teams = list(
        (
            await session.scalars(
                select(Team)
                .where(Team.league_id == league.id)
                .options(selectinload(Team.players))
                .order_by(Team.seed, Team.name)
            )
        ).all()
    )
    matches = list(
        (
            await session.scalars(
                select(Match)
                .where(Match.league_id == league.id)
                .options(selectinload(Match.events), selectinload(Match.player_stats))
            )
        ).all()
    )
    rules = get_rules(league.sport)
    return LeagueContext(league, teams, matches, rules, rules.parse_settings(league.settings))


async def get_organized_team(session: AsyncSession, team_id: uuid.UUID, user: User) -> tuple[League, Team]:
    team = await session.scalar(select(Team).where(Team.id == team_id))
    if team is None:
        raise NotFound("Team not found")
    league = await get_league(session, team.league_id, for_update=True)
    if not is_organizer(league, user):
        raise NotFound("Team not found")
    return league, team


async def get_organized_player(session: AsyncSession, player_id: uuid.UUID, user: User) -> tuple[League, Player]:
    player = await session.scalar(select(Player).where(Player.id == player_id))
    if player is None:
        raise NotFound("Player not found")
    team = await session.get(Team, player.team_id)
    assert team is not None
    league = await get_league(session, team.league_id, for_update=True)
    if not is_organizer(league, user):
        raise NotFound("Player not found")
    return league, player


async def get_organized_match(session: AsyncSession, match_id: uuid.UUID, user: User) -> tuple[League, Match]:
    match = await session.scalar(select(Match).where(Match.id == match_id))
    if match is None:
        raise NotFound("Match not found")
    league = await get_league(session, match.league_id, for_update=True)
    if not is_organizer(league, user):
        raise NotFound("Match not found")
    return league, match
