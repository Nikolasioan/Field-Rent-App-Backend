"""Join requests: in a public league that accepts them, anyone can ask to enter with their team.

The organizer approves or declines each request. Approving creates the team with its players, makes
the applicant a member and its manager (they keep the players up to date). Requests follow the same
limits as teams the organizer adds: none once the fixtures are drawn (custom leagues excepted) and
none past the team limit. The organizer can switch requests on and off at any time; switching them off
keeps the waiting requests so they can still be answered.
"""

import uuid

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import Conflict, NotFound
from app.core.time import utcnow
from app.modules.leagues.access import get_league, get_organized_league, get_visible_league, is_organizer
from app.modules.leagues.follows import follow_quietly
from app.modules.leagues.membership import add_member
from app.modules.leagues.models import JoinRequest, JoinRequestStatus, League, Match, Player, Team
from app.modules.leagues.schemas import (
    JoinRequestBrief,
    JoinRequestCreate,
    JoinRequestDecline,
    JoinRequestOut,
    PlayerCreate,
)
from app.modules.leagues.service import join_closed_reason, team_cap
from app.modules.notifications import events
from app.modules.users.models import User

MAX_PENDING_PER_LEAGUE = 100


async def _closed_reason(session: AsyncSession, league: League) -> str | None:
    teams = await session.scalar(select(func.count()).where(Team.league_id == league.id)) or 0
    has_matches = await session.scalar(select(Match.id).where(Match.league_id == league.id).limit(1)) is not None
    return join_closed_reason(league, teams, has_matches)


def _closed_error(league: League, reason: str) -> Conflict:
    if reason == "full":
        return Conflict(f"The league is full ({team_cap(league)} teams)", code="team_limit")
    return Conflict("The fixtures are already drawn, so no new teams can join", code="schedule_exists")


async def _name_taken(session: AsyncSession, league_id: uuid.UUID, name: str) -> bool:
    found = await session.scalar(
        select(Team.id).where(Team.league_id == league_id, func.lower(Team.name) == name.lower())
    )
    return found is not None


def _brief(item: JoinRequest) -> JoinRequestBrief:
    return JoinRequestBrief(
        id=item.id,
        status=item.status,
        team_name=item.team_name,
        decline_reason=item.decline_reason,
        created_at=item.created_at,
    )


async def create(session: AsyncSession, league_id: uuid.UUID, user: User, data: JoinRequestCreate) -> JoinRequestBrief:
    league = await get_visible_league(session, league_id, user, for_update=True)
    if not (league.is_public and league.accepts_requests):
        raise Conflict("This league doesn't take join requests", code="requests_closed")
    if await is_organizer(session, league.id, user):
        raise Conflict("You run this league; add your team directly", code="organizer")
    if (reason := await _closed_reason(session, league)) is not None:
        raise _closed_error(league, reason)
    has_team = await session.scalar(select(Team.id).where(Team.league_id == league.id, Team.manager_id == user.id))
    if has_team is not None:
        raise Conflict("Your team is already in this league", code="already_in_league")
    pending = await session.scalar(
        select(JoinRequest.id).where(
            JoinRequest.league_id == league.id,
            JoinRequest.user_id == user.id,
            JoinRequest.status == JoinRequestStatus.PENDING,
        )
    )
    if pending is not None:
        raise Conflict("Your request is already waiting for the organizer", code="request_pending")
    waiting = await session.scalar(
        select(func.count()).where(JoinRequest.league_id == league.id, JoinRequest.status == JoinRequestStatus.PENDING)
    )
    if (waiting or 0) >= MAX_PENDING_PER_LEAGUE:
        raise Conflict("The organizer has too many requests to answer; try again later", code="request_limit")
    if await _name_taken(session, league.id, data.team_name):
        raise Conflict("A team with this name is already in the league", code="team_exists")
    item = JoinRequest(
        league_id=league.id,
        user_id=user.id,
        team_name=data.team_name,
        short_name=data.short_name,
        color=data.color,
        contact_phone=data.contact_phone,
        message=data.message,
        players=[p.model_dump() for p in data.players],
    )
    session.add(item)
    try:
        await session.flush()
    except IntegrityError as exc:  # two taps at once
        raise Conflict("Your request is already waiting for the organizer", code="request_pending") from exc
    await session.refresh(item)
    await events.join_requested(session, league, item, user)
    return _brief(item)


