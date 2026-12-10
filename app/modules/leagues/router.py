"""Leagues API. Public leagues are open to read; private ones only to the organizer and members.
Writes are limited to the organizer (and a team's manager for its players); 404 for anyone else."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, status

from app.api.deps import CurrentUser, OptionalUser, Pagination, SessionDep, VerifiedUser
from app.core.rate_limit import RateLimit
from app.core.schemas import Page
from app.modules.fields.models import Sport
from app.modules.leagues import fixtures, follows, join_requests, membership, service
from app.modules.leagues.models import JoinRequestStatus
from app.modules.leagues.schemas import (
    InviteCodeOut,
    InviteCreate,
    InviteOut,
    JoinByCodeIn,
    JoinRequestBrief,
    JoinRequestCreate,
    JoinRequestDecline,
    JoinRequestOut,
    LeagueCreate,
    LeagueInvitationOut,
    LeagueOut,
    LeaguePreviewOut,
    LeagueStatsOut,
    LeagueSummaryOut,
    LeagueUpdate,
    MatchCreate,
    MatchDetailOut,
    MatchOut,
    MatchUpdate,
    MembersOut,
    PlayerCreate,
    PlayerOut,
    PlayerUpdate,
    ResultIn,
    RoleChange,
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
_join = [Depends(RateLimit("league_join_request", limit=20, window_seconds=3600))]
_invite = [Depends(RateLimit("league_invite", limit=60, window_seconds=3600))]
# Codes are short: few guesses per hour keep them unguessable.
_code = [Depends(RateLimit("league_code", limit=30, window_seconds=3600))]

leagues_router = APIRouter(prefix="/leagues", tags=["leagues"])
teams_router = APIRouter(prefix="/league-teams", tags=["leagues"])
players_router = APIRouter(prefix="/league-players", tags=["leagues"])
matches_router = APIRouter(prefix="/league-matches", tags=["leagues"])
join_requests_router = APIRouter(prefix="/league-join-requests", tags=["leagues"])
invites_router = APIRouter(prefix="/league-invites", tags=["leagues"])


# ---------------------------------------------------------------- leagues


@leagues_router.get("", response_model=Page[LeagueSummaryOut])
async def list_leagues(
    session: SessionDep,
    user: OptionalUser,
    page: Pagination,
    sport: Sport | None = None,
    q: Annotated[str | None, Query(max_length=100)] = None,
    mine: bool = False,
    following: bool = False,
    company_id: uuid.UUID | None = None,
) -> Page[LeagueSummaryOut]:
    return await service.list_leagues(
        session, user, page, sport=sport, query=q, mine=mine, following=following, company_id=company_id
    )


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
async def standings(league_id: uuid.UUID, session: SessionDep, user: OptionalUser) -> StandingsOut:
    return await service.standings(session, league_id, user)


@leagues_router.get("/{league_id}/stats", response_model=LeagueStatsOut)
async def league_stats(league_id: uuid.UUID, session: SessionDep, user: OptionalUser) -> LeagueStatsOut:
    return await service.league_stats(session, league_id, user)


@leagues_router.get("/{league_id}/matches", response_model=list[MatchOut])
async def list_matches(
    league_id: uuid.UUID, session: SessionDep, user: OptionalUser, team_id: uuid.UUID | None = None
) -> list[MatchOut]:
    return await fixtures.list_matches(session, league_id, user, team_id)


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


# ---------------------------------------------------------------- joining: requests (public leagues)


@leagues_router.post("/{league_id}/join-requests", response_model=JoinRequestBrief, status_code=201, dependencies=_join)
async def request_to_join(
    league_id: uuid.UUID, data: JoinRequestCreate, user: VerifiedUser, session: SessionDep
) -> JoinRequestBrief:
    return await join_requests.create(session, league_id, user, data)


@leagues_router.get("/{league_id}/join-requests", response_model=list[JoinRequestOut])
async def list_join_requests(
    league_id: uuid.UUID,
    user: CurrentUser,
    session: SessionDep,
    status: JoinRequestStatus = JoinRequestStatus.PENDING,
) -> list[JoinRequestOut]:
    return await join_requests.list_for_league(session, league_id, user, status)


@join_requests_router.post("/{request_id}/approve", response_model=JoinRequestBrief, dependencies=_write)
async def approve_join_request(request_id: uuid.UUID, user: CurrentUser, session: SessionDep) -> JoinRequestBrief:
    return await join_requests.approve(session, request_id, user)


@join_requests_router.post("/{request_id}/decline", response_model=JoinRequestBrief, dependencies=_write)
async def decline_join_request(
    request_id: uuid.UUID, data: JoinRequestDecline, user: CurrentUser, session: SessionDep
) -> JoinRequestBrief:
    return await join_requests.decline(session, request_id, user, data)


@join_requests_router.delete("/{request_id}", status_code=status.HTTP_204_NO_CONTENT, dependencies=_join)
async def withdraw_join_request(request_id: uuid.UUID, user: CurrentUser, session: SessionDep) -> None:
    await join_requests.withdraw(session, request_id, user)


# ---------------------------------------------------------------- joining: members and invitations


@leagues_router.get("/{league_id}/members", response_model=MembersOut)
async def list_members(league_id: uuid.UUID, user: CurrentUser, session: SessionDep) -> MembersOut:
    return await membership.list_members(session, league_id, user)


@leagues_router.post("/{league_id}/invites", response_model=InviteOut, status_code=201, dependencies=_invite)
async def invite(league_id: uuid.UUID, data: InviteCreate, user: VerifiedUser, session: SessionDep) -> InviteOut:
    return await membership.invite(session, league_id, user, data)


@leagues_router.patch("/{league_id}/members/{member_id}", status_code=status.HTTP_204_NO_CONTENT, dependencies=_write)
async def change_role(
    league_id: uuid.UUID, member_id: uuid.UUID, data: RoleChange, user: CurrentUser, session: SessionDep
) -> None:
    """Step down, or take a coordinator's role away. Raising a role is an invitation."""
    await membership.change_role(session, league_id, member_id, user, data.role)


