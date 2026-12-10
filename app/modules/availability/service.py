import uuid
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.errors import Conflict, NotFound, ValidationFailed
from app.core.time import utcnow
from app.modules.availability.engine import DaySchedule, Slot, day_schedule, overlaps, windows_overlap
from app.modules.availability.models import AvailabilityException, AvailabilityRule
from app.modules.availability.schemas import (
    DayAvailabilityOut,
    DaySummaryOut,
    ExceptionIn,
    ExceptionOut,
    RuleIn,
    RuleOut,
    ScheduleOut,
    SlotOut,
    SlotStatus,
)
from app.modules.bookings.models import Booking, BookingStatus
from app.modules.fields.models import Field
from app.modules.promotions.service import SlotDeal, slot_deals
from app.modules.users.models import User

MAX_RULES_PER_FIELD = 50
MAX_CALENDAR_DAYS = 62


# --- Schedule loading ----------------------------------------------------------------------------


async def load_schedule_inputs(
    session: AsyncSession, field_id: uuid.UUID, first_day: date, last_day: date
) -> tuple[list[AvailabilityRule], list[AvailabilityException]]:
    rules = (
        await session.scalars(
            select(AvailabilityRule).where(AvailabilityRule.field_id == field_id, AvailabilityRule.is_active.is_(True))
        )
    ).all()
    exceptions = (
        await session.scalars(
            select(AvailabilityException).where(
                AvailabilityException.field_id == field_id,
                AvailabilityException.date.between(first_day, last_day),
            )
        )
    ).all()
    return list(rules), list(exceptions)


async def busy_ranges(
    session: AsyncSession, field_id: uuid.UUID, start: datetime, end: datetime, *, exclude_id: uuid.UUID | None = None
) -> list[tuple[datetime, datetime]]:
    """Time ranges blocked by bookings. Expired payment holds don't block anything."""
    now = utcnow()
    stmt = select(Booking.start_at, Booking.end_at).where(
        Booking.field_id == field_id,
        Booking.start_at < end,
        Booking.end_at > start,
        (Booking.status == BookingStatus.CONFIRMED)
        | ((Booking.status == BookingStatus.PENDING_PAYMENT) & (Booking.hold_expires_at > now)),
    )
    if exclude_id is not None:
        stmt = stmt.where(Booking.id != exclude_id)
    return [(row.start_at, row.end_at) for row in (await session.execute(stmt)).all()]


def day_bounds_utc(day: date, tz: ZoneInfo) -> tuple[datetime, datetime]:
    """UTC range covering every slot that a local day can produce (incl. windows ending at midnight)."""
    start = datetime.combine(day, time(0), tzinfo=tz).astimezone(UTC)
    end = datetime.combine(day + timedelta(days=2), time(0), tzinfo=tz).astimezone(UTC)
    return start, end


async def field_day_schedule(session: AsyncSession, field: Field, tz: ZoneInfo, day: date) -> DaySchedule:
    rules, exceptions = await load_schedule_inputs(session, field.id, day, day)
    return day_schedule(day, tz, rules, exceptions, field.base_price_cents)


def _check_bookable_day(day: date, tz: ZoneInfo) -> None:
    today = datetime.now(tz).date()
    horizon = today + timedelta(days=get_settings().booking_max_days_ahead)
    if day > horizon:
        raise ValidationFailed(
            f"Bookings open {get_settings().booking_max_days_ahead} days in advance", code="date_out_of_range"
        )


# --- Public availability ------------------------------------------------------------------------


