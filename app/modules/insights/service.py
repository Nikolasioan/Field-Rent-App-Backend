"""The owner dashboard's numbers: how a venue (or one field) did over a week, month, quarter or year.

Definitions, kept in one place so every number on the screen agrees:

* A booking counts in a period by its start time. Cancelled bookings count as cancellations,
  never as bookings; unpaid payment holds that lapsed aren't counted at all.
* Revenue is what confirmed bookings are worth, except no-shows that never paid. Bookings the venue
  entered by hand (phone, walk-in) are "pay at the venue": they count as revenue, and until they're
  marked paid also as money to collect.
* "So far": while a period is running, everything is measured up to now and compared with the same
  stretch of the previous period. What's already booked for the rest of it is shown separately.
* Occupancy is booked time over the time the fields were open, from their opening hours.
"""

import uuid
from collections.abc import Iterable, Sequence
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.errors import NotFound, ValidationFailed
from app.core.time import utcnow
from app.modules.bookings.manual import aggregate_customers, customer_key
from app.modules.bookings.models import Booking, BookingSource, BookingStatus, CancelledBy, PaymentMethod, PaymentStatus
from app.modules.companies.models import Company
from app.modules.fields.models import Field
from app.modules.insights.occupancy import Interval, clipped_minutes, hour_grid, offered_intervals
from app.modules.insights.periods import (
    MAX_CUSTOM_DAYS,
    DayRange,
    Period,
    buckets,
    custom_range,
    granularity,
    period_range,
    previous_range,
)
from app.modules.insights.schemas import (
    BucketOut,
    ChannelOut,
    CustomersOut,
    FieldStatsOut,
    HeatCellOut,
    InsightsOut,
    Metric,
    PaymentsOut,
    ReviewsOut,
    SummaryOut,
)
from app.modules.reviews.models import Review
from app.modules.reviews.schemas import ReviewOut
from app.modules.reviews.service import display_name
from app.modules.users.models import User

EARLIEST = date(2020, 1, 1)
MAX_DAYS_AHEAD = 400
TOP_CUSTOMERS = 5
LATEST_REVIEWS = 3

_COLUMNS = (
    Booking.field_id,
    Booking.start_at,
    Booking.end_at,
    Booking.status,
    Booking.price_cents,
    Booking.payment_method,
    Booking.payment_status,
    Booking.source,
    Booking.no_show,
    Booking.cancelled_by,
    Booking.user_id,
    Booking.customer_name,
    Booking.customer_phone,
    Booking.customer_email,
)


def earns(row: Any) -> bool:
    return row.status == BookingStatus.CONFIRMED and not (row.no_show and row.payment_status != PaymentStatus.PAID)


def _minutes(row: Any) -> float:
    return float((row.end_at - row.start_at).total_seconds() / 60)


def _pct(part: float, whole: float) -> float:
    return round(min(100.0, part / whole * 100), 1) if whole > 0 else 0.0


class _Slice:
    """The bookings that started in [start, end) and the open time of the fields in that span."""

    def __init__(
        self, rows: Sequence[Any], start: datetime, end: datetime, offered: dict[uuid.UUID, list[Interval]]
    ) -> None:
        self.rows = [r for r in rows if start <= r.start_at < end]
        self.confirmed = [r for r in self.rows if r.status == BookingStatus.CONFIRMED]
        self.cancelled = [r for r in self.rows if r.status == BookingStatus.CANCELLED]
        self.earning = [r for r in self.confirmed if earns(r)]
        self.revenue = sum(r.price_cents for r in self.earning)
        self.offered_minutes = sum(clipped_minutes(iv, start, end) for iv in offered.values())
        self.occupied_minutes = sum(
            clipped_minutes([(r.start_at, r.end_at)], start, end) for r in self.confirmed if r.field_id in offered
        )
        self.hours = sum(_minutes(r) for r in self.confirmed) / 60
        self.no_shows = sum(1 for r in self.confirmed if r.no_show)

    @property
    def occupancy(self) -> float:
        return _pct(self.occupied_minutes, self.offered_minutes)

    @property
    def avg_booking(self) -> float:
        return round(self.revenue / len(self.earning)) if self.earning else 0

    @property
    def cancellation_rate(self) -> float:
        return _pct(len(self.cancelled), len(self.confirmed) + len(self.cancelled))

    @property
    def no_show_rate(self) -> float:
        return _pct(self.no_shows, len(self.confirmed))


