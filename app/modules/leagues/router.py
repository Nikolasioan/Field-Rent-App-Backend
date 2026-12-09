"""Leagues API. Reads are public; every write is limited to the league's organizer (404 for anyone else)."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, status

from app.api.deps import CurrentUser, OptionalUser, Pagination, SessionDep, VerifiedUser
from app.core.rate_limit import RateLimit
from app.core.schemas import Page
from app.modules.fields.models import Sport
from app.modules.leagues import fixtures, follows, service
from app.modules.leagues.schemas import (
    LeagueCreate,
    LeagueOut,
    LeagueStatsOut,
    LeagueSummaryOut,
    LeagueUpdate,
    MatchCreate,
    MatchDetailOut,
    MatchOut,
    MatchUpdate,
    PlayerCreate,
    PlayerOut,
    PlayerUpdate,
    ResultIn,
    ScheduleIn,
    StandingsOut,
    TeamCreate,
    TeamDetailOut,
    TeamOut,
    TeamUpdate,
    WalkoverIn,
)

_write = [Depends(RateLimit("league_write", limit=600, window_seconds=3600))]
_follow = [Depends(RateLimit("league_follow", limit=120, window_seconds=3600))]

leagues_router = APIRouter(prefix="/leagues", tags=["leagues"])
teams_router = APIRouter(prefix="/league-teams", tags=["leagues"])
players_router = APIRouter(prefix="/league-players", tags=["leagues"])
matches_router = APIRouter(prefix="/league-matches", tags=["leagues"])


# ---------------------------------------------------------------- leagues


@leagues_router.get("", response_model=Page[LeagueSummaryOut])
async def list_leagues(
    session: SessionDep,
    user: OptionalUser,
    page: Pagination,
    sport: Sport | None = None,
    q: Annotated[str | None, Query(max_length=100)] = None,
    mine: bool = False,
    company_id: uuid.UUID | None = None,
) -> Page[LeagueSummaryOut]:
    return await service.list_leagues(session, user, page, sport=sport, query=q, mine=mine, company_id=company_id)


@leagues_router.post(
    "",
    response_model=LeagueOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(RateLimit("league_create", limit=10, window_seconds=3600))],
)
async def create_league(data: LeagueCreate, user: VerifiedUser, session: SessionDep) -> LeagueOut:
    return await service.create_league(session, user, data)


@leagues_router.get("/{league_id}", response_model=LeagueOut)
async def get_league(league_id: uuid.UUID, session: SessionDep, user: OptionalUser) -> LeagueOut:
    return await service.league_detail(session, league_id, user)


@leagues_router.patch("/{league_id}", response_model=LeagueOut, dependencies=_write)
async def update_league(league_id: uuid.UUID, data: LeagueUpdate, user: CurrentUser, session: SessionDep) -> LeagueOut:
    return await service.update_league(session, league_id, user, data)


@leagues_router.delete("/{league_id}", status_code=status.HTTP_204_NO_CONTENT, dependencies=_write)
async def delete_league(league_id: uuid.UUID, user: CurrentUser, session: SessionDep) -> None:
    await service.delete_league(session, league_id, user)


@leagues_router.get("/{league_id}/standings", response_model=StandingsOut)
async def standings(league_id: uuid.UUID, session: SessionDep) -> StandingsOut:
    return await service.standings(session, league_id)


@leagues_router.get("/{league_id}/stats", response_model=LeagueStatsOut)
async def league_stats(league_id: uuid.UUID, session: SessionDep) -> LeagueStatsOut:
    return await service.league_stats(session, league_id)


@leagues_router.get("/{league_id}/matches", response_model=list[MatchOut])
async def list_matches(league_id: uuid.UUID, session: SessionDep, team_id: uuid.UUID | None = None) -> list[MatchOut]:
    return await fixtures.list_matches(session, league_id, team_id)


@leagues_router.post("/{league_id}/matches", response_model=MatchOut, status_code=201, dependencies=_write)
async def create_match(league_id: uuid.UUID, data: MatchCreate, user: CurrentUser, session: SessionDep) -> MatchOut:
    return await fixtures.create_match(session, league_id, user, data)


@leagues_router.post("/{league_id}/schedule", response_model=list[MatchOut], dependencies=_write)
async def generate_schedule(
    league_id: uuid.UUID, data: ScheduleIn, user: CurrentUser, session: SessionDep
) -> list[MatchOut]:
    return await fixtures.generate_schedule(session, league_id, user, data)


@leagues_router.post("/{league_id}/knockout", response_model=list[MatchOut], dependencies=_write)
async def start_knockout(
    league_id: uuid.UUID, data: ScheduleIn, user: CurrentUser, session: SessionDep
) -> list[MatchOut]:
    return await fixtures.start_knockout(session, league_id, user, data)


@leagues_router.post("/{league_id}/teams", response_model=TeamOut, status_code=201, dependencies=_write)
async def add_team(league_id: uuid.UUID, data: TeamCreate, user: CurrentUser, session: SessionDep) -> TeamOut:
    return await service.add_team(session, league_id, user, data)


# ---------------------------------------------------------------- teams & players


@teams_router.get("/{team_id}", response_model=TeamDetailOut)
async def get_team(team_id: uuid.UUID, session: SessionDep, user: OptionalUser) -> TeamDetailOut:
    return await service.team_detail(session, team_id, user)


@teams_router.patch("/{team_id}", response_model=TeamOut, dependencies=_write)
async def update_team(team_id: uuid.UUID, data: TeamUpdate, user: CurrentUser, session: SessionDep) -> TeamOut:
    return await service.update_team(session, team_id, user, data)


@teams_router.delete("/{team_id}", status_code=status.HTTP_204_NO_CONTENT, dependencies=_write)
async def delete_team(team_id: uuid.UUID, user: CurrentUser, session: SessionDep) -> None:
    await service.delete_team(session, team_id, user)


@teams_router.post("/{team_id}/players", response_model=PlayerOut, status_code=201, dependencies=_write)
async def add_player(team_id: uuid.UUID, data: PlayerCreate, user: CurrentUser, session: SessionDep) -> PlayerOut:
    return await service.add_player(session, team_id, user, data)


@players_router.patch("/{player_id}", response_model=PlayerOut, dependencies=_write)
async def update_player(player_id: uuid.UUID, data: PlayerUpdate, user: CurrentUser, session: SessionDep) -> PlayerOut:
    return await service.update_player(session, player_id, user, data)


@players_router.delete("/{player_id}", status_code=status.HTTP_204_NO_CONTENT, dependencies=_write)
async def delete_player(player_id: uuid.UUID, user: CurrentUser, session: SessionDep) -> None:
    await service.delete_player(session, player_id, user)


# ---------------------------------------------------------------- matches


@matches_router.get("/{match_id}", response_model=MatchDetailOut)
async def get_match(match_id: uuid.UUID, session: SessionDep, user: OptionalUser) -> MatchDetailOut:
    return await fixtures.match_detail(session, match_id, user)


@matches_router.patch("/{match_id}", response_model=MatchOut, dependencies=_write)
async def update_match(match_id: uuid.UUID, data: MatchUpdate, user: CurrentUser, session: SessionDep) -> MatchOut:
    return await fixtures.update_match(session, match_id, user, data)


@matches_router.delete("/{match_id}", status_code=status.HTTP_204_NO_CONTENT, dependencies=_write)
async def delete_match(match_id: uuid.UUID, user: CurrentUser, session: SessionDep) -> None:
    await fixtures.delete_match(session, match_id, user)


@matches_router.put("/{match_id}/result", response_model=MatchOut, dependencies=_write)
async def submit_result(match_id: uuid.UUID, data: ResultIn, user: CurrentUser, session: SessionDep) -> MatchOut:
    return await fixtures.submit_result(session, match_id, user, data)


@matches_router.post("/{match_id}/walkover", response_model=MatchOut, dependencies=_write)
async def record_walkover(match_id: uuid.UUID, data: WalkoverIn, user: CurrentUser, session: SessionDep) -> MatchOut:
    return await fixtures.record_walkover(session, match_id, user, data)


@matches_router.delete("/{match_id}/result", response_model=MatchOut, dependencies=_write)
async def clear_result(match_id: uuid.UUID, user: CurrentUser, session: SessionDep) -> MatchOut:
    return await fixtures.clear_result(session, match_id, user)


# ---------------------------------------------------------------- following (notifications)


@leagues_router.put("/{league_id}/follow", status_code=status.HTTP_204_NO_CONTENT, dependencies=_follow)
async def follow_league(league_id: uuid.UUID, user: CurrentUser, session: SessionDep) -> None:
    await follows.follow_league(session, league_id, user)


@leagues_router.delete("/{league_id}/follow", status_code=status.HTTP_204_NO_CONTENT, dependencies=_follow)
async def unfollow_league(league_id: uuid.UUID, user: CurrentUser, session: SessionDep) -> None:
    await follows.unfollow_league(session, league_id, user)


@teams_router.put("/{team_id}/follow", status_code=status.HTTP_204_NO_CONTENT, dependencies=_follow)
async def follow_team(team_id: uuid.UUID, user: CurrentUser, session: SessionDep) -> None:
    await follows.follow_team(session, team_id, user)


@teams_router.delete("/{team_id}/follow", status_code=status.HTTP_204_NO_CONTENT, dependencies=_follow)
async def unfollow_team(team_id: uuid.UUID, user: CurrentUser, session: SessionDep) -> None:
    await follows.unfollow_team(session, team_id, user)
