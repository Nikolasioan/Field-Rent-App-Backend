"""Monday-morning summary for venue owners: how last week went, in one notification.

Sent from 09:00 on Monday in the venue's time zone, only to venues that had bookings last week
(a quiet venue gets no "0 bookings" message), at most once a week per venue. It's a low-priority
notification in the owner's "venue bookings" category, so quiet hours, daily caps and the owner's
own switch all apply.
"""

from datetime import timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import String, cast, exists, func, select

from app.core.database import SessionFactory
from app.core.time import utcnow
from app.modules.bookings.models import Booking, BookingStatus
from app.modules.companies.models import Company
from app.modules.insights.periods import Period
from app.modules.insights.service import company_insights
from app.modules.notifications.catalog import NotificationType as T
from app.modules.notifications.models import Notification
from app.modules.notifications.service import notify

SEND_FROM_HOUR = 9
_BATCH = 50


def _money(cents: float, currency: str) -> str:
    return f"{cents / 100:,.0f} {currency.upper()}"


def _change(value: float, previous: float | None) -> int | None:
    if not previous:
        return None
    return round((value - previous) / previous * 100)


async def queue_weekly_summaries() -> None:
    now = utcnow()
    if now.weekday() not in (6, 0, 1):  # it is Monday somewhere only from Sunday to Tuesday UTC
        return
    async with SessionFactory() as session, session.begin():
        had_bookings = exists().where(
            Booking.company_id == Company.id,
            Booking.start_at >= now - timedelta(days=8),
            Booking.start_at < now,
            Booking.status.in_([BookingStatus.CONFIRMED, BookingStatus.CANCELLED]),
        )
        already_sent = exists().where(
            Notification.type == T.VENUE_WEEKLY_SUMMARY.value,
            Notification.ref == func.concat("company:", cast(Company.id, String)),
            Notification.created_at > now - timedelta(days=6),
        )
        companies = (
            await session.scalars(
                select(Company).where(Company.is_active.is_(True), had_bookings, ~already_sent).limit(_BATCH * 4)
            )
        ).all()
        sent = 0
        for company in companies:
            local = now.astimezone(ZoneInfo(company.timezone))
            if local.weekday() != 0 or local.hour < SEND_FROM_HOUR or sent >= _BATCH:
                continue
            week = await company_insights(session, company, Period.WEEK, local.date() - timedelta(days=7), None)
            summary = week.summary
            if summary.bookings.value == 0 and summary.cancellations == 0:
                continue
            await notify(
                session,
                company.owner_id,
                T.VENUE_WEEKLY_SUMMARY,
                {
                    "company_id": str(company.id),
                    "venue": company.name,
                    "week_start": week.start.isoformat(),
                    "bookings": int(summary.bookings.value),
                    "revenue": _money(summary.revenue_cents.value, week.currency),
                    "revenue_change": _change(summary.revenue_cents.value, summary.revenue_cents.previous),
                    "occupancy": round(summary.occupancy_percent.value),
                    "to_collect": _money(week.payments.to_collect_cents, week.currency)
                    if week.payments.to_collect_cents
                    else None,
                },
                ref=f"company:{company.id}",
                dedup_key=f"weekly:{company.id}:{week.start.isoformat()}",
                expires_at=now + timedelta(days=2),
            )
            sent += 1
