"""Periodic maintenance: release slots held by payments that were never completed."""

import asyncio
import logging

from sqlalchemy import select

from app.core.database import SessionFactory
from app.core.time import utcnow
from app.modules.bookings.models import Booking, BookingStatus
from app.modules.payments.models import Payment, PaymentState

logger = logging.getLogger(__name__)


async def expire_stale_holds() -> int:
    async with SessionFactory() as session, session.begin():
        bookings = (
            await session.scalars(
                select(Booking)
                .where(Booking.status == BookingStatus.PENDING_PAYMENT, Booking.hold_expires_at <= utcnow())
                .with_for_update(skip_locked=True)  # safe with several API workers
                .limit(200)
            )
        ).all()
        intents: list[str] = []
        for booking in bookings:
            booking.status = BookingStatus.EXPIRED
            payment = await session.scalar(
                select(Payment).where(
                    Payment.booking_id == booking.id,
                    Payment.state.in_([PaymentState.REQUIRES_PAYMENT, PaymentState.FAILED]),
                )
            )
            if payment is not None:
                intents.append(payment.provider_payment_id)
    if intents:
        from app.modules.payments.gateway import get_payment_gateway

        gateway = get_payment_gateway()
        for intent_id in intents:
            await gateway.cancel_payment_intent(intent_id)
    return len(bookings)


async def run_periodically(interval_seconds: int = 60) -> None:
    while True:
        try:
            expired = await expire_stale_holds()
            if expired:
                logger.info("Expired %d unpaid booking holds", expired)
        except Exception:
            logger.exception("Hold expiry job failed")
        await asyncio.sleep(interval_seconds)
