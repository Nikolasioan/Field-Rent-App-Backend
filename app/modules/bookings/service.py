"""Booking lifecycle: create (player or company), pay, cancel, list.

Invariants enforced here (never trusted from the client):
* a booking always matches one or more consecutive slots generated from the field's schedule;
* the price is the sum of those slots' prices, less the best promotion the player may have, all
  computed server-side (see promotions/service.py);
* two active bookings of a field never overlap (also guaranteed by a database exclusion constraint);
* players can only see and change their own bookings, companies only bookings of their fields.
"""

import logging
import secrets
import uuid
from collections.abc import Sequence
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import ColumnElement, Select, and_, func, inspect, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload
from sqlalchemy.orm.base import NO_VALUE

from app.core.config import get_settings
from app.core.errors import Conflict, Forbidden, NotFound, ValidationFailed
from app.core.schemas import Page, PageParams
from app.core.time import utcnow
from app.modules.availability.engine import Slot, find_slot_chain
from app.modules.availability.service import busy_ranges, field_day_schedule
from app.modules.bookings.models import (
    ACTIVE_BOOKING_STATUSES,
    Booking,
    BookingSource,
    BookingStatus,
    CancelledBy,
    PaymentMethod,
    PaymentStatus,
)
from app.modules.bookings.notifications import (
    booking_cancelled_emails,
    booking_confirmed_emails,
    series_cancelled_email,
)
from app.modules.bookings.schemas import (
    BookingCompanyOut,
    BookingCreate,
    BookingCreatedOut,
    BookingCustomerOut,
    BookingFieldOut,
    BookingOut,
    BookingPromotionOut,
    BookingScope,
    CancelScope,
    OwnerBookingOut,
    OwnerBookingsQuery,
    OwnerBookingUpdate,
)
from app.modules.companies.models import Company
from app.modules.fields.models import Field
from app.modules.media.storage import media_url
from app.modules.users.models import User

logger = logging.getLogger(__name__)

MAX_UPCOMING_BOOKINGS_PER_USER = 10
MAX_PENDING_PAYMENTS_PER_USER = 3
_REFERENCE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no 0/O/1/I


def _new_reference() -> str:
    return "SP" + "".join(secrets.choice(_REFERENCE_ALPHABET) for _ in range(6))


def _with_relations(stmt: Select[Booking]) -> Select[Booking]:
    return stmt.options(
        selectinload(Booking.field).selectinload(Field.photos),
        selectinload(Booking.company),
        selectinload(Booking.promotion),
    )


# --- Creation ------------------------------------------------------------------------------------


async def lock_field(session: AsyncSession, field_id: uuid.UUID) -> Field:
    """Load an active field (of an active company) and lock it, serialising bookings per field."""
    field = await session.scalar(
        select(Field)
        .join(Company, Company.id == Field.company_id)
        .where(Field.id == field_id, Field.is_active.is_(True), Company.is_active.is_(True))
        .options(selectinload(Field.company))
        .with_for_update(of=Field)
    )
    # The venue is loaded by a second statement, after the lock: a venue closed while this request
    # waited for the field is seen here even though the first statement matched it as open.
    if field is None or not field.company.is_active:
        raise NotFound("Field not found")
    return field


async def resolve_slots(
    session: AsyncSession, field: Field, start_at: datetime, slot_count: int, *, enforce_window: bool
) -> list[Slot]:
    settings = get_settings()
    tz = ZoneInfo(field.company.timezone)
    local_day = start_at.astimezone(tz).date()
    now = utcnow()

    if enforce_window:
        if start_at < now + timedelta(minutes=settings.booking_min_lead_minutes):
            raise ValidationFailed("This slot is in the past", code="slot_in_past")
        if local_day > datetime.now(tz).date() + timedelta(days=settings.booking_max_days_ahead):
            raise ValidationFailed("This date is too far in the future", code="date_out_of_range")
    else:
        if start_at + timedelta(days=1) < now:
            raise ValidationFailed("This slot is in the past", code="slot_in_past")
        check_owner_horizon(start_at, tz)

    chain = await find_chain(session, field, start_at, slot_count)
    if chain is None:
        raise ValidationFailed("The selected time is not offered for this field", code="slot_not_offered")
    return chain


