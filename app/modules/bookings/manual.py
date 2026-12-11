"""Bookings the venue enters itself: phone calls, walk-ins and weekly regulars.

They follow the same rules as players' bookings (only times the field offers, never overlapping
another booking, enforced again by the database), with what a front desk needs on top: an agreed
price, an optional customer email for a confirmation, and "every week at this time" in one go.
"""

import re
import uuid
from collections.abc import Iterable
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import ColumnElement, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.errors import Conflict
from app.core.time import utcnow
from app.modules.availability.engine import Slot
from app.modules.availability.service import busy_ranges
from app.modules.bookings.models import Booking, BookingStatus, PaymentMethod, PaymentStatus
from app.modules.bookings.notifications import manual_booking_confirmation
from app.modules.bookings.schemas import (
    CustomerOut,
    OccurrenceOut,
    OccurrenceProblem,
    OwnerBookingCreate,
    OwnerBookingOut,
    OwnerSeriesCreate,
    OwnerSeriesCreatedOut,
    SeriesPreviewOut,
)
from app.modules.bookings.service import (
    check_owner_horizon,
    find_chain,
    insert_booking,
    lock_field,
    owner_booking_detail,
    owner_bookings_out,
    resolve_slots,
)
from app.modules.companies.models import Company
from app.modules.fields.models import Field
from app.modules.users.models import User

CUSTOMER_SEARCH_LIMIT = 8


async def _owned_field(session: AsyncSession, owner: User, field_id: uuid.UUID, *, lock: bool) -> Field:
    from app.modules.fields.service import get_owned_field

    field = await get_owned_field(session, field_id, owner)  # 404 unless it's the owner's field
    return await lock_field(session, field.id) if lock else field


def _new_booking(
    field: Field, owner: User, data: OwnerBookingCreate, chain: list[Slot], series_id: uuid.UUID | None
) -> Booking:
    booking = Booking(
        field_id=field.id,
        company_id=field.company_id,
        user_id=None,
        created_by_id=owner.id,
        start_at=chain[0].start,
        end_at=chain[-1].end,
        slot_count=len(chain),
        source=data.source,
        series_id=series_id,
        status=BookingStatus.CONFIRMED,
        payment_method=PaymentMethod.ON_SITE,
        payment_status=PaymentStatus.PAID if data.mark_paid else PaymentStatus.UNPAID,
        price_cents=data.price_cents if data.price_cents is not None else sum(s.price_cents for s in chain),
        currency=get_settings().currency,
        customer_name=data.customer_name,
        customer_phone=data.customer_phone,
        customer_email=str(data.customer_email) if data.customer_email else None,
        notes=data.notes,
    )
    booking.field = field
    booking.company = field.company
    return booking


async def create_owner_booking(
    session: AsyncSession, owner: User, field_id: uuid.UUID, data: OwnerBookingCreate
) -> OwnerBookingOut:
    await _owned_field(session, owner, field_id, lock=False)
    field = await lock_field(session, field_id)
    chain = await resolve_slots(session, field, data.start_at, data.slot_count, enforce_window=False)
    booking = _new_booking(field, owner, data, chain, None)
    await insert_booking(session, booking, chain)
    if data.send_confirmation:
        await manual_booking_confirmation(session, [booking])
    return await owner_booking_detail(session, booking)


# --- Weekly series -------------------------------------------------------------------------------


def _weekly_starts(start_at: datetime, weeks: int, tz: ZoneInfo) -> list[datetime]:
    """Same local time each week, so a series keeps its hour across daylight-saving changes."""
    local = start_at.astimezone(tz)
    return [
        datetime.combine(local.date() + timedelta(weeks=i), local.timetz().replace(tzinfo=None), tzinfo=tz)
        for i in range(weeks)
    ]


async def _plan(
    session: AsyncSession, field: Field, data: OwnerSeriesCreate
) -> list[tuple[list[Slot] | None, OccurrenceOut]]:
    tz = ZoneInfo(field.company.timezone)
    check_owner_horizon(data.start_at, tz)
    now = utcnow()
    plan: list[tuple[list[Slot] | None, OccurrenceOut]] = []
    for start in _weekly_starts(data.start_at, data.weeks, tz):
        chain = await find_chain(session, field, start, data.slot_count)
        problem: OccurrenceProblem | None = None
        if start + timedelta(days=1) < now:
            problem = OccurrenceProblem.PAST
        elif chain is None:
            problem = OccurrenceProblem.NOT_OFFERED
        else:
            if await busy_ranges(session, field.id, chain[0].start, chain[-1].end):
                problem = OccurrenceProblem.TAKEN
        end = chain[-1].end if chain else start + timedelta(minutes=60 * data.slot_count)
        price = 0
        if chain:
            price = data.price_cents if data.price_cents is not None else sum(s.price_cents for s in chain)
        plan.append(
            (
                chain if problem is None else None,
                OccurrenceOut(
                    start_at=chain[0].start if chain else start, end_at=end, price_cents=price, problem=problem
                ),
            )
        )
    return plan


