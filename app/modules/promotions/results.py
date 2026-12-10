"""Did the promotion work? The numbers an owner needs to decide whether to keep it.

Three questions, each answered from the venue's own bookings:

1. **Money.** What the bookings that used it brought (after the discount) and what the discount
   cost. For a deal, also the deal's hours (its fields, days and times) while it ran against the same
   hours just before it started, over the same length of time: how full they were, how many bookings,
   how much money. "Extra revenue" is the difference, so it already pays for the discount: positive
   means the deal earns more than the same hours did without it.
2. **The season check.** The other hours of the same fields over the same two stretches. If they
   changed as much as the deal's hours, it was the season, not the deal.
3. **People.** Who used it: new customers (their first booking at the venue) or people who came
   anyway. And of the new ones, who came back later and paid full price: the lasting effect.

A booking counts by its start time, like everywhere on the dashboard. Bookings ahead (already made,
still to be played) count too: they were won while the promotion ran.
"""

import uuid
from collections.abc import Iterable, Sequence
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.availability.engine import MIDNIGHT
from app.modules.bookings.manual import customer_key
from app.modules.bookings.models import Booking, BookingStatus
from app.modules.companies.models import Company
from app.modules.fields.models import Field
from app.modules.insights.occupancy import Interval, clipped_minutes, merge, offered_intervals
from app.modules.insights.periods import local_midnight
from app.modules.insights.service import earns
from app.modules.promotions.models import Promotion, PromotionKind
from app.modules.promotions.rules import in_window
from app.modules.promotions.schemas import (
    CustomersEffectOut,
    HoursComparisonOut,
    PromotionResultOut,
    Verdict,
)
from app.modules.promotions.service import local_today, promotions_out

MAX_COMPARE_DAYS = 12 * 7  # compare at most the last 12 weeks before it started
MIN_DAYS_FOR_VERDICT = 7
MIN_USES_FOR_VERDICT = 3
LIST_LIMIT = 12

_COLUMNS = (
    Booking.field_id,
    Booking.start_at,
    Booking.end_at,
    Booking.status,
    Booking.price_cents,
    Booking.discount_cents,
    Booking.promotion_id,
    Booking.payment_status,
    Booking.no_show,
    Booking.user_id,
    Booking.customer_phone,
    Booking.customer_name,
)


def _key(row: Any) -> str:
    return customer_key(row.user_id, row.customer_phone, row.customer_name)


def _pct(part: float, whole: float) -> float:
    return round(min(100.0, part / whole * 100), 1) if whole > 0 else 0.0


def deal_windows(promo: Promotion, tz: ZoneInfo, first: date, end: date) -> list[Interval]:
    """The deal's days and hours on the local days first..end (exclusive), as UTC intervals."""
    windows: list[Interval] = []
    day = first
    while day < end:
        if not promo.weekdays or day.isoweekday() in promo.weekdays:
            start_t = promo.start_time or MIDNIGHT
            start = datetime.combine(day, start_t, tzinfo=tz)
            if promo.end_time is None or promo.end_time == MIDNIGHT:
                stop = datetime.combine(day + timedelta(days=1), time(0), tzinfo=tz)
            else:
                stop = datetime.combine(day, promo.end_time, tzinfo=tz)
            windows.append((start.astimezone(UTC), stop.astimezone(UTC)))
        day += timedelta(days=1)
    return windows


def intersect(a: Sequence[Interval], b: Sequence[Interval]) -> list[Interval]:
    """Overlap of two sorted, non-overlapping interval lists."""
    out: list[Interval] = []
    i = j = 0
    while i < len(a) and j < len(b):
        lo, hi = max(a[i][0], b[j][0]), min(a[i][1], b[j][1])
        if hi > lo:
            out.append((lo, hi))
        if a[i][1] < b[j][1]:
            i += 1
        else:
            j += 1
    return out


def _minutes(intervals: Iterable[Interval]) -> float:
    return sum((b - a).total_seconds() / 60 for a, b in intervals)