def check_owner_horizon(start_at: datetime, tz: ZoneInfo) -> None:
    """Venues may enter bookings further ahead than players can book (regular teams), not years ahead."""
    horizon = get_settings().owner_booking_max_days_ahead
    if start_at.astimezone(tz).date() > datetime.now(tz).date() + timedelta(days=horizon):
        raise ValidationFailed("This date is too far in the future", code="date_out_of_range")


async def find_chain(session: AsyncSession, field: Field, start_at: datetime, slot_count: int) -> list[Slot] | None:
    """The field's consecutive slots starting exactly at start_at, or None if that time isn't offered."""
    tz = ZoneInfo(field.company.timezone)
    local_day = start_at.astimezone(tz).date()
    schedule = await field_day_schedule(session, field, tz, local_day)
    chain = find_slot_chain(schedule.slots, start_at, slot_count)
    if chain is None:
        # The previous local day may own slots that cross midnight.
        previous = await field_day_schedule(session, field, tz, local_day - timedelta(days=1))
        chain = find_slot_chain(previous.slots, start_at, slot_count)
    return chain


async def _expire_stale_holds(session: AsyncSession, field_id: uuid.UUID) -> None:
    await session.execute(
        update(Booking)
        .where(
            Booking.field_id == field_id,
            Booking.status == BookingStatus.PENDING_PAYMENT,
            Booking.hold_expires_at <= utcnow(),
        )
        .values(status=BookingStatus.EXPIRED)
    )


async def insert_booking(session: AsyncSession, booking: Booking, chain: list[Slot]) -> None:
    await _expire_stale_holds(session, booking.field_id)
    if await busy_ranges(session, booking.field_id, chain[0].start, chain[-1].end):
        raise Conflict("Sorry, this time was just booked by someone else", code="slot_taken")
    for _ in range(3):  # retry on the (astronomically unlikely) reference collision
        booking.reference = _new_reference()
        try:
            async with session.begin_nested():
                session.add(booking)
                await session.flush()
            return
        except IntegrityError as exc:
            if "bookings_no_overlap" in str(exc.orig):
                raise Conflict("Sorry, this time was just booked by someone else", code="slot_taken") from exc
            if "uq_bookings_reference" not in str(exc.orig):
                raise
    raise Conflict("Could not create the booking, please retry", code="retry")


