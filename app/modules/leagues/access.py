"""Loading leagues and their parts with the right permissions.

- Public leagues can be read by anyone. Private leagues only by their organizer and members; for
  everyone else they do not exist (404), so ids cannot be probed.
- Only the organizer may change a league. A member who manages a team may keep its players up to
  date. Every other write answers 404 as well.
"""

import uuid
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.errors import NotFound
from app.modules.leagues.models import League, LeagueMember, Match, Player, Team
from app.modules.leagues.rules import SportRules, get_rules
from app.modules.leagues.rules.base import SettingsBase
from app.modules.users.models import User, UserRole


def is_organizer(league: League, user: User | None) -> bool:
    return user is not None and (league.organizer_id == user.id or user.role is UserRole.ADMIN)


async def is_member(session: AsyncSession, league_id: uuid.UUID, user: User | None) -> bool:
    if user is None:
        return False
    found = await session.scalar(
        select(LeagueMember.user_id).where(LeagueMember.league_id == league_id, LeagueMember.user_id == user.id)
    )
    return found is not None


async def can_view(session: AsyncSession, league: League, user: User | None) -> bool:
    return league.is_public or is_organizer(league, user) or await is_member(session, league.id, user)


def manages(team: Team, user: User | None) -> bool:
    return user is not None and team.manager_id == user.id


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


async def get_visible_league(
    session: AsyncSession, league_id: uuid.UUID, user: User | None, *, for_update: bool = False
) -> League:
    """The league if this person may read it; a private league is 'not found' for outsiders."""
    league = await get_league(session, league_id, for_update=for_update)
    if not await can_view(session, league, user):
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


async def get_roster_team(session: AsyncSession, team_id: uuid.UUID, user: User) -> tuple[League, Team]:
    """A team whose players this person may change: the organizer's, or the one they manage."""
    team = await session.scalar(select(Team).where(Team.id == team_id))
    if team is None:
        raise NotFound("Team not found")
    league = await get_league(session, team.league_id, for_update=True)
    if not (is_organizer(league, user) or manages(team, user)):
        raise NotFound("Team not found")
    return league, team


async def get_roster_player(session: AsyncSession, player_id: uuid.UUID, user: User) -> tuple[League, Player]:
    player = await session.scalar(select(Player).where(Player.id == player_id))
    if player is None:
        raise NotFound("Player not found")
    team = await session.get(Team, player.team_id)
    assert team is not None
    league = await get_league(session, team.league_id, for_update=True)
    if not (is_organizer(league, user) or manages(team, user)):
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
