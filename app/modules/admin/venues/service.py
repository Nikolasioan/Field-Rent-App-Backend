"""Venues: search, details, the "to check" list, suspension."""

import uuid
from datetime import timedelta
from typing import Any

from fastapi import Request
from sqlalchemy import and_, case, exists, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.config import get_settings
from app.core.errors import Conflict, NotFound
from app.core.schemas import Page
from app.core.time import utcnow
from app.modules.admin import emails
from app.modules.admin.audit import Action, record
from app.modules.admin.deps import AdminContext
from app.modules.admin.models import AdminAccount
from app.modules.admin.query import contains_any, count, page_of
from app.modules.admin.users.service import user_item
from app.modules.admin.venues.schemas import (
    VenueDetailOut,
    VenueFieldOut,
    VenueFilters,
    VenueItemOut,
    VenueSort,
    VenueStatsOut,
    VenueStatus,
)
from app.modules.bookings.models import Booking, BookingStatus, CancelledBy
from app.modules.bookings.service import release_for_closure
from app.modules.companies.models import Company
from app.modules.companies.service import sports_by_use
from app.modules.fields.models import Field
from app.modules.leagues.models import League
from app.modules.media.storage import media_url
from app.modules.promotions.models import Promotion
from app.modules.users.models import User


def _item(company: Company, owner: User) -> VenueItemOut:
    return VenueItemOut(
        id=company.id,
        name=company.name,
        city=company.city,
        address=company.address,
        logo_url=media_url(company.logo_path),
        owner_id=owner.id,
        owner_name=owner.full_name,
        owner_email=owner.email,
        is_active=company.is_active,
        is_suspended=company.is_suspended,
        reviewed_at=company.reviewed_at,
        rating_avg=float(company.rating_avg),
        rating_count=company.rating_count,
        field_count=len(company.fields),
        sports=sports_by_use(f.sport for f in company.fields if f.is_active),
        online_payments_ready=company.online_payments_ready,
        created_at=company.created_at,
    )


async def list_venues(session: AsyncSession, filters: VenueFilters) -> Page[VenueItemOut]:
    stmt = select(Company, User).join(User, User.id == Company.owner_id)
    if filters.q:
        stmt = stmt.where(
            contains_any(
                filters.q,
                Company.name,
                Company.city,
                Company.address,
                Company.email,
                Company.phone,
                User.email,
                User.full_name,
            )
        )
    match filters.status:
        case VenueStatus.VISIBLE:
            stmt = stmt.where(Company.is_active.is_(True), Company.suspended_at.is_(None))
        case VenueStatus.HIDDEN:
            stmt = stmt.where(Company.is_active.is_(False), Company.suspended_at.is_(None))
        case VenueStatus.SUSPENDED:
            stmt = stmt.where(Company.suspended_at.is_not(None))
        case VenueStatus.TO_CHECK:
            stmt = stmt.where(Company.reviewed_at.is_(None), Company.suspended_at.is_(None))
    if filters.sport:
        stmt = stmt.where(
            exists().where(Field.company_id == Company.id, Field.sport == filters.sport, Field.is_active.is_(True))
        )
    if filters.owner_id:
        stmt = stmt.where(Company.owner_id == filters.owner_id)
    orders: dict[VenueSort, list[Any]] = {
        # The "to check" list is a queue: oldest first.
        VenueSort.NEWEST: [
            Company.created_at.asc() if filters.status == VenueStatus.TO_CHECK else Company.created_at.desc()
        ],
        VenueSort.NAME: [func.lower(Company.name)],
        VenueSort.RATING: [Company.rating_avg.desc(), Company.rating_count.desc()],
        VenueSort.LOWEST_RATING: [
            case((Company.rating_count == 0, 1), else_=0),
            Company.rating_avg.asc(),
            Company.rating_count.desc(),
        ],
    }
    order = orders[filters.sort]
    total = await count(session, stmt)
    rows = (
        await session.execute(
            page_of(stmt.options(selectinload(Company.fields)).order_by(*order, Company.id), filters.paging)
        )
    ).all()
    return Page(items=[_item(c, o) for c, o in rows], total=total, page=filters.page, page_size=filters.page_size)


async def _get(session: AsyncSession, venue_id: uuid.UUID, *, lock: bool = False) -> tuple[Company, User]:
    stmt = select(Company).where(Company.id == venue_id).options(selectinload(Company.fields))
    if lock:
        stmt = stmt.with_for_update(of=Company)
    company = await session.scalar(stmt)
    if company is None:
        raise NotFound("Venue not found")
    owner = await session.get(User, company.owner_id)
    assert owner is not None
    return company, owner


