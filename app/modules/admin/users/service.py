"""App accounts: search, details, suspension and signing out."""

import uuid
from typing import Any

from fastapi import Request
from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import Conflict, NotFound
from app.core.schemas import Page
from app.core.time import utcnow
from app.modules.admin import emails
from app.modules.admin.audit import Action, record
from app.modules.admin.bookings.service import recent_for_user
from app.modules.admin.deps import AdminContext
from app.modules.admin.query import contains_any, count, page_of
from app.modules.admin.users.schemas import (
    OwnedVenueOut,
    UserDetailOut,
    UserFilters,
    UserItemOut,
    UserReviewOut,
    UserSort,
    UserStatsOut,
    UserStatus,
)
from app.modules.auth.account import list_sessions
from app.modules.auth.service import revoke_all_sessions
from app.modules.bookings.models import Booking, BookingStatus, CancelledBy, PaymentStatus
from app.modules.companies.models import Company
from app.modules.reviews.models import Review
from app.modules.users.models import User


def status_of(user: User) -> UserStatus:
    if user.deleted_at is not None:
        return UserStatus.DELETED
    if user.suspended_at is not None:
        return UserStatus.SUSPENDED
    if user.email_verified_at is None:
        return UserStatus.UNVERIFIED
    return UserStatus.ACTIVE


def user_item(user: User) -> UserItemOut:
    return UserItemOut(
        id=user.id,
        email=user.email,
        full_name=user.full_name,
        phone=user.phone,
        role=user.role,
        status=status_of(user),
        email_verified=user.email_verified,
        providers=user.providers,
        created_at=user.created_at,
        last_login_at=user.last_login_at,
    )


async def list_users(session: AsyncSession, filters: UserFilters) -> Page[UserItemOut]:
    stmt = select(User)
    if filters.q:
        stmt = stmt.where(contains_any(filters.q, User.email, User.full_name, User.phone))
    if filters.role:
        stmt = stmt.where(User.role == filters.role)
    match filters.status:
        case UserStatus.ACTIVE:
            stmt = stmt.where(
                User.deleted_at.is_(None), User.suspended_at.is_(None), User.email_verified_at.is_not(None)
            )
        case UserStatus.SUSPENDED:
            stmt = stmt.where(User.deleted_at.is_(None), User.suspended_at.is_not(None))
        case UserStatus.UNVERIFIED:
            stmt = stmt.where(User.deleted_at.is_(None), User.suspended_at.is_(None), User.email_verified_at.is_(None))
        case UserStatus.DELETED:
            stmt = stmt.where(User.deleted_at.is_not(None))
    orders: dict[UserSort, list[Any]] = {
        UserSort.NEWEST: [User.created_at.desc()],
        UserSort.OLDEST: [User.created_at.asc()],
        UserSort.LAST_SIGN_IN: [User.last_login_at.desc().nulls_last()],
        UserSort.NAME: [func.lower(User.full_name)],
    }
    order = orders[filters.sort]
    total = await count(session, stmt)
    rows = (await session.scalars(page_of(stmt.order_by(*order, User.id), filters.paging))).all()
    return Page(items=[user_item(u) for u in rows], total=total, page=filters.page, page_size=filters.page_size)


async def _get_user(session: AsyncSession, user_id: uuid.UUID, *, lock: bool = False) -> User:
    user = await session.get(User, user_id, with_for_update=lock)
    if user is None:
        raise NotFound("User not found")
    return user


async def _stats(session: AsyncSession, user_id: uuid.UUID) -> UserStatsOut:
    now = utcnow()
    row = (
        await session.execute(
            select(
                func.count(),
                func.count().filter(Booking.status == BookingStatus.CONFIRMED, Booking.start_at > now),
                func.count().filter(Booking.cancelled_by == CancelledBy.PLAYER),
                func.count().filter(Booking.no_show.is_(True)),
                func.coalesce(
                    func.sum(case((Booking.payment_status == PaymentStatus.PAID, Booking.price_cents), else_=0)), 0
                ),
            ).where(Booking.user_id == user_id)
        )
    ).one()
    reviews = await session.scalar(select(func.count()).where(Review.user_id == user_id)) or 0
    return UserStatsOut(
        bookings=row[0],
        upcoming=row[1],
        cancelled_by_player=row[2],
        no_shows=row[3],
        paid_cents=int(row[4]),
        reviews=reviews,
    )


