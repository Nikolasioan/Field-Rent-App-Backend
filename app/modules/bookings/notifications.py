"""Booking emails and push notifications to both parties (queued; sent only after the transaction
commits)."""

import uuid
from collections.abc import Sequence
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.email import queue_email
from app.modules.bookings.models import Booking, CancelledBy
from app.modules.companies.models import Company
from app.modules.notifications import events as push_events
from app.modules.users.models import User


async def _load(session: AsyncSession, booking_id: uuid.UUID) -> tuple[Booking, User | None]:
    booking = await session.scalar(
        select(Booking)
        .where(Booking.id == booking_id)
        .options(selectinload(Booking.field), selectinload(Booking.company))
    )
    assert booking is not None
    owner = await session.get(User, booking.company.owner_id)
    return booking, owner


def _when(booking: Booking) -> str:
    tz = ZoneInfo(booking.company.timezone)
    start, end = booking.start_at.astimezone(tz), booking.end_at.astimezone(tz)
    return f"{start:%a %d %b %Y}, {start:%H:%M}–{end:%H:%M}"


def _price(booking: Booking) -> str:
    price = f"{booking.price_cents / 100:.2f} {booking.currency.upper()}"
    if booking.discount_cents:
        return f"{price}, {booking.discount_cents / 100:.2f} {booking.currency.upper()} off with a promotion"
    return price


def _company_contact(company: Company) -> str:
    lines = [company.name, f"{company.address}, {company.city}", f"Phone: {company.phone}"]
    if company.email:
        lines.append(f"Email: {company.email}")
    return "\n".join(lines)


async def booking_confirmed_emails(session: AsyncSession, booking_id: uuid.UUID) -> None:
    booking, owner = await _load(session, booking_id)
    payment = "paid online" if booking.payment_method == "online" else "pay at the venue"
    queue_email(
        session,
        booking.customer_email,
        f"Booking confirmed · {booking.company.name} · {booking.reference}",
        f"Hi {booking.customer_name},\n\nYour booking is confirmed.\n\n"
        f"Reference: {booking.reference}\nField: {booking.field.name}\nWhen: {_when(booking)}\n"
        f"Price: {_price(booking)} ({payment})\n\n"
        f"Free cancellation up to {booking.company.cancellation_hours}h before the start, from the app.\n\n"
        f"Venue:\n{_company_contact(booking.company)}\n",
    )
    if owner is not None:
        customer = booking.customer_name + (f", {booking.customer_phone}" if booking.customer_phone else "")
        queue_email(
            session,
            booking.company.email or owner.email,
            f"New booking · {booking.field.name} · {_when(booking)}",
            f"New booking {booking.reference}\n\nField: {booking.field.name}\nWhen: {_when(booking)}\n"
            f"Customer: {customer}\nPrice: {_price(booking)} ({payment})\n"
            + (f"Notes: {booking.notes}\n" if booking.notes else ""),
        )
    await push_events.booking_confirmed(session, booking)


async def booking_cancelled_emails(session: AsyncSession, booking_id: uuid.UUID, *, email: bool = True) -> None:
    booking, owner = await _load(session, booking_id)
    if not email:
        await push_events.booking_cancelled(session, booking)
        return
    reason = f"\nReason: {booking.cancellation_reason}" if booking.cancellation_reason else ""
    refund = (
        "\nYour payment will be refunded to your card within 5–10 days." if booking.payment_status == "refunded" else ""
    )
    if booking.cancelled_by == CancelledBy.SYSTEM:
        # SportSpot support cancelled it (admin console): both sides hear it from us.
        queue_email(
            session,
            booking.customer_email,
            f"Booking cancelled · {booking.reference}",
            f"Hi {booking.customer_name},\n\nSportSpot support cancelled your booking at {booking.company.name} "
            f"({booking.field.name}, {_when(booking)}).{reason}{refund}\n\n"
            "If you have questions, reply to this email.\n",
        )
        if owner is not None:
            queue_email(
                session,
                booking.company.email or owner.email,
                f"Booking cancelled by SportSpot · {booking.field.name} · {_when(booking)}",
                f"SportSpot support cancelled booking {booking.reference} of {booking.customer_name} "
                f"({booking.field.name}, {_when(booking)}).{reason}\nThe slot is available again.",
            )
    elif booking.cancelled_by == CancelledBy.COMPANY:
        queue_email(
            session,
            booking.customer_email,
            f"Booking cancelled by the venue · {booking.reference}",
            f"Hi {booking.customer_name},\n\n{booking.company.name} cancelled your booking for "
            f"{booking.field.name} on {_when(booking)}.{reason}{refund}\n\n"
            f"Contact the venue:\n{_company_contact(booking.company)}\n",
        )
    elif owner is not None:
        queue_email(
            session,
            booking.company.email or owner.email,
            f"Booking cancelled · {booking.field.name} · {_when(booking)}",
            f"{booking.customer_name} cancelled booking {booking.reference} "
            f"({booking.field.name}, {_when(booking)}).{reason}\nThe slot is available again.",
        )
    await push_events.booking_cancelled(session, booking)


def _dates(bookings: Sequence[Booking]) -> str:
    return "\n".join(f"- {_when(b)}" for b in bookings)


async def manual_booking_confirmation(session: AsyncSession, bookings: Sequence[Booking]) -> None:
    """One email to a customer the venue booked by hand, for a single booking or a weekly series.
    The venue gets nothing: it entered the booking itself."""
    first = bookings[0]
    company = first.company
    total = sum(b.price_cents for b in bookings)
    dates = _when(first) if len(bookings) == 1 else f"{len(bookings)} weeks:\n{_dates(bookings)}"
    queue_email(
        session,
        first.customer_email,
        f"Booking confirmed · {company.name}" + (f" · {first.reference}" if len(bookings) == 1 else ""),
        f"Hi {first.customer_name},\n\n{company.name} booked {first.field.name} for you.\n\n"
        f"When: {dates}\nPrice: {total / 100:.2f} {first.currency.upper()} (pay at the venue)\n\n"
        f"To change or cancel, contact the venue:\n{_company_contact(company)}\n",
    )


async def series_cancelled_email(session: AsyncSession, bookings: Sequence[Booking]) -> None:
    first = bookings[0]
    reason = f"\nReason: {first.cancellation_reason}" if first.cancellation_reason else ""
    queue_email(
        session,
        first.customer_email,
        f"Weekly booking cancelled by the venue · {first.company.name}",
        f"Hi {first.customer_name},\n\n{first.company.name} cancelled these bookings for "
        f"{first.field.name}:\n{_dates(bookings)}{reason}\n\n"
        f"Contact the venue:\n{_company_contact(first.company)}\n",
    )