async def create_booking(
    session: AsyncSession, user: User, data: BookingCreate, idempotency_key: str | None
) -> BookingCreatedOut:
    from app.modules.payments import service as payments
    from app.modules.promotions.service import price_booking

    # One booking at a time per person: a retried request finds the booking its first attempt made
    # (same Idempotency-Key), and bursts of requests can't slip past the per-person limits below.
    await session.execute(select(User.id).where(User.id == user.id).with_for_update())
    if idempotency_key:
        existing = await session.scalar(
            _with_relations(
                select(Booking).where(Booking.user_id == user.id, Booking.idempotency_key == idempotency_key)
            )
        )
        if existing is not None:
            payment = await payments.payment_sheet_for(session, existing)
            return BookingCreatedOut(booking=booking_out(existing, user), payment=payment)

    field = await lock_field(session, data.field_id)
    company = field.company
    if company.owner_id == user.id:
        raise Forbidden("Use the company bookings screen to book your own fields", code="own_company")

    if data.payment_method == PaymentMethod.ONLINE and not company.online_payments_ready:
        raise ValidationFailed("This venue doesn't accept online payments", code="payment_method_unavailable")
    if data.payment_method == PaymentMethod.ON_SITE and not company.allow_on_site_payment:
        raise ValidationFailed("This venue requires online payment", code="payment_method_unavailable")

    await _enforce_user_limits(session, user)
    chain = await resolve_slots(session, field, data.start_at, data.slot_count, enforce_window=True)
    price = await price_booking(
        session, company=company, field=field, chain=chain, user=user, code=data.promo_code, lock=True
    )
    online = data.payment_method == PaymentMethod.ONLINE
    settings = get_settings()

    booking = Booking(
        field_id=field.id,
        company_id=company.id,
        user_id=user.id,
        created_by_id=user.id,
        start_at=chain[0].start,
        end_at=chain[-1].end,
        slot_count=len(chain),
        status=BookingStatus.PENDING_PAYMENT if online else BookingStatus.CONFIRMED,
        payment_method=data.payment_method,
        payment_status=PaymentStatus.UNPAID,
        price_cents=price.price_cents,
        promotion_id=price.promotion.id if price.promotion else None,
        discount_cents=price.discount_cents,
        currency=settings.currency,
        hold_expires_at=utcnow() + timedelta(minutes=settings.booking_hold_minutes) if online else None,
        customer_name=user.full_name,
        customer_phone=data.contact_phone or user.phone,
        customer_email=user.email,
        notes=data.notes,
        idempotency_key=idempotency_key,
    )
    booking.field = field
    booking.company = company
    booking.promotion = price.promotion
    await insert_booking(session, booking, chain)

    payment = None
    if online:
        if booking.price_cents == 0:
            booking.status, booking.payment_status, booking.hold_expires_at = (
                BookingStatus.CONFIRMED,
                PaymentStatus.PAID,
                None,
            )
        else:
            payment = await payments.start_payment(session, booking, company)
    if booking.status == BookingStatus.CONFIRMED:
        await booking_confirmed_emails(session, booking.id)
    return BookingCreatedOut(booking=booking_out(booking, user), payment=payment)


async def _enforce_user_limits(session: AsyncSession, user: User) -> None:
    now = utcnow()
    upcoming = await session.scalar(
        select(func.count()).where(
            Booking.user_id == user.id, Booking.status == BookingStatus.CONFIRMED, Booking.start_at > now
        )
    )
    if (upcoming or 0) >= MAX_UPCOMING_BOOKINGS_PER_USER:
        raise ValidationFailed(
            f"You can have at most {MAX_UPCOMING_BOOKINGS_PER_USER} upcoming bookings", code="limit_reached"
        )
    pending = await session.scalar(
        select(func.count()).where(
            Booking.user_id == user.id,
            Booking.status == BookingStatus.PENDING_PAYMENT,
            Booking.hold_expires_at > now,
        )
    )
    if (pending or 0) >= MAX_PENDING_PAYMENTS_PER_USER:
        raise ValidationFailed(
            "Please complete or cancel your pending payments first", code="too_many_pending_payments"
        )


# --- Queries -------------------------------------------------------------------------------------


async def list_my_bookings(
    session: AsyncSession, user: User, scope: BookingScope, page: PageParams
) -> Page[BookingOut]:
    now = utcnow()
    stmt = select(Booking).where(Booking.user_id == user.id)
    if scope == BookingScope.UPCOMING:
        stmt = stmt.where(
            Booking.end_at > now,
            (Booking.status == BookingStatus.CONFIRMED)
            | ((Booking.status == BookingStatus.PENDING_PAYMENT) & (Booking.hold_expires_at > now)),
        ).order_by(Booking.start_at.asc())
    elif scope == BookingScope.PAST:
        stmt = stmt.where(Booking.end_at <= now, Booking.status == BookingStatus.CONFIRMED).order_by(
            Booking.start_at.desc()
        )
    else:
        stmt = stmt.where(Booking.status.in_([BookingStatus.CANCELLED, BookingStatus.EXPIRED])).order_by(
            Booking.start_at.desc()
        )
    total = await session.scalar(select(func.count()).select_from(stmt.order_by(None).subquery())) or 0
    rows = (await session.scalars(_with_relations(stmt.offset(page.offset).limit(page.page_size)))).all()
    return Page(items=[booking_out(b, user) for b in rows], total=total, page=page.page, page_size=page.page_size)


