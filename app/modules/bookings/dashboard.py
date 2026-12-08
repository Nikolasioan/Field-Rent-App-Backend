"""Key numbers for the company dashboard."""

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.time import utcnow
from app.modules.availability.engine import day_schedule
from app.modules.availability.service import load_schedule_inputs
from app.modules.bookings.models import Booking, BookingStatus
from app.modules.bookings.schemas import DashboardOut
from app.modules.companies.models import Company
from app.modules.fields.models import Field


async def company_dashboard(session: AsyncSession, company: Company) -> DashboardOut:
    tz = ZoneInfo(company.timezone)
    now = utcnow()
    today = datetime.now(tz).date()
    today_start = datetime.combine(today, datetime.min.time(), tzinfo=tz)
    today_end = today_start + timedelta(days=1)
    week_end = today_start + timedelta(days=7)
    month_ago = now - timedelta(days=30)

    confirmed = (Booking.company_id == company.id) & (Booking.status == BookingStatus.CONFIRMED)

    async def count(*conditions: object) -> int:
        return int(await session.scalar(select(func.count()).where(*conditions)) or 0)  # type: ignore[arg-type]

    today_count = await count(confirmed, Booking.start_at >= today_start, Booking.start_at < today_end)
    upcoming = await count(confirmed, Booking.start_at >= now, Booking.start_at < week_end)
    recent = await count(confirmed, Booking.start_at >= month_ago, Booking.start_at < now)
    cancellations = await count(
        Booking.company_id == company.id, Booking.status == BookingStatus.CANCELLED, Booking.cancelled_at >= month_ago
    )
    revenue = int(
        await session.scalar(
            select(func.coalesce(func.sum(Booking.price_cents), 0)).where(
                confirmed, Booking.start_at >= month_ago, Booking.start_at < now
            )
        )
        or 0
    )

    # Occupancy over the next 7 days across all active fields
    fields = (
        await session.scalars(select(Field).where(Field.company_id == company.id, Field.is_active.is_(True)))
    ).all()
    offered = 0.0
    for field in fields:
        rules, exceptions = await load_schedule_inputs(session, field.id, today, today + timedelta(days=6))
        for offset in range(7):
            for slot in day_schedule(
                today + timedelta(days=offset), tz, rules, exceptions, field.base_price_cents
            ).slots:
                offered += (slot.end - slot.start).total_seconds()
    booked_rows = (
        await session.execute(
            select(Booking.start_at, Booking.end_at).where(
                confirmed, Booking.start_at >= today_start, Booking.start_at < week_end
            )
        )
    ).all()
    booked = sum((row.end_at - row.start_at).total_seconds() for row in booked_rows)

    return DashboardOut(
        today_bookings=today_count,
        upcoming_7_days=upcoming,
        bookings_30_days=recent,
        revenue_30_days_cents=revenue,
        cancellations_30_days=cancellations,
        occupancy_7_days_percent=round(min(100.0, booked / offered * 100), 1) if offered else 0.0,
        currency=get_settings().currency,
        rating_avg=float(company.rating_avg),
        rating_count=company.rating_count,
    )