async def user_detail(session: AsyncSession, user_id: uuid.UUID) -> UserDetailOut:
    user = await _get_user(session, user_id)
    venues = (await session.scalars(select(Company).where(Company.owner_id == user.id).order_by(Company.name))).all()
    reviews = (
        await session.execute(
            select(Review, Company.name)
            .join(Company, Company.id == Review.company_id)
            .where(Review.user_id == user.id)
            .order_by(Review.created_at.desc())
            .limit(10)
        )
    ).all()
    return UserDetailOut(
        **user_item(user).model_dump(),
        locale=user.locale,
        has_password=user.has_password,
        suspended_at=user.suspended_at,
        suspension_reason=user.suspension_reason,
        deleted_at=user.deleted_at,
        terms_version=user.terms_version,
        terms_accepted_at=user.terms_accepted_at,
        stats=await _stats(session, user.id),
        venues=[
            OwnedVenueOut(id=v.id, name=v.name, city=v.city, is_active=v.is_active, is_suspended=v.is_suspended)
            for v in venues
        ],
        sessions=await list_sessions(session, user, None),
        recent_bookings=await recent_for_user(session, user.id),
        reviews=[
            UserReviewOut(
                id=r.id,
                company_id=r.company_id,
                company_name=name,
                rating=r.rating,
                comment=r.comment,
                created_at=r.created_at,
            )
            for r, name in reviews
        ],
    )


async def suspend(
    session: AsyncSession, request: Request, ctx: AdminContext, user_id: uuid.UUID, reason: str, notify: bool
) -> UserDetailOut:
    """The account can't sign in or use any token it holds; its pushes stop. Bookings, reviews and
    venues stay as they are (suspend a venue separately if needed)."""
    user = await _get_user(session, user_id, lock=True)
    if user.deleted_at is not None:
        raise Conflict("This account was deleted", code="user_deleted")
    if user.suspended_at is not None:
        raise Conflict("This account is already suspended", code="already_suspended")
    user.suspended_at = utcnow()
    user.suspension_reason = reason
    user.is_active = False
    await revoke_all_sessions(session, user.id)
    if notify:
        emails.user_suspended(session, user, reason)
    await record(
        session,
        Action.USER_SUSPENDED,
        request=request,
        admin=ctx.admin,
        target_type="user",
        target_id=user.id,
        target_label=user.email,
        reason=reason,
        details={"notified": notify},
    )
    await session.flush()
    await session.refresh(user)
    return await user_detail(session, user.id)


async def reinstate(
    session: AsyncSession, request: Request, ctx: AdminContext, user_id: uuid.UUID, reason: str, notify: bool
) -> UserDetailOut:
    user = await _get_user(session, user_id, lock=True)
    if user.suspended_at is None or user.deleted_at is not None:
        raise Conflict("This account isn't suspended", code="not_suspended")
    previous = user.suspension_reason
    user.suspended_at = None
    user.suspension_reason = None
    user.is_active = True
    if notify:
        emails.user_reinstated(session, user)
    await record(
        session,
        Action.USER_REINSTATED,
        request=request,
        admin=ctx.admin,
        target_type="user",
        target_id=user.id,
        target_label=user.email,
        reason=reason,
        details={"suspension_reason": previous, "notified": notify},
    )
    return await user_detail(session, user.id)


async def sign_out_everywhere(
    session: AsyncSession, request: Request, ctx: AdminContext, user_id: uuid.UUID, reason: str
) -> UserDetailOut:
    user = await _get_user(session, user_id, lock=True)
    if user.deleted_at is not None:
        raise Conflict("This account was deleted", code="user_deleted")
    await revoke_all_sessions(session, user.id)
    await record(
        session,
        Action.USER_SIGNED_OUT,
        request=request,
        admin=ctx.admin,
        target_type="user",
        target_id=user.id,
        target_label=user.email,
        reason=reason,
    )
    await session.flush()
    await session.refresh(user)
    return await user_detail(session, user.id)
