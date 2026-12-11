"""Online payments (Stripe Connect) and their effect on bookings.

The booking only becomes CONFIRMED from a *verified* Stripe webhook, never from anything the
client says, so a tampered app or a hand-crafted request can't mark a booking as paid.
"""

import logging
import uuid

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.config import get_settings
from app.core.errors import Conflict, ServiceUnavailable
from app.core.time import utcnow
from app.modules.availability.service import busy_ranges
from app.modules.bookings.models import Booking, BookingStatus, PaymentStatus
from app.modules.bookings.schemas import PaymentSheetOut
from app.modules.companies.models import Company
from app.modules.payments.gateway import WebhookEvent, get_payment_gateway
from app.modules.payments.models import Payment, PaymentState, ProcessedWebhookEvent

logger = logging.getLogger(__name__)


def _sheet(payment: Payment, client_secret: str) -> PaymentSheetOut:
    key = get_settings().stripe_publishable_key
    if not key:
        raise ServiceUnavailable("Online payments are not configured", code="payments_disabled")
    return PaymentSheetOut(
        payment_intent_client_secret=client_secret,
        publishable_key=key,
        amount_cents=payment.amount_cents,
        currency=payment.currency,
    )


async def start_payment(session: AsyncSession, booking: Booking, company: Company) -> PaymentSheetOut:
    assert company.stripe_account_id is not None
    settings = get_settings()
    fee = round(booking.price_cents * settings.platform_fee_percent / 100)
    intent = await get_payment_gateway().create_payment_intent(
        amount_cents=booking.price_cents,
        currency=booking.currency,
        destination_account=company.stripe_account_id,
        application_fee_cents=fee,
        metadata={"booking_id": str(booking.id), "reference": booking.reference},
        description=f"{company.name} · booking {booking.reference}",
        receipt_email=booking.customer_email,
        idempotency_key=f"booking-intent-{booking.id}",
    )
    payment = Payment(
        booking_id=booking.id,
        provider="stripe",
        provider_payment_id=intent.id,
        amount_cents=booking.price_cents,
        refunded_cents=0,
        currency=booking.currency,
        state=PaymentState.REQUIRES_PAYMENT,
    )
    session.add(payment)
    await session.flush()
    return _sheet(payment, intent.client_secret)


async def _latest_payment(session: AsyncSession, booking_id: uuid.UUID) -> Payment | None:
    return await session.scalar(
        select(Payment).where(Payment.booking_id == booking_id).order_by(Payment.created_at.desc()).limit(1)
    )


async def payment_sheet_for(session: AsyncSession, booking: Booking) -> PaymentSheetOut | None:
    """Client secret to (re)open the payment sheet for a booking still waiting for payment."""
    if booking.status != BookingStatus.PENDING_PAYMENT or (
        booking.hold_expires_at is not None and booking.hold_expires_at <= utcnow()
    ):
        return None
    payment = await _latest_payment(session, booking.id)
    if payment is None or payment.state not in (PaymentState.REQUIRES_PAYMENT, PaymentState.FAILED):
        return None
    secret = await get_payment_gateway().get_client_secret(payment.provider_payment_id)
    return _sheet(payment, secret)


async def resume_payment(session: AsyncSession, booking: Booking) -> PaymentSheetOut:
    sheet = await payment_sheet_for(session, booking)
    if sheet is None:
        raise Conflict("This booking is no longer waiting for payment", code="payment_not_pending")
    return sheet


async def settle_cancellation(session: AsyncSession, booking: Booking) -> None:
    """Refund what is left of a paid booking, or void an unfinished payment. A booking the venue
    already refunded in part (from the Stripe dashboard) gets the rest back."""
    payment = await _latest_payment(session, booking.id)
    if payment is None:
        return
    gateway = get_payment_gateway()
    if payment.state in (PaymentState.SUCCEEDED, PaymentState.PARTIALLY_REFUNDED):
        refundable = payment.amount_cents - payment.refunded_cents
        if refundable > 0:
            await gateway.refund(
                payment.provider_payment_id,
                refundable,
                idempotency_key=f"refund-{payment.id}-{payment.refunded_cents}",
            )
        payment.refunded_cents = payment.amount_cents
        payment.state = PaymentState.REFUNDED
        booking.payment_status = PaymentStatus.REFUNDED
    elif payment.state in (PaymentState.REQUIRES_PAYMENT, PaymentState.FAILED):
        await gateway.cancel_payment_intent(payment.provider_payment_id)
        payment.state = PaymentState.CANCELED


# --- Webhooks ------------------------------------------------------------------------------------


async def handle_webhook(session: AsyncSession, event: WebhookEvent) -> None:
    inserted = await session.scalar(
        insert(ProcessedWebhookEvent)
        .values(event_id=event.id, event_type=event.type)
        .on_conflict_do_nothing()
        .returning(ProcessedWebhookEvent.event_id)
    )
    if inserted is None:
        return  # duplicate delivery

    handler = {
        "payment_intent.succeeded": _on_payment_succeeded,
        "payment_intent.payment_failed": _on_payment_failed,
        "payment_intent.canceled": _on_payment_canceled,
        "charge.refunded": _on_charge_refunded,
        "account.updated": _on_account_updated,
    }.get(event.type)
    if handler is not None:
        await handler(session, event.data)