async def get_my_booking(session: AsyncSession, user: User, booking_id: uuid.UUID, *, lock: bool = False) -> Booking:
    stmt = _with_relations(select(Booking).where(Booking.id == booking_id, Booking.user_id == user.id))
    if lock:
        stmt = stmt.with_for_update(of=Booking)
    booking = await session.scalar(stmt)
    if booking is None:
        raise NotFound("Booking not found")
    return booking


async def get_owned_booking(
    session: AsyncSession, owner: User, booking_id: uuid.UUID, *, lock: bool = False
) -> Booking:
    stmt = _with_relations(
        select(Booking).join(Company, Company.id == Booking.company_id).where(Booking.id == booking_id)
    )
    stmt = stmt.where(Company.owner_id == owner.id)
    if lock:
        stmt = stmt.with_for_update(of=Booking)
    booking = await session.scalar(stmt)
    if booking is None:
        raise NotFound("Booking not found")
    return booking


async def list_company_bookings(
    session: AsyncSession, company: Company, query: OwnerBookingsQuery
) -> list[OwnerBookingOut]:
    tz = ZoneInfo(company.timezone)
    start = datetime.combine(query.date_from, datetime.min.time(), tzinfo=tz)
    end = datetime.combine(query.date_to + timedelta(days=1), datetime.min.time(), tzinfo=tz)
    statuses = [BookingStatus.CONFIRMED, BookingStatus.PENDING_PAYMENT]
    if query.include_cancelled:
        statuses.append(BookingStatus.CANCELLED)
    stmt = select(Booking).where(
        Booking.company_id == company.id,
        Booking.start_at < end,
        Booking.end_at > start,
        Booking.status.in_(statuses),
    )
    if query.field_id:
        stmt = stmt.where(Booking.field_id == query.field_id)
    rows = (await session.scalars(_with_relations(stmt.order_by(Booking.start_at)))).all()
    now = utcnow()
    return await owner_bookings_out(
        session,
        [
            b
            for b in rows
            if not (b.status == BookingStatus.PENDING_PAYMENT and b.hold_expires_at and b.hold_expires_at <= now)
        ],
    )


UNPAID_LOOKBACK = timedelta(days=90)


def owed_condition(now: datetime) -> ColumnElement[bool]:
    """Played, pay-at-the-venue bookings nobody marked as paid: money the venue still has to collect."""
    return and_(
        Booking.status == BookingStatus.CONFIRMED,
        Booking.payment_method == PaymentMethod.ON_SITE,
        Booking.payment_status == PaymentStatus.UNPAID,
        Booking.no_show.is_(False),
        Booking.start_at <= now,
        Booking.start_at > now - UNPAID_LOOKBACK,
    )


async def list_unpaid(session: AsyncSession, company: Company) -> list[OwnerBookingOut]:
    stmt = select(Booking).where(Booking.company_id == company.id, owed_condition(utcnow()))
    rows = (await session.scalars(_with_relations(stmt.order_by(Booking.start_at.desc()).limit(100)))).all()
    return await owner_bookings_out(session, rows)


# --- Cancellation --------------------------------------------------------------------------------


def cancellation_deadline(booking: Booking) -> datetime:
    return booking.start_at - timedelta(hours=booking.company.cancellation_hours)


async def cancel_by_player(session: AsyncSession, user: User, booking_id: uuid.UUID, reason: str | None) -> BookingOut:
    booking = await get_my_booking(session, user, booking_id, lock=True)
    if booking.status not in ACTIVE_BOOKING_STATUSES:
        raise Conflict("This booking is not active", code="not_cancellable")
    if booking.status == BookingStatus.CONFIRMED and utcnow() > cancellation_deadline(booking):
        raise Conflict(
            f"Free cancellation was possible up to {booking.company.cancellation_hours} hours before the start. "
            "Please contact the venue.",
            code="cancellation_window_passed",
        )
    await _cancel(session, booking, CancelledBy.PLAYER, reason)
    return booking_out(booking, user)


