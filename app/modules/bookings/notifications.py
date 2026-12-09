"""Booking emails and push notifications to both parties (queued; sent only after the transaction
commits)."""

import uuid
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
    return f"{booking.price_cents / 100:.2f} {booking.currency.upper()}"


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


async def booking_cancelled_emails(session: AsyncSession, booking_id: uuid.UUID) -> None:
    booking, owner = await _load(session, booking_id)
    reason = f"\nReason: {booking.cancellation_reason}" if booking.cancellation_reason else ""
    refund = (
        "\nYour payment will be refunded to your card within 5–10 days." if booking.payment_status == "refunded" else ""
    )
    if booking.cancelled_by == CancelledBy.COMPANY:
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
