"""Today at a glance for the owner's home screen, plus what needs doing (money to collect, reviews
waiting for a reply)."""

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.time import utcnow
from app.modules.availability.engine import day_schedule, overlaps
from app.modules.availability.service import busy_ranges, load_schedule_inputs
from app.modules.bookings.models import Booking, BookingStatus
from app.modules.bookings.service import owed_condition
from app.modules.companies.models import Company
from app.modules.fields.models import Field
from app.modules.insights.occupancy import clipped_minutes, offered_intervals
from app.modules.insights.periods import local_midnight
from app.modules.insights.schemas import TodayOut
from app.modules.insights.service import awaiting_reply, earns


async def company_today(session: AsyncSession, company: Company) -> TodayOut:
    tz = ZoneInfo(company.timezone)
    now = utcnow()
    today = now.astimezone(tz).date()
    day_start, day_end = local_midnight(today, tz), local_midnight(today + timedelta(days=1), tz)
    week_end = local_midnight(today + timedelta(days=7), tz)
    month_ago = now - timedelta(days=30)

    fields = list(
        (await session.scalars(select(Field).where(Field.company_id == company.id, Field.is_active.is_(True)))).all()
    )
    offered = await offered_intervals(session, fields, tz, today, today + timedelta(days=6))

    rows = (
        await session.execute(
            select(
                Booking.field_id,
                Booking.start_at,
                Booking.end_at,
                Booking.status,
                Booking.price_cents,
                Booking.payment_status,
                Booking.no_show,
                Booking.cancelled_at,
            ).where(
                Booking.company_id == company.id,
                Booking.start_at >= min(month_ago, day_start),
                Booking.start_at < week_end,
                Booking.status.in_([BookingStatus.CONFIRMED, BookingStatus.CANCELLED]),
            )
        )
    ).all()
    confirmed = [r for r in rows if r.status == BookingStatus.CONFIRMED]
    todays = [r for r in confirmed if day_start <= r.start_at < day_end]
    past_month = [r for r in confirmed if month_ago <= r.start_at < now]

    def booked_minutes(start: datetime, end: datetime) -> float:
        return sum(
            (clipped_minutes([(r.start_at, r.end_at)], start, end) for r in confirmed if r.field_id in offered), 0.0
        )

    def open_minutes(start: datetime, end: datetime) -> float:
        return sum((clipped_minutes(iv, start, end) for iv in offered.values()), 0.0)

    def pct(part: float, whole: float) -> float:
        return round(min(100.0, part / whole * 100), 1) if whole else 0.0

    # Free slots still ahead today
    free = 0
    for field in fields:
        rules, exceptions = await load_schedule_inputs(session, field.id, today, today)
        slots = [s for s in day_schedule(today, tz, rules, exceptions, 0).slots if s.start > now]
        if slots:
            busy = await busy_ranges(session, field.id, slots[0].start, slots[-1].end)
            free += sum(1 for s in slots if not overlaps(s, busy))

    owed = (
        await session.execute(
            select(func.count(), func.coalesce(func.sum(Booking.price_cents), 0)).where(
                Booking.company_id == company.id, owed_condition(now)
            )
        )
    ).one()

    return TodayOut(
        today_bookings=len(todays),
        today_revenue_cents=sum(r.price_cents for r in todays if earns(r)),
        today_occupancy_percent=pct(booked_minutes(day_start, day_end), open_minutes(day_start, day_end)),
        today_free_slots=free,
        upcoming_week=sum(1 for r in confirmed if now <= r.start_at < week_end),
        to_collect_cents=int(owed[1]),
        to_collect_count=int(owed[0]),
        reviews_awaiting_reply=await awaiting_reply(session, company.id),
        currency=get_settings().currency,
        rating_avg=float(company.rating_avg),
        rating_count=company.rating_count,
        bookings_month=len(past_month),
        revenue_month_cents=sum(r.price_cents for r in past_month if earns(r)),
        cancellations_month=sum(
            1
            for r in rows
            if r.status == BookingStatus.CANCELLED and r.cancelled_at is not None and r.cancelled_at >= month_ago
        ),
        occupancy_week_percent=pct(booked_minutes(day_start, week_end), open_minutes(day_start, week_end)),
    )