async def cancel_by_company(
    session: AsyncSession, owner: User, booking_id: uuid.UUID, reason: str, scope: CancelScope = CancelScope.THIS
) -> OwnerBookingOut:
    booking = await get_owned_booking(session, owner, booking_id, lock=True)
    if booking.status not in ACTIVE_BOOKING_STATUSES:
        raise Conflict("This booking is not active", code="not_cancellable")
    if booking.end_at < utcnow():
        raise Conflict("Past bookings can't be cancelled", code="not_cancellable")
    later: list[Booking] = []
    if scope == CancelScope.FOLLOWING and booking.series_id is not None:
        later = list(
            (
                await session.scalars(
                    _with_relations(
                        select(Booking).where(
                            Booking.series_id == booking.series_id,
                            Booking.company_id == booking.company_id,
                            Booking.id != booking.id,
                            Booking.start_at > booking.start_at,
                            Booking.status == BookingStatus.CONFIRMED,
                        )
                    )
                    .order_by(Booking.start_at)
                    .with_for_update(of=Booking)
                )
            ).all()
        )
    # A whole series is one email to the customer, not one per week.
    await _cancel(session, booking, CancelledBy.COMPANY, reason, email=not later)
    for other in later:
        await _cancel(session, other, CancelledBy.COMPANY, reason, email=False)
    if later:
        await series_cancelled_email(session, [booking, *later])
    return await owner_booking_detail(session, booking)


async def cancel_by_platform(session: AsyncSession, booking_id: uuid.UUID, reason: str) -> Booking:
    """Cancelled by SportSpot support (admin console): refunded in full, the player and the venue told."""
    booking = await session.scalar(
        _with_relations(select(Booking).where(Booking.id == booking_id)).with_for_update(of=Booking)
    )
    if booking is None:
        raise NotFound("Booking not found")
    if booking.status not in ACTIVE_BOOKING_STATUSES:
        raise Conflict("This booking is not active", code="not_cancellable")
    if booking.end_at < utcnow():
        raise Conflict("Past bookings can't be cancelled", code="not_cancellable")
    await _cancel(session, booking, CancelledBy.SYSTEM, reason)
    return booking


async def _cancel(
    session: AsyncSession, booking: Booking, by: CancelledBy, reason: str | None, *, email: bool = True
) -> None:
    from app.modules.payments import service as payments

    booking.status = BookingStatus.CANCELLED
    booking.cancelled_at = utcnow()
    booking.cancelled_by = by
    booking.cancellation_reason = reason
    booking.hold_expires_at = None
    await payments.settle_cancellation(session, booking)
    await session.flush()
    await booking_cancelled_emails(session, booking.id, email=email)


# --- Closing a venue or a field ------------------------------------------------------------------


async def upcoming_bookings(
    session: AsyncSession, *, company_id: uuid.UUID | None = None, field_id: uuid.UUID | None = None
) -> list[Booking]:
    """Bookings still to be played at a venue or on a field, locked. Lapsed payment holds don't count."""
    now = utcnow()
    stmt = select(Booking).where(Booking.status.in_(ACTIVE_BOOKING_STATUSES), Booking.end_at > now)
    if company_id is not None:
        stmt = stmt.where(Booking.company_id == company_id)
    if field_id is not None:
        stmt = stmt.where(Booking.field_id == field_id)
    rows = (await session.scalars(_with_relations(stmt).order_by(Booking.start_at).with_for_update(of=Booking))).all()
    return [
        b
        for b in rows
        if not (b.status == BookingStatus.PENDING_PAYMENT and b.hold_expires_at and b.hold_expires_at <= now)
    ]