async def _scope_fields(session: AsyncSession, company: Company, field_id: uuid.UUID | None) -> list[Field]:
    stmt = select(Field).where(Field.company_id == company.id).order_by(Field.sort_order, Field.name)
    if field_id is not None:
        stmt = stmt.where(Field.id == field_id)
    fields = list((await session.scalars(stmt)).all())
    if field_id is not None and not fields:
        raise NotFound("Field not found")  # someone else's field id: same answer as a missing one
    return fields


async def _rows(
    session: AsyncSession, company: Company, field_id: uuid.UUID | None, start: datetime, end: datetime
) -> Sequence[Any]:
    stmt = select(*_COLUMNS).where(
        Booking.company_id == company.id,
        Booking.start_at >= start,
        Booking.start_at < end,
        Booking.status.in_([BookingStatus.CONFIRMED, BookingStatus.CANCELLED]),
    )
    if field_id is not None:
        stmt = stmt.where(Booking.field_id == field_id)
    return (await session.execute(stmt)).all()


def _metric(current: float, previous: float, has_previous: bool) -> Metric:
    return Metric(value=current, previous=previous if has_previous else None)


def _summary(now_slice: _Slice, prev: _Slice, upcoming: Sequence[Any]) -> SummaryOut:
    has_prev = bool(prev.rows)
    return SummaryOut(
        revenue_cents=_metric(now_slice.revenue, prev.revenue, has_prev),
        bookings=_metric(len(now_slice.confirmed), len(prev.confirmed), has_prev),
        occupancy_percent=_metric(now_slice.occupancy, prev.occupancy, has_prev and prev.offered_minutes > 0),
        hours_booked=_metric(round(now_slice.hours, 1), round(prev.hours, 1), has_prev),
        avg_booking_cents=_metric(now_slice.avg_booking, prev.avg_booking, bool(prev.earning)),
        cancellation_rate_percent=_metric(now_slice.cancellation_rate, prev.cancellation_rate, has_prev),
        no_show_rate_percent=_metric(now_slice.no_show_rate, prev.no_show_rate, bool(prev.confirmed)),
        cancellations=len(now_slice.cancelled),
        cancelled_by_players=sum(1 for r in now_slice.cancelled if r.cancelled_by == CancelledBy.PLAYER),
        cancelled_by_venue=sum(1 for r in now_slice.cancelled if r.cancelled_by == CancelledBy.COMPANY),
        no_shows=now_slice.no_shows,
        upcoming_bookings=sum(1 for r in upcoming if r.status == BookingStatus.CONFIRMED),
        upcoming_revenue_cents=sum(r.price_cents for r in upcoming if r.status == BookingStatus.CONFIRMED),
    )


def _payments(confirmed: Iterable[Any]) -> PaymentsOut:
    online = at_venue = to_collect = lost = 0
    for r in confirmed:
        if r.payment_status == PaymentStatus.PAID:
            if r.payment_method == PaymentMethod.ONLINE:
                online += r.price_cents
            else:
                at_venue += r.price_cents
        elif r.no_show:
            lost += r.price_cents
        elif r.payment_method == PaymentMethod.ON_SITE:
            to_collect += r.price_cents
    return PaymentsOut(
        online_cents=online, at_venue_cents=at_venue, to_collect_cents=to_collect, lost_to_no_shows_cents=lost
    )


def _channels(confirmed: Sequence[Any]) -> list[ChannelOut]:
    return [
        ChannelOut(
            source=source,
            bookings=sum(1 for r in confirmed if r.source == source),
            revenue_cents=sum(r.price_cents for r in confirmed if r.source == source and earns(r)),
        )
        for source in BookingSource
    ]


