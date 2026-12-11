"""Traction numbers for the console's Growth page.

Days are calendar days in the platform's time zone. "Active" means the person used the app that day
(app.modules.users.activity). Bookings count when they were made; "confirmed" ones are those not
cancelled or expired.
"""

from datetime import date, timedelta
from typing import Any

from sqlalchemy import Date, Integer, and_, cast, distinct, exists, extract, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.core.config import get_settings
from app.core.time import PLATFORM_TZ, platform_today
from app.modules.admin.growth.schemas import (
    Activation,
    ActiveUsers,
    ActivityPoint,
    Bookers,
    CityNumbers,
    DayNumbers,
    GrowthOut,
    Health,
    PeakCell,
    RetentionCohort,
    SignUpMethod,
)
from app.modules.auth.models import SocialIdentity
from app.modules.bookings.models import Booking, BookingSource, BookingStatus, CancelledBy
from app.modules.companies.models import Company
from app.modules.users.models import User, UserActivityDay, UserRole

RETENTION_WEEKS = 8


def local_day(column: Any) -> Any:
    return cast(func.timezone(PLATFORM_TZ, column), Date)


booked_on = local_day(Booking.created_at)
joined_on = local_day(User.created_at)
CONFIRMED = Booking.status == BookingStatus.CONFIRMED
COUNTED = Booking.status != BookingStatus.EXPIRED  # an unpaid hold that lapsed was never a booking


def percent(part: int | float, whole: int | float) -> int:
    return round(part * 100 / whole) if whole else 0


async def _day(session: AsyncSession, day: date) -> DayNumbers:
    signed_up = await session.scalar(select(func.count()).select_from(User).where(day == joined_on))
    activity = (
        await session.execute(
            select(func.count(), func.count().filter(day > joined_on))
            .select_from(UserActivityDay)
            .join(User, User.id == UserActivityDay.user_id)
            .where(UserActivityDay.day == day)
        )
    ).one()
    bookings = (
        await session.execute(
            select(func.count(), func.coalesce(func.sum(Booking.price_cents), 0)).where(CONFIRMED, day == booked_on)
        )
    ).one()
    earlier = aliased(Booking)
    first_bookings = await session.scalar(
        select(func.count(distinct(Booking.user_id))).where(
            Booking.user_id.is_not(None),
            COUNTED,
            day == booked_on,
            ~exists().where(
                earlier.user_id == Booking.user_id,
                earlier.status != BookingStatus.EXPIRED,
                local_day(earlier.created_at) < day,
            ),
        )
    )
    return DayNumbers(
        signed_up=signed_up or 0,
        active_users=activity[0],
        returning_users=activity[1],
        bookings=bookings[0],
        booked_value_cents=int(bookings[1]),
        first_bookings=first_bookings or 0,
    )


async def _active(session: AsyncSession, today: date) -> ActiveUsers:
    def since(days: int) -> Any:
        return func.count(distinct(UserActivityDay.user_id)).filter(UserActivityDay.day > today - timedelta(days=days))

    row = (
        await session.execute(
            select(since(1), since(7), since(30), func.count().filter(UserActivityDay.day > today - timedelta(days=30)))
            .select_from(UserActivityDay)
            .where(UserActivityDay.day <= today)
        )
    ).one()
    daily, weekly, monthly, user_days = row
    return ActiveUsers(daily=daily, weekly=weekly, monthly=monthly, stickiness_percent=percent(user_days / 30, monthly))


async def _activity(session: AsyncSession, first: date, today: date) -> list[ActivityPoint]:
    returning: dict[date, int] = dict(
        (
            await session.execute(
                select(UserActivityDay.day, func.count())
                .join(User, User.id == UserActivityDay.user_id)
                .where(UserActivityDay.day >= first, UserActivityDay.day <= today, UserActivityDay.day > joined_on)
                .group_by(UserActivityDay.day)
            )
        ).all()
    )
    signed_up_day = joined_on.label("day")
    new: dict[date, int] = dict(
        (
            await session.execute(
                select(signed_up_day, func.count())
                .where(signed_up_day >= first, signed_up_day <= today)
                .group_by("day")
            )
        ).all()
    )
    days = (today - first).days + 1
    return [
        ActivityPoint(day=day, new_users=new.get(day, 0), returning_users=returning.get(day, 0))
        for day in (first + timedelta(days=i) for i in range(days))
    ]