async def release_for_closure(
    session: AsyncSession,
    *,
    company_id: uuid.UUID | None = None,
    field_id: uuid.UUID | None = None,
    cancel: bool,
    reason: str | None,
    by: CancelledBy = CancelledBy.COMPANY,
) -> int:
    """Before a venue or field goes off the app: refuse while bookings are ahead, unless the owner
    chose to cancel them. Each is then cancelled by the venue: refunded in full, the player told."""
    bookings = await upcoming_bookings(session, company_id=company_id, field_id=field_id)
    if not bookings:
        return 0
    if not cancel:
        raise Conflict(
            f"There are {len(bookings)} upcoming bookings. Cancel them first, or let the app cancel and refund them.",
            code="has_upcoming_bookings",
            details={"count": len(bookings)},
        )
    for booking in bookings:
        await _cancel(session, booking, by, reason)
    return len(bookings)


async def mark_paid(session: AsyncSession, owner: User, booking_id: uuid.UUID, paid: bool) -> OwnerBookingOut:
    booking = await get_owned_booking(session, owner, booking_id, lock=True)
    if booking.payment_method != PaymentMethod.ON_SITE:
        raise Conflict("Online payments are tracked automatically", code="online_payment")
    if booking.status != BookingStatus.CONFIRMED:
        raise Conflict("Only confirmed bookings can be marked as paid", code="not_confirmed")
    booking.payment_status = PaymentStatus.PAID if paid else PaymentStatus.UNPAID
    await session.flush()
    return await owner_booking_detail(session, booking)


async def mark_no_show(session: AsyncSession, owner: User, booking_id: uuid.UUID, no_show: bool) -> OwnerBookingOut:
    """Nobody came. Only after the start time, and only for confirmed bookings. Money already paid
    stays paid (the venue's cancellation policy covers it); an unpaid no-show is no longer owed."""
    booking = await get_owned_booking(session, owner, booking_id, lock=True)
    if booking.status != BookingStatus.CONFIRMED:
        raise Conflict("Only confirmed bookings can be marked as a no-show", code="not_confirmed")
    if booking.start_at > utcnow():
        raise Conflict("A no-show can be marked once the booking has started", code="not_started")
    booking.no_show = no_show
    await session.flush()
    return await owner_booking_detail(session, booking)


_CUSTOMER_FIELDS = frozenset({"customer_name", "customer_phone", "customer_email", "price_cents"})


async def update_owner_booking(
    session: AsyncSession, owner: User, booking_id: uuid.UUID, data: OwnerBookingUpdate
) -> OwnerBookingOut:
    booking = await get_owned_booking(session, owner, booking_id, lock=True)
    sent = data.model_fields_set
    if "internal_notes" in sent:
        booking.internal_notes = data.internal_notes
    changes = sent & _CUSTOMER_FIELDS
    if changes:
        if booking.source == BookingSource.APP:
            raise Forbidden("A player's own booking keeps the details and price they booked with", code="app_booking")
        if booking.status != BookingStatus.CONFIRMED:
            raise Conflict("Only confirmed bookings can be changed", code="not_confirmed")
        price_changes = "price_cents" in changes and data.price_cents != booking.price_cents
        if price_changes and booking.payment_status == PaymentStatus.PAID:
            raise Conflict("Mark the booking unpaid before changing its price", code="already_paid")
        for name in changes:
            value = getattr(data, name)
            setattr(booking, name, str(value) if name == "customer_email" and value is not None else value)
    await session.flush()
    return await owner_booking_detail(session, booking)


# --- Mapping -------------------------------------------------------------------------------------


def _promotion_out(booking: Booking) -> BookingPromotionOut | None:
    if booking.promotion_id is None:
        return None
    promo = inspect(booking).attrs.promotion.loaded_value
    if promo is NO_VALUE or promo is None:
        return None
    return BookingPromotionOut(id=promo.id, name=promo.name, code=promo.code)