def _series(period: Period, current: DayRange, tz: ZoneInfo, rows: Sequence[Any], cut: datetime) -> list[BucketOut]:
    result = []
    for bucket in buckets(period, current):
        start, end = bucket.to_utc(tz)
        inside = [r for r in rows if start <= r.start_at < end and r.status == BookingStatus.CONFIRMED]
        result.append(
            BucketOut(
                start=bucket.start,
                end=bucket.end,
                revenue_cents=sum(r.price_cents for r in inside if r.start_at < cut and earns(r)),
                upcoming_revenue_cents=sum(r.price_cents for r in inside if r.start_at >= cut),
                bookings=len(inside),
            )
        )
    return result


def _heatmap(
    rows: Sequence[Any], offered: dict[uuid.UUID, list[Interval]], start: datetime, end: datetime, tz: ZoneInfo
) -> list[HeatCellOut]:
    """Open and booked minutes per weekday and hour over the whole period, bookings ahead included:
    when the venue is busy, and when it's empty."""
    open_grid = hour_grid((iv for ivs in offered.values() for iv in ivs), start, end, tz)
    booked_grid = hour_grid(
        ((r.start_at, r.end_at) for r in rows if r.status == BookingStatus.CONFIRMED and r.field_id in offered),
        start,
        end,
        tz,
    )
    cells = set(open_grid) | set(booked_grid)
    return [
        HeatCellOut(
            weekday=weekday,
            hour=hour,
            offered_minutes=round(open_grid.get((weekday, hour), 0)),
            booked_minutes=round(min(booked_grid.get((weekday, hour), 0), open_grid.get((weekday, hour), 0))),
        )
        for weekday, hour in sorted(cells)
        if open_grid.get((weekday, hour), 0) > 0
    ]


def _field_stats(
    fields: Sequence[Field], played: _Slice, offered: dict[uuid.UUID, list[Interval]], start: datetime, end: datetime
) -> list[FieldStatsOut]:
    stats = []
    for field in fields:
        confirmed = [r for r in played.confirmed if r.field_id == field.id]
        if not field.is_active and not confirmed:
            continue
        open_minutes = clipped_minutes(offered.get(field.id, []), start, end)
        booked = sum(clipped_minutes([(r.start_at, r.end_at)], start, end) for r in confirmed)
        stats.append(
            FieldStatsOut(
                field_id=field.id,
                name=field.name,
                sport=field.sport,
                is_active=field.is_active,
                revenue_cents=sum(r.price_cents for r in confirmed if earns(r)),
                bookings=len(confirmed),
                hours_booked=round(sum(_minutes(r) for r in confirmed) / 60, 1),
                occupancy_percent=_pct(booked, open_minutes) if field.id in offered else 0.0,
            )
        )
    return sorted(stats, key=lambda s: (-s.revenue_cents, -s.bookings, s.name))


async def _customers(session: AsyncSession, company: Company, played: _Slice, start: datetime) -> CustomersOut:
    newest_first = sorted(played.confirmed, key=lambda r: r.start_at, reverse=True)
    people = aggregate_customers(newest_first)
    keys = {customer_key(r.user_id, r.customer_phone, r.customer_name) for r in played.confirmed}
    earlier = await session.execute(
        select(Booking.user_id, Booking.customer_phone, Booking.customer_name)
        .where(
            Booking.company_id == company.id,
            Booking.status == BookingStatus.CONFIRMED,
            Booking.start_at < start,
        )
        .distinct()
    )
    known = {customer_key(*row) for row in earlier.all()}
    returning = len(keys & known)
    top = sorted(people, key=lambda p: (-p.bookings, -p.spent_cents, p.name.casefold()))[:TOP_CUSTOMERS]
    return CustomersOut(total=len(keys), new=len(keys) - returning, returning=returning, top=top)


async def awaiting_reply(session: AsyncSession, company_id: uuid.UUID) -> int:
    return int(
        await session.scalar(select(func.count()).where(Review.company_id == company_id, Review.owner_reply.is_(None)))
        or 0
    )