async def get_day_availability(
    session: AsyncSession, field: Field, day: date, *, viewer: User | None = None, with_deals: bool = False
) -> DayAvailabilityOut:
    """A day's slots. With deals (the players' view), prices include the venue's automatic deals,
    for this viewer: a deal for new customers isn't shown to a regular."""
    tz = ZoneInfo(field.company.timezone)
    settings = get_settings()
    today = datetime.now(tz).date()
    if day < today - timedelta(days=1):
        raise ValidationFailed("Date is in the past", code="date_out_of_range")
    _check_bookable_day(day, tz)

    schedule = await field_day_schedule(session, field, tz, day)
    start, end = day_bounds_utc(day, tz)
    busy = await busy_ranges(session, field.id, start, end)
    cutoff = utcnow() + timedelta(minutes=settings.booking_min_lead_minutes)
    deals: dict[datetime, SlotDeal] = {}
    longer: int | None = None
    if with_deals:
        bookable = [s for s in schedule.slots if s.start >= cutoff]
        deals, longer = await slot_deals(session, field.company, field, bookable, viewer)
    slots = []
    for slot in schedule.slots:
        out = _slot_out(slot, tz, busy, cutoff)
        deal = deals.get(slot.start)
        if deal is not None:
            out.price_cents, out.original_price_cents = deal.price_cents, deal.original_price_cents
        slots.append(out)
    return DayAvailabilityOut(
        field_id=field.id,
        date=day,
        timezone=field.company.timezone,
        currency=settings.currency,
        closed=schedule.closed,
        note=schedule.note,
        slots=slots,
        deal_min_minutes=longer,
    )


async def get_calendar(session: AsyncSession, field: Field, first_day: date, days: int) -> list[DaySummaryOut]:
    if not 1 <= days <= MAX_CALENDAR_DAYS:
        raise ValidationFailed(f"days must be between 1 and {MAX_CALENDAR_DAYS}", code="invalid_range")
    tz = ZoneInfo(field.company.timezone)
    settings = get_settings()
    horizon = datetime.now(tz).date() + timedelta(days=settings.booking_max_days_ahead)
    last_day = min(first_day + timedelta(days=days - 1), horizon)
    if last_day < first_day:
        return []
    rules, exceptions = await load_schedule_inputs(session, field.id, first_day, last_day)
    start, _ = day_bounds_utc(first_day, tz)
    _, end = day_bounds_utc(last_day, tz)
    busy = await busy_ranges(session, field.id, start, end)
    cutoff = utcnow() + timedelta(minutes=settings.booking_min_lead_minutes)

    result = []
    day = first_day
    while day <= last_day:
        schedule = day_schedule(day, tz, rules, exceptions, field.base_price_cents)
        free = sum(1 for s in schedule.slots if s.start >= cutoff and not overlaps(s, busy))
        result.append(DaySummaryOut(date=day, available=free, total=len(schedule.slots), closed=schedule.closed))
        day += timedelta(days=1)
    return result


def _slot_out(slot: Slot, tz: ZoneInfo, busy: list[tuple[datetime, datetime]], cutoff: datetime) -> SlotOut:
    if slot.start < cutoff:
        status = SlotStatus.PAST
    elif overlaps(slot, busy):
        status = SlotStatus.BOOKED
    else:
        status = SlotStatus.AVAILABLE
    return SlotOut(
        start_at=slot.start,
        end_at=slot.end,
        local_start=slot.start.astimezone(tz).time(),
        local_end=slot.end.astimezone(tz).time(),
        price_cents=slot.price_cents,
        status=status,
    )


# --- Owner schedule management ------------------------------------------------------------------


async def get_schedule(session: AsyncSession, field: Field) -> ScheduleOut:
    tz = ZoneInfo(field.company.timezone)
    today = datetime.now(tz).date()
    rules = (
        await session.scalars(
            select(AvailabilityRule)
            .where(AvailabilityRule.field_id == field.id)
            .order_by(AvailabilityRule.start_time, AvailabilityRule.created_at)
        )
    ).all()
    exceptions = (
        await session.scalars(
            select(AvailabilityException)
            .where(AvailabilityException.field_id == field.id, AvailabilityException.date >= today)
            .order_by(AvailabilityException.date, AvailabilityException.start_time)
        )
    ).all()
    return ScheduleOut(
        rules=[RuleOut.model_validate(r) for r in rules],
        exceptions=[ExceptionOut.model_validate(e) for e in exceptions],
    )


def _ranges_intersect(a_from: date | None, a_to: date | None, b_from: date | None, b_to: date | None) -> bool:
    lo = max(a_from or date.min, b_from or date.min)
    hi = min(a_to or date.max, b_to or date.max)
    return lo <= hi


