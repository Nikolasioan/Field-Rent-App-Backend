"""Platform-wide numbers for the console's home page.

Periods are whole days in the platform's time zone (today included), compared with the same number
of days just before. Bookings count by when they were made; booked value is what confirmed bookings
are worth (after discounts).
"""

from datetime import date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import Date, case, cast, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.time import utcnow
from app.modules.admin.dashboard.schemas import (
    AttentionBlock,
    BookingsBlock,
    DashboardOut,
    DayPoint,
    Metric,
    PaymentsBlock,
    SportShare,
    TopVenue,
    UsersBlock,
    VenuesBlock,
)
from app.modules.bookings.models import Booking, BookingSource, BookingStatus
from app.modules.companies.models import Company
from app.modules.fields.models import Field
from app.modules.payments.models import Payment, PaymentState
from app.modules.reviews.models import Review
from app.modules.users.models import User, UserRole

PLATFORM_TZ = "Europe/Athens"
CHARGED_STATES = (PaymentState.SUCCEEDED, PaymentState.PARTIALLY_REFUNDED, PaymentState.REFUNDED)


def _bounds(days: int) -> tuple[datetime, datetime, datetime, date]:
    tz = ZoneInfo(PLATFORM_TZ)
    today = utcnow().astimezone(tz).date()
    first = today - timedelta(days=days - 1)
    start = datetime.combine(first, time.min, tzinfo=tz)
    end = datetime.combine(today + timedelta(days=1), time.min, tzinfo=tz)
    previous_start = start - timedelta(days=days)
    return previous_start, start, end, first


def _metric(row: Any, current: str, previous: str) -> Metric:
    return Metric(current=int(getattr(row, current) or 0), previous=int(getattr(row, previous) or 0))


async def _users(session: AsyncSession, prev: datetime, start: datetime, end: datetime) -> UsersBlock:
    live = User.deleted_at.is_(None)
    row = (
        await session.execute(
            select(
                func.count().filter(live).label("total"),
                func.count().filter(live, User.role == UserRole.PLAYER).label("players"),
                func.count().filter(live, User.role == UserRole.OWNER).label("owners"),
                func.count().filter(live, User.suspended_at.is_not(None)).label("suspended"),
                func.count().filter(live, User.email_verified_at.is_(None)).label("unverified"),
                func.count().filter(User.created_at >= start, User.created_at < end).label("new_now"),
                func.count().filter(User.created_at >= prev, User.created_at < start).label("new_before"),
            )
        )
    ).one()
    return UsersBlock(
        total=row.total,
        players=row.players,
        owners=row.owners,
        suspended=row.suspended,
        unverified=row.unverified,
        new=_metric(row, "new_now", "new_before"),
    )


async def _venues(session: AsyncSession) -> VenuesBlock:
    row = (
        await session.execute(
            select(
                func.count().filter(Company.is_active.is_(True), Company.suspended_at.is_(None)).label("visible"),
                func.count().filter(Company.is_active.is_(False), Company.suspended_at.is_(None)).label("hidden"),
                func.count().filter(Company.suspended_at.is_not(None)).label("suspended"),
                func.count().filter(Company.reviewed_at.is_(None), Company.suspended_at.is_(None)).label("to_check"),
                func.count()
                .filter(Company.allow_online_payment.is_(True), Company.stripe_charges_enabled.is_(True))
                .label("online"),
            )
        )
    ).one()
    fields = await session.scalar(
        select(func.count())
        .select_from(Field)
        .join(Company, Company.id == Field.company_id)
        .where(Field.is_active.is_(True), Company.is_active.is_(True))
    )
    return VenuesBlock(
        visible=row.visible,
        hidden=row.hidden,
        suspended=row.suspended,
        to_check=row.to_check,
        fields=fields or 0,
        online_payments_ready=row.online,
    )


async def _bookings(session: AsyncSession, prev: datetime, start: datetime, end: datetime) -> BookingsBlock:
    now_ = (Booking.created_at >= start) & (Booking.created_at < end)
    before = (Booking.created_at >= prev) & (Booking.created_at < start)
    confirmed = Booking.status == BookingStatus.CONFIRMED
    cancelled = Booking.status == BookingStatus.CANCELLED

    def value(*conditions: Any) -> Any:
        return func.coalesce(func.sum(Booking.price_cents).filter(*conditions), 0)

    row = (
        await session.execute(
            select(
                func.count().filter(now_).label("created_now"),
                func.count().filter(before).label("created_before"),
                func.count().filter(now_, confirmed).label("confirmed_now"),
                func.count().filter(before, confirmed).label("confirmed_before"),
                func.count().filter(now_, cancelled).label("cancelled_now"),
                func.count().filter(before, cancelled).label("cancelled_before"),
                value(now_, confirmed).label("value_now"),
                value(before, confirmed).label("value_before"),
                func.count().filter(now_, confirmed, Booking.source == BookingSource.APP).label("app_now"),
            ).where(Booking.created_at >= prev)
        )
    ).one()
    confirmed_now = int(row.confirmed_now or 0)
    return BookingsBlock(
        created=_metric(row, "created_now", "created_before"),
        confirmed=_metric(row, "confirmed_now", "confirmed_before"),
        cancelled=_metric(row, "cancelled_now", "cancelled_before"),
        booked_value_cents=_metric(row, "value_now", "value_before"),
        app_share_percent=round(100 * int(row.app_now or 0) / confirmed_now) if confirmed_now else 0,
    )