async def withdraw(session: AsyncSession, request_id: uuid.UUID, user: User) -> None:
    item = await session.get(JoinRequest, request_id)
    if item is None or item.user_id != user.id or item.status is not JoinRequestStatus.PENDING:
        raise NotFound("Request not found")
    await session.delete(item)
    await events.join_request_withdrawn(session, item.league_id, item.id)
    await session.flush()


async def list_for_league(
    session: AsyncSession, league_id: uuid.UUID, user: User, status: JoinRequestStatus
) -> list[JoinRequestOut]:
    league = await get_organized_league(session, league_id, user, for_update=False)
    order = JoinRequest.created_at.asc() if status is JoinRequestStatus.PENDING else JoinRequest.updated_at.desc()
    rows = (
        await session.execute(
            select(JoinRequest, User.full_name)
            .join(User, User.id == JoinRequest.user_id)
            .where(JoinRequest.league_id == league.id, JoinRequest.status == status)
            .order_by(order)
            .limit(100)
        )
    ).all()
    return [
        JoinRequestOut(
            **_brief(row.JoinRequest).model_dump(),
            applicant_name=row.full_name,
            short_name=row.JoinRequest.short_name,
            color=row.JoinRequest.color,
            contact_phone=row.JoinRequest.contact_phone,
            message=row.JoinRequest.message,
            players=[PlayerCreate(**p) for p in row.JoinRequest.players or []],
        )
        for row in rows
    ]


async def _organized_request(session: AsyncSession, request_id: uuid.UUID, user: User) -> tuple[League, JoinRequest]:
    item = await session.get(JoinRequest, request_id)
    if item is None:
        raise NotFound("Request not found")
    league = await get_league(session, item.league_id, for_update=True)
    if not await is_organizer(session, league.id, user):
        raise NotFound("Request not found")
    await session.refresh(item, with_for_update=True)
    if item.status is not JoinRequestStatus.PENDING:
        raise Conflict("This request was already answered", code="request_answered")
    return league, item


async def approve(session: AsyncSession, request_id: uuid.UUID, user: User) -> JoinRequestBrief:
    league, item = await _organized_request(session, request_id, user)
    if (reason := await _closed_reason(session, league)) is not None:
        raise _closed_error(league, reason)
    if await _name_taken(session, league.id, item.team_name):
        raise Conflict("A team with this name is already in the league", code="team_exists")
    applicant = await session.get(User, item.user_id)
    if applicant is None or not applicant.is_active:
        raise Conflict("The person who sent this request no longer has an account", code="applicant_gone")
    seed = (await session.scalar(select(func.max(Team.seed)).where(Team.league_id == league.id)) or 0) + 1
    team = Team(
        league_id=league.id,
        name=item.team_name,
        short_name=item.short_name,
        color=item.color,
        seed=seed,
        captain_name=applicant.full_name,
        contact_phone=item.contact_phone,
        manager_id=item.user_id,
    )
    session.add(team)
    await session.flush()
    for player in item.players or []:
        session.add(Player(team_id=team.id, **PlayerCreate(**player).model_dump()))
    await add_member(session, league, item.user_id)
    item.status = JoinRequestStatus.APPROVED
    item.decided_at = utcnow()
    item.team_id = team.id
    await session.flush()
    await follow_quietly(session, item.user_id, team_id=team.id)
    await events.join_answered(session, league, item, approved=True)
    return _brief(item)


async def decline(
    session: AsyncSession, request_id: uuid.UUID, user: User, data: JoinRequestDecline
) -> JoinRequestBrief:
    league, item = await _organized_request(session, request_id, user)
    item.status = JoinRequestStatus.DECLINED
    item.decided_at = utcnow()
    item.decline_reason = data.reason or None
    await session.flush()
    await events.join_answered(session, league, item, approved=False)
    return _brief(item)