async def preview_series(
    session: AsyncSession, owner: User, field_id: uuid.UUID, data: OwnerSeriesCreate
) -> SeriesPreviewOut:
    field = await _owned_field(session, owner, field_id, lock=False)
    plan = await _plan(session, field, data)
    free = [o for chain, o in plan if chain is not None]
    return SeriesPreviewOut(
        occurrences=[o for _, o in plan], available=len(free), total_cents=sum(o.price_cents for o in free)
    )


async def create_series(
    session: AsyncSession, owner: User, field_id: uuid.UUID, data: OwnerSeriesCreate
) -> OwnerSeriesCreatedOut:
    await _owned_field(session, owner, field_id, lock=False)
    field = await lock_field(session, field_id)
    plan = await _plan(session, field, data)
    skipped = [o for chain, o in plan if chain is None]
    free = [chain for chain, _ in plan if chain is not None]
    if not free or (skipped and not data.skip_unavailable):
        raise Conflict(
            f"{len(skipped)} of the {len(plan)} weeks are not free",
            code="series_unavailable",
            details={"unavailable": len(skipped), "total": len(plan)},
        )
    series_id = uuid.uuid4()
    bookings: list[Booking] = []
    for chain in free:
        booking = _new_booking(field, owner, data, chain, series_id)
        await insert_booking(session, booking, chain)
        bookings.append(booking)
    if data.send_confirmation:
        await manual_booking_confirmation(session, bookings)
    return OwnerSeriesCreatedOut(bookings=await owner_bookings_out(session, bookings), skipped=skipped)


# --- Customers -----------------------------------------------------------------------------------


def _escape_like(text: str) -> str:
    return re.sub(r"([\\%_])", r"\\\1", text)


def customer_key(user_id: uuid.UUID | None, phone: str | None, name: str) -> str:
    """One person across bookings: the account if they booked in the app, else their phone number
    (last 10 digits, so "+30 69..." and "69..." match), else their name."""
    if user_id is not None:
        return f"u:{user_id}"
    digits = re.sub(r"\D", "", phone or "")
    if digits:
        return f"p:{digits[-10:]}"
    return f"n:{name.strip().casefold()}"


async def search_customers(session: AsyncSession, company: Company, query: str) -> list[CustomerOut]:
    """People who booked at this venue before, matching a name or phone fragment, most recent first."""
    pattern = f"%{_escape_like(query)}%"
    digits = re.sub(r"\D", "", query)
    conditions: list[ColumnElement[bool]] = [Booking.customer_name.ilike(pattern, escape="\\")]
    if len(digits) >= 3:
        conditions.append(func.regexp_replace(Booking.customer_phone, r"\D", "", "g").contains(digits))
    rows = (
        await session.scalars(
            select(Booking)
            .where(
                Booking.company_id == company.id,
                Booking.status == BookingStatus.CONFIRMED,
                or_(*conditions),
            )
            .order_by(Booking.start_at.desc())
            .limit(300)
        )
    ).all()
    return aggregate_customers(rows)[:CUSTOMER_SEARCH_LIMIT]


def aggregate_customers(rows: Iterable[Booking]) -> list[CustomerOut]:
    """Group bookings (newest first) by person; the newest booking's details win."""
    people: dict[str, CustomerOut] = {}
    for b in rows:
        key = customer_key(b.user_id, b.customer_phone, b.customer_name)
        person = people.get(key)
        earned = 0 if b.no_show and b.payment_status != PaymentStatus.PAID else b.price_cents
        if person is None:
            people[key] = CustomerOut(
                name=b.customer_name,
                phone=b.customer_phone,
                email=b.customer_email,
                is_registered=b.user_id is not None,
                bookings=1,
                no_shows=int(b.no_show),
                spent_cents=earned,
                last_booking_at=b.start_at,
            )
        else:
            person.bookings += 1
            person.no_shows += int(b.no_show)
            person.spent_cents += earned
            person.phone = person.phone or b.customer_phone
            person.email = person.email or b.customer_email
    return list(people.values())