async def _payment_and_booking(session: AsyncSession, intent_id: str) -> tuple[Payment, Booking] | None:
    payment = await session.scalar(select(Payment).where(Payment.provider_payment_id == intent_id).with_for_update())
    if payment is None:
        logger.warning("Webhook for unknown payment intent %s", intent_id)
        return None
    booking = await session.scalar(
        select(Booking)
        .where(Booking.id == payment.booking_id)
        .options(selectinload(Booking.company))
        .with_for_update(of=Booking)
    )
    assert booking is not None
    return payment, booking


async def _on_payment_succeeded(session: AsyncSession, data: dict) -> None:  # type: ignore[type-arg]
    found = await _payment_and_booking(session, str(data.get("id")))
    if found is None:
        return
    payment, booking = found
    if int(data.get("amount_received", 0)) != payment.amount_cents:
        logger.error("Amount mismatch for payment %s", payment.id)
        return
    payment.state = PaymentState.SUCCEEDED
    booking.payment_status = PaymentStatus.PAID

    if booking.status == BookingStatus.CONFIRMED:
        return
    if booking.status in (BookingStatus.PENDING_PAYMENT, BookingStatus.EXPIRED):
        # Paid just after the hold ran out: confirm if the slot is still free, otherwise refund.
        taken = await busy_ranges(session, booking.field_id, booking.start_at, booking.end_at, exclude_id=booking.id)
        if not taken:
            try:
                async with session.begin_nested():
                    booking.status = BookingStatus.CONFIRMED
                    booking.hold_expires_at = None
                    await session.flush()
                await _notify_confirmed(session, booking)
                return
            except IntegrityError:  # lost a race with a concurrent booking
                await session.refresh(booking)
                await session.refresh(payment)
        booking.status = BookingStatus.EXPIRED
        logger.info("Slot taken before late payment for booking %s; refunding", booking.id)
    # Booking cancelled/expired and slot gone: give the money back.
    await get_payment_gateway().refund(payment.provider_payment_id, None, idempotency_key=f"refund-{payment.id}")
    payment.refunded_cents = payment.amount_cents
    payment.state = PaymentState.REFUNDED
    booking.payment_status = PaymentStatus.REFUNDED


async def _on_payment_failed(session: AsyncSession, data: dict) -> None:  # type: ignore[type-arg]
    found = await _payment_and_booking(session, str(data.get("id")))
    if found is None:
        return
    payment, _ = found
    if payment.state == PaymentState.REQUIRES_PAYMENT:
        payment.state = PaymentState.FAILED
        error = data.get("last_payment_error") or {}
        payment.failure_message = str(error.get("message", ""))[:300] or None


async def _on_payment_canceled(session: AsyncSession, data: dict) -> None:  # type: ignore[type-arg]
    found = await _payment_and_booking(session, str(data.get("id")))
    if found is None:
        return
    payment, booking = found
    payment.state = PaymentState.CANCELED
    if booking.status == BookingStatus.PENDING_PAYMENT:
        booking.status = BookingStatus.EXPIRED


async def _on_charge_refunded(session: AsyncSession, data: dict) -> None:  # type: ignore[type-arg]
    intent_id = data.get("payment_intent")
    if not intent_id:
        return
    found = await _payment_and_booking(session, str(intent_id))
    if found is None:
        return
    payment, booking = found
    payment.refunded_cents = int(data.get("amount_refunded", payment.refunded_cents))
    if payment.refunded_cents >= payment.amount_cents:
        payment.state = PaymentState.REFUNDED
        booking.payment_status = PaymentStatus.REFUNDED
    elif payment.refunded_cents > 0:
        payment.state = PaymentState.PARTIALLY_REFUNDED


async def _on_account_updated(session: AsyncSession, data: dict) -> None:  # type: ignore[type-arg]
    company = await session.scalar(select(Company).where(Company.stripe_account_id == str(data.get("id"))))
    if company is not None:
        was_enabled = company.stripe_charges_enabled
        company.stripe_charges_enabled = bool(data.get("charges_enabled"))
        if company.stripe_charges_enabled and not was_enabled:
            from app.modules.notifications import events as push_events

            await push_events.payouts_ready(session, company)


async def _notify_confirmed(session: AsyncSession, booking: Booking) -> None:
    from app.modules.bookings.notifications import booking_confirmed_emails

    await booking_confirmed_emails(session, booking.id)


# --- Stripe Connect onboarding for companies -----------------------------------------------------


async def onboarding_link(session: AsyncSession, company: Company, owner_email: str) -> str:
    gateway = get_payment_gateway()
    if company.stripe_account_id is None:
        company.stripe_account_id = await gateway.create_connected_account(
            email=company.email or owner_email, country=company.country, business_name=company.name
        )
        await session.flush()
    base = get_settings().public_base_url + get_settings().api_prefix
    return await gateway.create_onboarding_link(
        company.stripe_account_id,
        refresh_url=f"{base}/payments/stripe/onboarding/refresh",
        return_url=f"{base}/payments/stripe/onboarding/return",
    )


async def refresh_account_status(session: AsyncSession, company: Company) -> bool:
    if company.stripe_account_id is None:
        return False
    company.stripe_charges_enabled = await get_payment_gateway().get_account_charges_enabled(company.stripe_account_id)
    await session.flush()
    return company.stripe_charges_enabled