async def _reviews(session: AsyncSession, company: Company, start: datetime, end: datetime) -> ReviewsOut:
    distribution = {stars: 0 for stars in range(1, 6)}
    for rating, count in (
        await session.execute(
            select(Review.rating, func.count()).where(Review.company_id == company.id).group_by(Review.rating)
        )
    ).all():
        distribution[int(rating)] = int(count)
    period_avg, period_count = (
        await session.execute(
            select(func.avg(Review.rating), func.count()).where(
                Review.company_id == company.id, Review.created_at >= start, Review.created_at < end
            )
        )
    ).one()
    latest = (
        await session.execute(
            select(Review, User.full_name)
            .join(User, User.id == Review.user_id)
            .where(Review.company_id == company.id)
            .order_by(Review.created_at.desc())
            .limit(LATEST_REVIEWS)
        )
    ).all()
    return ReviewsOut(
        rating_avg=float(company.rating_avg),
        rating_count=company.rating_count,
        period_avg=round(float(period_avg), 2) if period_avg is not None else None,
        period_count=int(period_count),
        distribution=distribution,
        awaiting_reply=await awaiting_reply(session, company.id),
        latest=[
            ReviewOut(
                id=review.id,
                company_id=review.company_id,
                rating=review.rating,
                comment=review.comment,
                author_name=display_name(full_name),
                created_at=review.created_at,
                updated_at=review.updated_at,
                owner_reply=review.owner_reply,
                owner_replied_at=review.owner_replied_at,
                is_mine=False,
            )
            for review, full_name in latest
        ],
    )


def _requested_range(period: Period, anchor: date | None, last: date | None, today: date) -> DayRange:
    """The days asked for: the calendar period around `anchor` (today by default), or for a custom
    period the days from `anchor` to `last`, both included."""
    latest = today + timedelta(days=MAX_DAYS_AHEAD)
    if period != Period.CUSTOM:
        if last is not None:
            raise ValidationFailed("An end date is only for a custom period", code="end_not_allowed")
        anchor = anchor or today
        if not EARLIEST <= anchor <= latest:
            raise ValidationFailed("Pick a date closer to today", code="date_out_of_range")
        return period_range(period, anchor)
    if anchor is None or last is None:
        raise ValidationFailed("Pick the first and last day", code="custom_range_required")
    if last < anchor:
        raise ValidationFailed("The last day is before the first", code="custom_range_reversed")
    if anchor < EARLIEST or last > latest:
        raise ValidationFailed("Pick a date closer to today", code="date_out_of_range")
    if (last - anchor).days + 1 > MAX_CUSTOM_DAYS:
        raise ValidationFailed(f"Pick at most {MAX_CUSTOM_DAYS} days", code="custom_range_too_long")
    return custom_range(anchor, last)


async def company_insights(
    session: AsyncSession,
    company: Company,
    period: Period,
    anchor: date | None,
    field_id: uuid.UUID | None,
    last: date | None = None,
) -> InsightsOut:
    tz = ZoneInfo(company.timezone)
    now = utcnow()
    current = _requested_range(period, anchor, last, now.astimezone(tz).date())
    previous = previous_range(period, current)
    start, end = current.to_utc(tz)
    prev_start, prev_end = previous.to_utc(tz)
    cut = min(max(now, start), end)
    is_current = start <= now < end
    prev_cut = min(prev_start + (cut - start), prev_end) if is_current else prev_end

    fields = await _scope_fields(session, company, field_id)
    open_fields = [f for f in fields if f.is_active or field_id is not None]
    offered = await offered_intervals(session, open_fields, tz, previous.start, current.end - timedelta(days=1))
    rows = await _rows(session, company, field_id, prev_start, end)

    played = _Slice(rows, start, cut, offered)
    before = _Slice(rows, prev_start, prev_cut, offered)
    upcoming = [r for r in rows if cut <= r.start_at < end]

    return InsightsOut(
        period=period,
        start=current.start,
        end=current.end,
        is_current=is_current,
        measured_until=cut,
        previous_start=previous.start,
        previous_end=previous.end,
        timezone=company.timezone,
        currency=get_settings().currency,
        field_id=field_id,
        granularity=granularity(period, current),
        summary=_summary(played, before, upcoming),
        payments=_payments(played.confirmed),
        channels=_channels(played.confirmed),
        series=_series(period, current, tz, [r for r in rows if r.start_at >= start], cut),
        heatmap=_heatmap([r for r in rows if r.start_at >= start], offered, start, end, tz),
        fields=_field_stats(fields, played, offered, start, cut),
        customers=await _customers(session, company, played, start),
        reviews=await _reviews(session, company, start, end),
    )