async def _ensure_no_rule_overlap(
    session: AsyncSession, field_id: uuid.UUID, data: RuleIn, ignore_id: uuid.UUID | None
) -> None:
    if not data.is_active:
        return
    others = (
        await session.scalars(
            select(AvailabilityRule).where(AvailabilityRule.field_id == field_id, AvailabilityRule.is_active.is_(True))
        )
    ).all()
    for other in others:
        if other.id == ignore_id:
            continue
        if (
            set(other.weekdays) & set(data.weekdays)
            and _ranges_intersect(other.valid_from, other.valid_until, data.valid_from, data.valid_until)
            and windows_overlap(other.start_time, other.end_time, data.start_time, data.end_time)
        ):
            raise Conflict(
                "This time window overlaps another active schedule rule of the field",
                code="rule_overlap",
                details={"rule_id": str(other.id)},
            )


async def create_rule(session: AsyncSession, field: Field, data: RuleIn) -> RuleOut:
    count = await session.scalar(select(func.count()).where(AvailabilityRule.field_id == field.id)) or 0
    if count >= MAX_RULES_PER_FIELD:
        raise ValidationFailed("Too many schedule rules for this field", code="limit_reached")
    await _ensure_no_rule_overlap(session, field.id, data, None)
    rule = AvailabilityRule(field_id=field.id, **_window_values(data))
    session.add(rule)
    await session.flush()
    return RuleOut.model_validate(rule)


async def get_owned_rule(session: AsyncSession, rule_id: uuid.UUID, owner: User) -> AvailabilityRule:
    from app.modules.fields.service import get_owned_field

    rule = await session.get(AvailabilityRule, rule_id)
    if rule is None:
        raise NotFound("Rule not found")
    await get_owned_field(session, rule.field_id, owner)  # raises NotFound if not theirs
    return rule


async def update_rule(session: AsyncSession, rule: AvailabilityRule, data: RuleIn) -> RuleOut:
    await _ensure_no_rule_overlap(session, rule.field_id, data, rule.id)
    for key, value in _window_values(data).items():
        setattr(rule, key, value)
    await session.flush()
    return RuleOut.model_validate(rule)


async def delete_rule(session: AsyncSession, rule: AvailabilityRule) -> None:
    await session.delete(rule)


async def copy_rules(session: AsyncSession, source: Field, targets: list[Field], replace: bool) -> int:
    """Copy all rules of one field to other fields of the same owner (e.g. identical courts)."""
    rules = (await session.scalars(select(AvailabilityRule).where(AvailabilityRule.field_id == source.id))).all()
    copied = 0
    for target in targets:
        if target.id == source.id:
            continue
        if replace:
            await session.execute(delete(AvailabilityRule).where(AvailabilityRule.field_id == target.id))
        for rule in rules:
            data = RuleIn.model_validate({k: getattr(rule, k) for k in RuleIn.model_fields})
            if not replace:
                await _ensure_no_rule_overlap(session, target.id, data, None)
            session.add(AvailabilityRule(field_id=target.id, **_window_values(data)))
            copied += 1
    await session.flush()
    return copied


async def create_exception(session: AsyncSession, field: Field, data: ExceptionIn) -> ExceptionOut:
    tz = ZoneInfo(field.company.timezone)
    if data.date < datetime.now(tz).date():
        raise ValidationFailed("Date is in the past", code="date_out_of_range")
    existing = (
        await session.scalars(
            select(AvailabilityException).where(
                AvailabilityException.field_id == field.id, AvailabilityException.date == data.date
            )
        )
    ).all()
    for other in existing:
        if data.is_closed or other.is_closed:
            raise Conflict("This date already has a special schedule; remove it first", code="exception_overlap")
        assert other.start_time and other.end_time and data.start_time and data.end_time
        if windows_overlap(other.start_time, other.end_time, data.start_time, data.end_time):
            raise Conflict("This window overlaps another one on the same date", code="exception_overlap")
    exc = AvailabilityException(field_id=field.id, **_window_values(data))
    session.add(exc)
    await session.flush()
    return ExceptionOut.model_validate(exc)


async def delete_exception(session: AsyncSession, exception_id: uuid.UUID, owner: User) -> None:
    from app.modules.fields.service import get_owned_field

    exc = await session.get(AvailabilityException, exception_id)
    if exc is None:
        raise NotFound("Special date not found")
    await get_owned_field(session, exc.field_id, owner)
    await session.delete(exc)


def _window_values(data: RuleIn | ExceptionIn) -> dict[str, object]:
    values = data.model_dump()
    values["step_minutes"] = values.get("step_minutes") or values["slot_minutes"]
    return values