@leagues_router.delete("/{league_id}/members/{member_id}", status_code=status.HTTP_204_NO_CONTENT, dependencies=_write)
async def remove_member(league_id: uuid.UUID, member_id: uuid.UUID, user: CurrentUser, session: SessionDep) -> None:
    await membership.remove_member(session, league_id, member_id, user)


@leagues_router.delete("/{league_id}/membership", status_code=status.HTTP_204_NO_CONTENT, dependencies=_write)
async def leave_league(league_id: uuid.UUID, user: CurrentUser, session: SessionDep) -> None:
    await membership.leave(session, league_id, user)


@leagues_router.post("/{league_id}/invite-code", response_model=InviteCodeOut, dependencies=_write)
async def reset_invite_code(league_id: uuid.UUID, user: CurrentUser, session: SessionDep) -> InviteCodeOut:
    return await membership.reset_code(session, league_id, user)


@leagues_router.delete("/{league_id}/invite-code", response_model=InviteCodeOut, dependencies=_write)
async def disable_invite_code(league_id: uuid.UUID, user: CurrentUser, session: SessionDep) -> InviteCodeOut:
    return await membership.disable_code(session, league_id, user)


@invites_router.get("", response_model=list[LeagueInvitationOut])
async def my_invitations(user: CurrentUser, session: SessionDep) -> list[LeagueInvitationOut]:
    return await membership.my_invitations(session, user)


@invites_router.post("/{invite_id}/accept", response_model=LeagueOut, dependencies=_write)
async def accept_invitation(invite_id: uuid.UUID, user: VerifiedUser, session: SessionDep) -> LeagueOut:
    league_id = await membership.accept_invitation(session, invite_id, user)
    return await service.league_detail(session, league_id, user)


@invites_router.post("/{invite_id}/decline", status_code=status.HTTP_204_NO_CONTENT, dependencies=_write)
async def decline_invitation(invite_id: uuid.UUID, user: VerifiedUser, session: SessionDep) -> None:
    await membership.decline_invitation(session, invite_id, user)


@invites_router.delete("/{invite_id}", status_code=status.HTTP_204_NO_CONTENT, dependencies=_write)
async def cancel_invitation(invite_id: uuid.UUID, user: CurrentUser, session: SessionDep) -> None:
    await membership.cancel_invite(session, invite_id, user)


@invites_router.post("/code/preview", response_model=LeaguePreviewOut, dependencies=_code)
async def preview_code(data: JoinByCodeIn, user: CurrentUser, session: SessionDep) -> LeaguePreviewOut:
    return await membership.preview_code(session, data.code, user)


@invites_router.post("/code/join", response_model=LeagueOut, dependencies=_code)
async def join_by_code(data: JoinByCodeIn, user: VerifiedUser, session: SessionDep) -> LeagueOut:
    league_id = await membership.join_by_code(session, data.code, user)
    return await service.league_detail(session, league_id, user)