def _base_out(booking: Booking) -> dict[str, object]:
    field, company = booking.field, booking.company
    now = utcnow()
    deadline = cancellation_deadline(booking)
    is_active = booking.status in ACTIVE_BOOKING_STATUSES and not (
        booking.status == BookingStatus.PENDING_PAYMENT
        and booking.hold_expires_at is not None
        and booking.hold_expires_at <= now
    )
    return {
        "id": booking.id,
        "reference": booking.reference,
        "status": BookingStatus.EXPIRED
        if booking.status in ACTIVE_BOOKING_STATUSES and not is_active
        else booking.status,
        "payment_method": booking.payment_method,
        "payment_status": booking.payment_status,
        "price_cents": booking.price_cents,
        "discount_cents": booking.discount_cents or 0,
        "promotion": _promotion_out(booking),
        "currency": booking.currency,
        "start_at": booking.start_at,
        "end_at": booking.end_at,
        "slot_count": booking.slot_count,
        "hold_expires_at": booking.hold_expires_at,
        "notes": booking.notes,
        "field": BookingFieldOut(
            id=field.id,
            name=field.name,
            sport=field.sport,
            is_indoor=field.is_indoor,
            photo_url=media_url(field.photos[0].path) if field.photos else None,
        ),
        "company": BookingCompanyOut(
            id=company.id,
            name=company.name,
            phone=company.phone,
            email=company.email,
            address=company.address,
            city=company.city,
            latitude=company.latitude,
            longitude=company.longitude,
            logo_url=media_url(company.logo_path),
            timezone=company.timezone,
        ),
        "customer": BookingCustomerOut(
            name=booking.customer_name,
            phone=booking.customer_phone,
            email=booking.customer_email,
            is_registered=booking.user_id is not None,
        ),
        "cancellation_deadline": deadline if booking.status == BookingStatus.CONFIRMED else None,
        "can_cancel": is_active
        and (booking.status == BookingStatus.PENDING_PAYMENT or now <= deadline)
        and booking.start_at > now,
        "can_review": booking.status == BookingStatus.CONFIRMED
        and not booking.no_show
        and booking.end_at <= now
        and booking.user_id is not None,
        "cancelled_at": booking.cancelled_at,
        "cancelled_by": booking.cancelled_by,
        "cancellation_reason": booking.cancellation_reason,
        "created_at": booking.created_at or now,
    }


def booking_out(booking: Booking, viewer: User) -> BookingOut:
    data = _base_out(booking)
    if booking.user_id != viewer.id:  # defensive: never leak another player's data
        raise NotFound("Booking not found")
    return BookingOut.model_validate(data)


def owner_booking_out(booking: Booking, series_remaining: int = 0) -> OwnerBookingOut:
    now = utcnow()
    data = _base_out(booking)
    data["can_cancel"] = booking.status in ACTIVE_BOOKING_STATUSES and booking.end_at > now
    data["internal_notes"] = booking.internal_notes
    data["created_by_company"] = booking.source != BookingSource.APP
    data["source"] = booking.source
    data["series_id"] = booking.series_id
    data["series_remaining"] = series_remaining
    data["no_show"] = booking.no_show
    data["can_mark_no_show"] = booking.status == BookingStatus.CONFIRMED and booking.start_at <= now
    return OwnerBookingOut.model_validate(data)


async def owner_bookings_out(session: AsyncSession, bookings: Sequence[Booking]) -> list[OwnerBookingOut]:
    """Owner views, with how many later weeks each series booking still has."""
    series = {b.series_id for b in bookings if b.series_id is not None}
    starts: dict[uuid.UUID, list[datetime]] = {}
    if series:
        rows = await session.execute(
            select(Booking.series_id, Booking.start_at).where(
                Booking.series_id.in_(series), Booking.status == BookingStatus.CONFIRMED
            )
        )
        for series_id, start_at in rows.all():
            if series_id is not None:
                starts.setdefault(series_id, []).append(start_at)
    return [
        owner_booking_out(b, sum(1 for s in starts.get(b.series_id, []) if s > b.start_at) if b.series_id else 0)
        for b in bookings
    ]


async def owner_booking_detail(session: AsyncSession, booking: Booking) -> OwnerBookingOut:
    return (await owner_bookings_out(session, [booking]))[0]