async def _stats(session: AsyncSession, company_id: uuid.UUID) -> VenueStatsOut:
    now = utcnow()
    since = now - timedelta(days=30)
    recent = and_(Booking.start_at >= since, Booking.start_at < now)
    row = (
        await session.execute(
            select(
                func.count().filter(recent, Booking.status == BookingStatus.CONFIRMED),
                func.coalesce(
                    func.sum(Booking.price_cents).filter(
                        recent, Booking.status == BookingStatus.CONFIRMED, Booking.no_show.is_(False)
                    ),
                    0,
                ),
                func.count().filter(recent, Booking.status == BookingStatus.CANCELLED),
                func.count().filter(recent, Booking.no_show.is_(True)),
                func.count().filter(Booking.status == BookingStatus.CONFIRMED, Booking.start_at >= now),
            ).where(Booking.company_id == company_id)
        )
    ).one()
    leagues = await session.scalar(select(func.count()).where(League.company_id == company_id)) or 0
    today = now.date()
    promotions = (
        await session.scalar(
            select(func.count()).where(
                Promotion.company_id == company_id,
                Promotion.starts_on <= today,
                Promotion.ended_at.is_(None),
                Promotion.is_paused.is_(False),
                (Promotion.ends_on.is_(None)) | (Promotion.ends_on >= today),
            )
        )
        or 0
    )
    return VenueStatsOut(
        bookings_30d=row[0],
        revenue_30d_cents=int(row[1]),
        cancelled_30d=row[2],
        no_shows_30d=row[3],
        upcoming=row[4],
        leagues=leagues,
        promotions_active=promotions,
    )


async def venue_detail(session: AsyncSession, venue_id: uuid.UUID) -> VenueDetailOut:
    company, owner = await _get(session, venue_id)
    reviewer = await session.get(AdminAccount, company.reviewed_by_id) if company.reviewed_by_id else None
    fields = sorted(company.fields, key=lambda f: (f.sort_order, f.name))
    return VenueDetailOut(
        **_item(company, owner).model_dump(),
        description=company.description,
        phone=company.phone,
        email=company.email,
        website=company.website,
        postal_code=company.postal_code,
        country=company.country,
        timezone=company.timezone,
        latitude=company.latitude,
        longitude=company.longitude,
        cover_url=media_url(company.cover_path),
        amenities=company.amenities or [],
        cancellation_hours=company.cancellation_hours,
        allow_on_site_payment=company.allow_on_site_payment,
        allow_online_payment=company.allow_online_payment,
        stripe_account_id=company.stripe_account_id,
        stripe_charges_enabled=company.stripe_charges_enabled,
        suspended_at=company.suspended_at,
        suspension_reason=company.suspension_reason,
        reviewed_by_name=reviewer.full_name if reviewer else None,
        owner=user_item(owner),
        fields=[
            VenueFieldOut(
                id=f.id,
                name=f.name,
                sport=f.sport,
                surface=f.surface,
                is_indoor=f.is_indoor,
                has_lighting=f.has_lighting,
                players_per_side=f.players_per_side,
                base_price_cents=f.base_price_cents,
                is_active=f.is_active,
                photo_count=len(f.photos),
            )
            for f in fields
        ],
        stats=await _stats(session, company.id),
        currency=get_settings().currency,
    )


async def mark_checked(
    session: AsyncSession, request: Request, ctx: AdminContext, venue_id: uuid.UUID, note: str | None
) -> VenueDetailOut:
    company, _ = await _get(session, venue_id, lock=True)
    company.reviewed_at = utcnow()
    company.reviewed_by_id = ctx.admin.id
    await record(
        session,
        Action.VENUE_CHECKED,
        request=request,
        admin=ctx.admin,
        target_type="venue",
        target_id=company.id,
        target_label=company.name,
        reason=note,
    )
    return await venue_detail(session, venue_id)


async def suspend(
    session: AsyncSession,
    request: Request,
    ctx: AdminContext,
    venue_id: uuid.UUID,
    reason: str,
    *,
    cancel_upcoming: bool,
    notify: bool,
) -> VenueDetailOut:
    company, owner = await _get(session, venue_id, lock=True)
    if company.is_suspended:
        raise Conflict("This venue is already suspended", code="already_suspended")
    cancelled = 0
    if cancel_upcoming:
        # Fields first, so no booking slips in while the others are cancelled.
        await session.execute(select(Field.id).where(Field.company_id == company.id).with_for_update())
        cancelled = await release_for_closure(
            session, company_id=company.id, cancel=True, reason=reason, by=CancelledBy.SYSTEM
        )
    was_visible = company.is_active
    company.is_active = False
    company.suspended_at = utcnow()
    company.suspension_reason = reason
    company.reviewed_at = company.reviewed_at or utcnow()
    company.reviewed_by_id = company.reviewed_by_id or ctx.admin.id
    if notify:
        emails.venue_suspended(session, owner, company.name, reason, cancelled)
    await record(
        session,
        Action.VENUE_SUSPENDED,
        request=request,
        admin=ctx.admin,
        target_type="venue",
        target_id=company.id,
        target_label=company.name,
        reason=reason,
        details={"was_visible": was_visible, "cancelled_bookings": cancelled, "notified": notify},
    )
    await session.flush()
    return await venue_detail(session, venue_id)


async def reinstate(
    session: AsyncSession,
    request: Request,
    ctx: AdminContext,
    venue_id: uuid.UUID,
    reason: str,
    *,
    make_visible: bool,
    notify: bool,
) -> VenueDetailOut:
    company, owner = await _get(session, venue_id, lock=True)
    if not company.is_suspended:
        raise Conflict("This venue isn't suspended", code="not_suspended")
    previous = company.suspension_reason
    company.suspended_at = None
    company.suspension_reason = None
    company.is_active = make_visible
    if notify:
        emails.venue_reinstated(session, owner, company.name, make_visible)
    await record(
        session,
        Action.VENUE_REINSTATED,
        request=request,
        admin=ctx.admin,
        target_type="venue",
        target_id=company.id,
        target_label=company.name,
        reason=reason,
        details={"suspension_reason": previous, "visible": make_visible, "notified": notify},
    )
    return await venue_detail(session, venue_id)
