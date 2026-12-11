"""Leagues: search, details and removal of abusive ones (coordinators are told why)."""

import uuid
from typing import Any

from fastapi import Request
from sqlalchemy import Select, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import NotFound
from app.core.schemas import Page
from app.modules.admin import emails
from app.modules.admin.audit import Action, record
from app.modules.admin.deps import AdminContext
from app.modules.admin.leagues.schemas import (
    AdminLeagueDetailOut,
    AdminLeagueOut,
    CoordinatorOut,
    LeagueFilters,
    LeagueVisibility,
)
from app.modules.admin.query import contains_any, count, page_of
from app.modules.companies.models import Company
from app.modules.leagues.models import League, LeagueMember, LeagueRole, Match, MatchStatus, Team
from app.modules.users.models import User


def _query() -> Select[Any]:
    teams = select(func.count()).where(Team.league_id == League.id).correlate(League).scalar_subquery()
    matches = select(func.count()).where(Match.league_id == League.id).correlate(League).scalar_subquery()
    completed = (
        select(func.count())
        .where(Match.league_id == League.id, Match.status == MatchStatus.COMPLETED)
        .correlate(League)
        .scalar_subquery()
    )
    members = select(func.count()).where(LeagueMember.league_id == League.id).correlate(League).scalar_subquery()
    return select(League, Company.name, teams, matches, completed, members).outerjoin(
        Company, Company.id == League.company_id
    )


def _out(row: Any) -> AdminLeagueOut:
    league, company_name, teams, matches, completed, members = row
    return AdminLeagueOut(
        id=league.id,
        name=league.name,
        season=league.season,
        sport=league.sport,
        format=league.format,
        is_public=league.is_public,
        company_id=league.company_id,
        company_name=company_name,
        teams=teams,
        matches=matches,
        completed_matches=completed,
        members=members,
        created_at=league.created_at,
    )


async def list_leagues(session: AsyncSession, filters: LeagueFilters) -> Page[AdminLeagueOut]:
    stmt = _query()
    if filters.q:
        stmt = stmt.where(contains_any(filters.q, League.name, League.season, Company.name))
    if filters.sport:
        stmt = stmt.where(League.sport == filters.sport)
    if filters.visibility:
        stmt = stmt.where(League.is_public.is_(filters.visibility == LeagueVisibility.PUBLIC))
    if filters.company_id:
        stmt = stmt.where(League.company_id == filters.company_id)
    total = await count(session, stmt)
    rows = (await session.execute(page_of(stmt.order_by(League.created_at.desc(), League.id), filters.paging))).all()
    return Page(items=[_out(r) for r in rows], total=total, page=filters.page, page_size=filters.page_size)


async def _coordinators(session: AsyncSession, league_id: uuid.UUID) -> list[tuple[User, LeagueRole]]:
    rows = (
        await session.execute(
            select(User, LeagueMember.role)
            .join(LeagueMember, LeagueMember.user_id == User.id)
            .where(
                LeagueMember.league_id == league_id, LeagueMember.role.in_((LeagueRole.MAIN, LeagueRole.COORDINATOR))
            )
            .order_by(LeagueMember.role, LeagueMember.role_since)
        )
    ).all()
    return [(user, role) for user, role in rows]


async def league_detail(session: AsyncSession, league_id: uuid.UUID) -> AdminLeagueDetailOut:
    row = (await session.execute(_query().where(League.id == league_id))).first()
    if row is None:
        raise NotFound("League not found")
    league = row[0]
    return AdminLeagueDetailOut(
        **_out(row).model_dump(),
        description=league.description,
        timezone=league.timezone,
        accepts_requests=league.accepts_requests,
        coordinators=[
            CoordinatorOut(user_id=u.id, full_name=u.full_name, email=u.email, role=role.value)
            for u, role in await _coordinators(session, league.id)
        ],
    )


async def remove_league(
    session: AsyncSession, request: Request, ctx: AdminContext, league_id: uuid.UUID, reason: str, notify: bool
) -> None:
    detail = await league_detail(session, league_id)
    league = await session.get(League, league_id, with_for_update=True)
    assert league is not None
    coordinators = await _coordinators(session, league_id)
    await session.delete(league)
    await session.flush()
    if notify:
        for user, _ in coordinators:
            if user.deleted_at is None:
                emails.league_removed(session, user, detail.name, reason)
    await record(
        session,
        Action.LEAGUE_REMOVED,
        request=request,
        admin=ctx.admin,
        target_type="league",
        target_id=league_id,
        target_label=detail.name,
        reason=reason,
        details={"league": detail.model_dump(mode="json"), "notified": notify},
    )