class _Hours:
    """Open and booked time of the deal's hours, and of the other hours, at the deal's fields."""

    def __init__(
        self,
        promo: Promotion,
        rows: Sequence[Any],
        offered: dict[uuid.UUID, list[Interval]],
        tz: ZoneInfo,
        first: date,
        end: date,
    ) -> None:
        start_utc, end_utc = local_midnight(first, tz), local_midnight(end, tz)
        windows = merge(deal_windows(promo, tz, first, end))
        self.open_in = self.open_out = 0.0
        self.booked_in = self.booked_out = 0.0
        for field_id, open_ivs in offered.items():
            inside = intersect(open_ivs, windows)
            total_open = clipped_minutes(open_ivs, start_utc, end_utc)
            open_in = clipped_minutes(inside, start_utc, end_utc)
            self.open_in += open_in
            self.open_out += total_open - open_in
            for r in rows:
                if r.field_id != field_id or r.status != BookingStatus.CONFIRMED:
                    continue
                if not start_utc <= r.start_at < end_utc:
                    continue
                booked = _minutes(intersect([(r.start_at, r.end_at)], open_ivs))
                booked_in = _minutes(intersect([(r.start_at, r.end_at)], inside))
                self.booked_in += booked_in
                self.booked_out += booked - booked_in
        in_deal = [
            r
            for r in rows
            if r.field_id in offered
            and r.status == BookingStatus.CONFIRMED
            and start_utc <= r.start_at < end_utc
            and in_window(promo, r.start_at.astimezone(tz))
        ]
        self.bookings = len(in_deal)
        self.revenue = sum(r.price_cents for r in in_deal if earns(r))


async def _hours(
    session: AsyncSession, company: Company, promo: Promotion, start: date, until: date, rows: Sequence[Any]
) -> HoursComparisonOut | None:
    tz = ZoneInfo(company.timezone)
    days = (until - start).days
    if days <= 0:
        return None
    span = min(days, MAX_COMPARE_DAYS)
    before_start = start - timedelta(days=span)
    # The same number of days on both sides: the most recent ones of the deal, against the days
    # right before it began.
    during_start = until - timedelta(days=span)
    stmt = select(Field).where(Field.company_id == company.id)
    if promo.field_ids:
        stmt = stmt.where(Field.id.in_(promo.field_ids))
    fields = list((await session.scalars(stmt)).all())
    if not fields:
        return None
    offered = await offered_intervals(session, fields, tz, before_start, until - timedelta(days=1))
    before = _Hours(promo, rows, offered, tz, before_start, start)
    during = _Hours(promo, rows, offered, tz, during_start, until)
    return HoursComparisonOut(
        has_before=before.open_in > 0,
        before_start=before_start,
        before_end=start,
        weeks=round(span / 7, 1),
        occupancy_before_percent=_pct(before.booked_in, before.open_in),
        occupancy_during_percent=_pct(during.booked_in, during.open_in),
        bookings_before=before.bookings,
        bookings_during=during.bookings,
        revenue_before_cents=before.revenue,
        revenue_during_cents=during.revenue,
        other_occupancy_before_percent=_pct(before.booked_out, before.open_out),
        other_occupancy_during_percent=_pct(during.booked_out, during.open_out),
        extra_revenue_cents=during.revenue - before.revenue,
    )


async def _customers(
    session: AsyncSession, company: Company, promo: Promotion, used: Sequence[Any]
) -> CustomersEffectOut:
    keys = {_key(r) for r in used}
    if not keys:
        return CustomersEffectOut(
            customers=0, new=0, returning=0, came_back=0, came_back_bookings=0, came_back_revenue_cents=0
        )
    first_with_promo: dict[str, datetime] = {}
    for r in used:
        k = _key(r)
        if k not in first_with_promo or r.start_at < first_with_promo[k]:
            first_with_promo[k] = r.start_at
    history = (
        await session.execute(
            select(*_COLUMNS).where(Booking.company_id == company.id, Booking.status == BookingStatus.CONFIRMED)
        )
    ).all()
    first_ever: dict[str, datetime] = {}
    for r in history:
        k = _key(r)
        if k in keys and (k not in first_ever or r.start_at < first_ever[k]):
            first_ever[k] = r.start_at
    new = {k for k in keys if first_ever.get(k, first_with_promo[k]) >= first_with_promo[k]}
    later = [
        r
        for r in history
        if r.promotion_id is None and (k := _key(r)) in new and r.start_at > first_with_promo[k] and earns(r)
    ]
    return CustomersEffectOut(
        customers=len(keys),
        new=len(new),
        returning=len(keys) - len(new),
        came_back=len({_key(r) for r in later}),
        came_back_bookings=len(later),
        came_back_revenue_cents=sum(r.price_cents for r in later),
    )