async def _activation(session: AsyncSession, first: date, today: date) -> Activation:
    # Only people who have had their whole first week.
    last = today - timedelta(days=7)
    booked = exists().where(
        Booking.user_id == User.id,
        Booking.status != BookingStatus.EXPIRED,
        Booking.created_at < User.created_at + timedelta(days=7),
    )
    row = (
        await session.execute(
            select(func.count(), func.count().filter(booked)).where(
                User.role == UserRole.PLAYER, joined_on >= first, joined_on <= last
            )
        )
    ).one()
    return Activation(signed_up=row[0], booked_in_first_week=row[1], percent=percent(row[1], row[0]))


async def _sign_up_methods(session: AsyncSession, first: date, today: date) -> list[SignUpMethod]:
    # An account made with Google or Facebook got that identity within a minute of being created.
    provider = (
        select(SocialIdentity.provider)
        .where(SocialIdentity.user_id == User.id, SocialIdentity.created_at <= User.created_at + timedelta(minutes=1))
        .order_by(SocialIdentity.created_at)
        .limit(1)
        .scalar_subquery()
        .label("method")
    )
    rows = (
        await session.execute(
            select(provider, func.count()).where(joined_on >= first, joined_on <= today).group_by("method")
        )
    ).all()
    counts = {(method.value if method is not None else "email"): n for method, n in rows}
    return [SignUpMethod(method=m, users=counts.get(m, 0)) for m in ("email", "google", "facebook")]


async def _retention(session: AsyncSession, today: date) -> list[RetentionCohort]:
    this_week = today - timedelta(days=today.weekday())
    first_week = this_week - timedelta(weeks=RETENTION_WEEKS - 1)
    cohort_week = joined_on - cast(extract("isodow", joined_on), Integer) + 1
    sizes: dict[date, int] = dict(
        (
            await session.execute(
                select(cohort_week.label("week"), func.count())
                .where(first_week <= joined_on, User.deleted_at.is_(None))
                .group_by("week")
            )
        ).all()
    )
    active_week = UserActivityDay.day - cast(extract("isodow", UserActivityDay.day), Integer) + 1
    rows = (
        await session.execute(
            select(cohort_week.label("week"), active_week.label("active_week"), func.count(distinct(User.id)))
            .join(UserActivityDay, UserActivityDay.user_id == User.id)
            .where(first_week <= joined_on, User.deleted_at.is_(None), UserActivityDay.day <= today)
            .group_by("week", "active_week")
        )
    ).all()
    active = {(week, later): n for week, later, n in rows}
    cohorts = []
    for i in range(RETENTION_WEEKS):
        week = first_week + timedelta(weeks=i)
        size = sizes.get(week, 0)
        started = (this_week - week).days // 7  # later weeks that have begun
        cohorts.append(
            RetentionCohort(
                week_start=week,
                users=size,
                weeks=[percent(active.get((week, week + timedelta(weeks=k)), 0), size) for k in range(1, started + 1)],
            )
        )
    return cohorts


async def _bookers(session: AsyncSession, first: date, today: date) -> Bookers:
    in_period = and_(
        CONFIRMED,
        Booking.user_id.is_not(None),
        Booking.source == BookingSource.APP,
        booked_on >= first,
        booked_on <= today,
    )
    per_user = select(Booking.user_id, func.count().label("n")).where(in_period).group_by(Booking.user_id).subquery()
    earlier = aliased(Booking)
    before = exists().where(
        earlier.user_id == per_user.c.user_id,
        earlier.status == BookingStatus.CONFIRMED,
        local_day(earlier.created_at) < first,
    )
    row = (
        await session.execute(
            select(
                func.count(),
                func.count().filter(per_user.c.n >= 2),
                func.count().filter(before),
                func.coalesce(func.sum(per_user.c.n), 0),
            ).select_from(per_user)
        )
    ).one()
    bookers, repeat, returning, total = row
    return Bookers(
        bookers=bookers,
        repeat_bookers=repeat,
        repeat_percent=percent(repeat, bookers),
        returning_bookers=returning,
        bookings_per_booker=round(total / bookers, 1) if bookers else 0.0,
    )