async def _payments(session: AsyncSession, prev: datetime, start: datetime, end: datetime) -> PaymentsBlock:
    now_ = (Payment.created_at >= start) & (Payment.created_at < end)
    before = (Payment.created_at >= prev) & (Payment.created_at < start)
    charged = Payment.state.in_(CHARGED_STATES)
    row = (
        await session.execute(
            select(
                func.coalesce(func.sum(Payment.amount_cents).filter(now_, charged), 0).label("volume_now"),
                func.coalesce(func.sum(Payment.amount_cents).filter(before, charged), 0).label("volume_before"),
                func.coalesce(func.sum(Payment.refunded_cents).filter(now_), 0).label("refunded_now"),
                func.coalesce(func.sum(Payment.refunded_cents).filter(before), 0).label("refunded_before"),
                func.count().filter(now_, Payment.state == PaymentState.FAILED).label("failed_now"),
                func.count().filter(before, Payment.state == PaymentState.FAILED).label("failed_before"),
            ).where(Payment.created_at >= prev)
        )
    ).one()
    fee_percent = get_settings().platform_fee_percent
    net = int(row.volume_now) - int(row.refunded_now)
    return PaymentsBlock(
        card_volume_cents=_metric(row, "volume_now", "volume_before"),
        refunded_cents=_metric(row, "refunded_now", "refunded_before"),
        failed=_metric(row, "failed_now", "failed_before"),
        platform_fee_percent=fee_percent,
        estimated_fees_cents=max(round(net * fee_percent / 100), 0),
    )


async def _series(session: AsyncSession, start: datetime, end: datetime, first: date, days: int) -> list[DayPoint]:
    def local_day(column: Any) -> Any:
        return cast(func.timezone(PLATFORM_TZ, column), Date)

    sign_ups: dict[date, int] = dict(
        (
            await session.execute(
                select(local_day(User.created_at).label("day"), func.count())
                .where(User.created_at >= start, User.created_at < end)
                .group_by("day")
            )
        ).all()
    )
    bookings = {
        day: (n, v)
        for day, n, v in (
            await session.execute(
                select(
                    local_day(Booking.created_at).label("day"),
                    func.count(),
                    func.coalesce(
                        func.sum(case((Booking.status == BookingStatus.CONFIRMED, Booking.price_cents), else_=0)), 0
                    ),
                )
                .where(Booking.created_at >= start, Booking.created_at < end)
                .group_by("day")
            )
        ).all()
    }
    points = []
    for offset in range(days):
        day = first + timedelta(days=offset)
        count, value = bookings.get(day, (0, 0))
        points.append(DayPoint(day=day, sign_ups=sign_ups.get(day, 0), bookings=count, booked_value_cents=int(value)))
    return points


async def _sports(session: AsyncSession, start: datetime, end: datetime) -> list[SportShare]:
    rows = (
        await session.execute(
            select(Field.sport, func.count())
            .join(Booking, Booking.field_id == Field.id)
            .where(Booking.created_at >= start, Booking.created_at < end, Booking.status == BookingStatus.CONFIRMED)
            .group_by(Field.sport)
            .order_by(func.count().desc())
        )
    ).all()
    return [SportShare(sport=sport, bookings=n) for sport, n in rows]


async def _top_venues(session: AsyncSession, start: datetime, end: datetime) -> list[TopVenue]:
    rows = (
        await session.execute(
            select(
                Company.id, Company.name, Company.city, func.count(), func.coalesce(func.sum(Booking.price_cents), 0)
            )
            .join(Booking, Booking.company_id == Company.id)
            .where(Booking.created_at >= start, Booking.created_at < end, Booking.status == BookingStatus.CONFIRMED)
            .group_by(Company.id)
            .order_by(func.count().desc(), Company.name)
            .limit(5)
        )
    ).all()
    return [TopVenue(id=i, name=n, city=c, bookings=b, booked_value_cents=int(v)) for i, n, c, b, v in rows]


async def _attention(session: AsyncSession, venues: VenuesBlock, users: UsersBlock) -> AttentionBlock:
    week_ago = utcnow() - timedelta(days=7)
    low = await session.scalar(select(func.count()).where(Review.rating <= 2, Review.updated_at >= week_ago))
    failed = await session.scalar(
        select(func.count()).where(Payment.state == PaymentState.FAILED, Payment.created_at >= week_ago)
    )
    return AttentionBlock(
        venues_to_check=venues.to_check,
        low_reviews_7d=low or 0,
        failed_payments_7d=failed or 0,
        suspended_users=users.suspended,
    )


async def dashboard(session: AsyncSession, days: int) -> DashboardOut:
    prev, start, end, first = _bounds(days)
    users = await _users(session, prev, start, end)
    venues = await _venues(session)
    return DashboardOut(
        days=days,
        timezone=PLATFORM_TZ,
        currency=get_settings().currency,
        users=users,
        venues=venues,
        bookings=await _bookings(session, prev, start, end),
        payments=await _payments(session, prev, start, end),
        series=await _series(session, start, end, first, days),
        sports=await _sports(session, start, end),
        top_venues=await _top_venues(session, start, end),
        attention=await _attention(session, venues, users),
    )