def _verdict(
    promo: Promotion, days: int, uses: int, hours: HoursComparisonOut | None, people: CustomersEffectOut
) -> Verdict:
    if days < MIN_DAYS_FOR_VERDICT or uses < MIN_USES_FOR_VERDICT:
        return Verdict.TOO_EARLY
    if promo.kind == PromotionKind.DEAL and hours is not None and hours.has_before:
        return Verdict.PAYING_OFF if hours.extra_revenue_cents > 0 else Verdict.NOT_PAYING_OFF
    return Verdict.BRINGING_NEW if people.new * 3 >= people.customers else Verdict.MOSTLY_REGULARS


def _measured(company: Company, promo: Promotion) -> tuple[date, date]:
    today = local_today(company)
    if promo.ended_at is not None:
        stop = promo.ended_at.astimezone(ZoneInfo(company.timezone)).date() + timedelta(days=1)
    else:
        stop = today + timedelta(days=1)
    if promo.ends_on is not None:
        stop = min(stop, promo.ends_on + timedelta(days=1))
    return promo.starts_on, max(promo.starts_on, min(stop, today + timedelta(days=1)))


async def promotion_result(session: AsyncSession, company: Company, promo: Promotion) -> PromotionResultOut:
    tz = ZoneInfo(company.timezone)
    start, until = _measured(company, promo)
    used = (
        await session.execute(
            select(*_COLUMNS).where(Booking.promotion_id == promo.id, Booking.status == BookingStatus.CONFIRMED)
        )
    ).all()
    hours = None
    if promo.kind == PromotionKind.DEAL:
        span = min((until - start).days, MAX_COMPARE_DAYS)
        lo = local_midnight(start - timedelta(days=span), tz)
        hi = local_midnight(until, tz)
        stmt = select(*_COLUMNS).where(
            Booking.company_id == company.id,
            Booking.status == BookingStatus.CONFIRMED,
            Booking.start_at >= lo,
            Booking.start_at < hi,
        )
        if promo.field_ids:
            stmt = stmt.where(Booking.field_id.in_(promo.field_ids))
        rows = (await session.execute(stmt)).all()
        hours = await _hours(session, company, promo, start, until, rows)
    people = await _customers(session, company, promo, used)
    out = (await promotions_out(session, company, [promo]))[0]
    return PromotionResultOut(
        promotion=out,
        measured_from=start,
        measured_until=until,
        bookings=len(used),
        revenue_cents=sum(r.price_cents for r in used if earns(r)),
        discount_cents=sum(r.discount_cents for r in used),
        customers=people,
        hours=hours,
        verdict=_verdict(promo, (until - start).days, len(used), hours, people),
    )


async def company_results(
    session: AsyncSession, company: Company, start: date | None, end: date | None
) -> list[PromotionResultOut]:
    """Results of the venue's promotions that ran (at least partly) between start and end
    (exclusive), newest first. Without dates: the ones running now and those of the last 90 days."""
    today = local_today(company)
    start = start or today - timedelta(days=90)
    end = end or today + timedelta(days=1)
    promos = (
        await session.scalars(
            select(Promotion)
            .where(Promotion.company_id == company.id, Promotion.starts_on < end)
            .order_by(Promotion.starts_on.desc(), Promotion.created_at.desc())
        )
    ).all()
    results = []
    for promo in promos:
        first, until = _measured(company, promo)
        if until <= start or first >= end or first > today:
            continue
        results.append(await promotion_result(session, company, promo))
        if len(results) >= LIST_LIMIT:
            break
    return results