async def _health(session: AsyncSession, first: date, today: date) -> Health:
    started = Booking.start_at <= func.now()
    by = Booking.cancelled_by
    row = (
        await session.execute(
            select(
                func.count(),
                func.count().filter(by == CancelledBy.PLAYER),
                func.count().filter(by == CancelledBy.COMPANY),
                func.count().filter(by == CancelledBy.SYSTEM),
                func.count().filter(Booking.status == BookingStatus.CANCELLED),
                func.count().filter(CONFIRMED, started),
                func.count().filter(CONFIRMED, started, Booking.no_show.is_(True)),
            ).where(COUNTED, booked_on >= first, booked_on <= today)
        )
    ).one()
    is_live = and_(Company.is_active.is_(True), Company.suspended_at.is_(None))
    live = await session.scalar(select(func.count()).select_from(Company).where(is_live))
    # Only venues that are live now, so it reads as "x of the y live venues".
    booked_live = await session.scalar(
        select(func.count(distinct(Booking.company_id)))
        .join(Company, Company.id == Booking.company_id)
        .where(CONFIRMED, is_live, booked_on >= first, booked_on <= today)
    )
    return Health(
        bookings=row[0],
        cancelled_by_player=row[1],
        cancelled_by_venue=row[2],
        cancelled_by_platform=row[3],
        cancellation_percent=percent(row[4], row[0]),
        no_show_percent=percent(row[6], row[5]),
        venues_with_bookings=booked_live or 0,
        live_venues=live or 0,
    )


async def _peak_hours(session: AsyncSession, first: date, today: date) -> list[PeakCell]:
    local_start = func.timezone(PLATFORM_TZ, Booking.start_at)
    weekday = (cast(extract("isodow", local_start), Integer) - 1).label("weekday")
    hour = cast(extract("hour", local_start), Integer).label("hour")
    rows = (
        await session.execute(
            select(weekday, hour, func.count())
            .where(CONFIRMED, booked_on >= first, booked_on <= today)
            .group_by("weekday", "hour")
        )
    ).all()
    return [PeakCell(weekday=w, hour=h, bookings=n) for w, h, n in rows]


async def _cities(session: AsyncSession, first: date, today: date) -> list[CityNumbers]:
    bookings = (
        select(Booking.company_id, func.count().label("n"), func.sum(Booking.price_cents).label("value"))
        .where(CONFIRMED, booked_on >= first, booked_on <= today)
        .group_by(Booking.company_id)
        .subquery()
    )
    rows = (
        await session.execute(
            select(
                Company.city,
                func.count().filter(Company.is_active.is_(True), Company.suspended_at.is_(None)),
                func.coalesce(func.sum(bookings.c.n), 0),
                func.coalesce(func.sum(bookings.c.value), 0),
            )
            .outerjoin(bookings, bookings.c.company_id == Company.id)
            .group_by(Company.city)
        )
    ).all()
    cities = [CityNumbers(city=c, venues=v, bookings=int(n), booked_value_cents=int(value)) for c, v, n, value in rows]
    return sorted(cities, key=lambda city: (-city.booked_value_cents, -city.venues, city.city))[:10]


async def growth(session: AsyncSession, days: int) -> GrowthOut:
    today = platform_today()
    first = today - timedelta(days=days - 1)
    return GrowthOut(
        days=days,
        timezone=PLATFORM_TZ,
        currency=get_settings().currency,
        today=await _day(session, today),
        yesterday=await _day(session, today - timedelta(days=1)),
        active=await _active(session, today),
        activity=await _activity(session, first, today),
        activation=await _activation(session, first, today),
        sign_up_methods=await _sign_up_methods(session, first, today),
        retention=await _retention(session, today),
        bookers=await _bookers(session, first, today),
        health=await _health(session, first, today),
        peak_hours=await _peak_hours(session, first, today),
        cities=await _cities(session, first, today),
    )
