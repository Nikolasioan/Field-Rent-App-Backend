"""Finding bookings and payments, cancelling bookings and refunding card payments."""

import uuid
from datetime import UTC, datetime, time, timedelta
from typing import Any

from fastapi import Request
from sqlalchemy import Select, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload

from app.core.errors import Conflict, NotFound, ValidationFailed
from app.core.schemas import Page
from app.core.time import utcnow
from app.modules.admin.audit import Action, record
from app.modules.admin.bookings.schemas import (
    BookingDetailOut,
    BookingFilters,
    BookingItemOut,
    PaymentFilters,
    PaymentItemOut,
    PaymentOut,
)
from app.modules.admin.deps import AdminContext
from app.modules.admin.query import contains_any, count, page_of
from app.modules.bookings import service as bookings
from app.modules.bookings.models import ACTIVE_BOOKING_STATUSES, Booking, PaymentStatus
from app.modules.companies.models import Company
from app.modules.payments.gateway import get_payment_gateway
from app.modules.payments.models import Payment, PaymentState
from app.modules.users.models import User

REFUNDABLE_STATES = (PaymentState.SUCCEEDED, PaymentState.PARTIALLY_REFUNDED)


def _day_start(day: Any) -> datetime:
    return datetime.combine(day, time.min, tzinfo=UTC)


def booking_item(booking: Booking) -> BookingItemOut:
    return BookingItemOut(
        id=booking.id,
        reference=booking.reference,
        company_id=booking.company_id,
        company_name=booking.company.name,
        field_name=booking.field.name,
        sport=booking.field.sport,
        timezone=booking.company.timezone,
        start_at=booking.start_at,
        end_at=booking.end_at,
        status=booking.status,
        source=booking.source,
        payment_method=booking.payment_method,
        payment_status=booking.payment_status,
        price_cents=booking.price_cents,
        currency=booking.currency,
        customer_name=booking.customer_name,
        customer_email=booking.customer_email,
        user_id=booking.user_id,
        no_show=booking.no_show,
        created_at=booking.created_at,
    )


def with_place(stmt: Select[Any]) -> Select[Any]:
    return stmt.options(joinedload(Booking.company), joinedload(Booking.field))


async def list_bookings(session: AsyncSession, filters: BookingFilters) -> Page[BookingItemOut]:
    page = filters.paging
    stmt = select(Booking)
    if filters.q:
        stmt = stmt.where(
            contains_any(
                filters.q, Booking.reference, Booking.customer_name, Booking.customer_email, Booking.customer_phone
            )
        )
    for column, value in (
        (Booking.status, filters.status),
        (Booking.payment_status, filters.payment_status),
        (Booking.payment_method, filters.payment_method),
        (Booking.source, filters.source),
        (Booking.company_id, filters.company_id),
        (Booking.user_id, filters.user_id),
    ):
        if value is not None:
            stmt = stmt.where(column == value)
    if filters.date_from:
        stmt = stmt.where(Booking.start_at >= _day_start(filters.date_from))
    if filters.date_to:
        stmt = stmt.where(Booking.start_at < _day_start(filters.date_to) + timedelta(days=1))
    total = await count(session, stmt)
    rows = (await session.scalars(page_of(with_place(stmt).order_by(Booking.start_at.desc(), Booking.id), page))).all()
    return Page(items=[booking_item(b) for b in rows], total=total, page=page.page, page_size=page.page_size)


async def recent_for_user(session: AsyncSession, user_id: uuid.UUID, limit: int = 10) -> list[BookingItemOut]:
    rows = (
        await session.scalars(
            with_place(select(Booking).where(Booking.user_id == user_id)).order_by(Booking.start_at.desc()).limit(limit)
        )
    ).all()
    return [booking_item(b) for b in rows]


def _refundable(payments: list[Payment]) -> tuple[Payment | None, int]:
    for payment in payments:  # newest first
        if payment.state in REFUNDABLE_STATES:
            return payment, payment.amount_cents - payment.refunded_cents
    return None, 0


async def _payments(session: AsyncSession, booking_id: uuid.UUID, *, lock: bool = False) -> list[Payment]:
    stmt = select(Payment).where(Payment.booking_id == booking_id).order_by(Payment.created_at.desc())
    if lock:
        stmt = stmt.with_for_update()
    return list((await session.scalars(stmt)).all())


async def booking_detail(session: AsyncSession, booking_id: uuid.UUID) -> BookingDetailOut:
    booking = await session.scalar(
        with_place(select(Booking).where(Booking.id == booking_id)).options(joinedload(Booking.promotion))
    )
    if booking is None:
        raise NotFound("Booking not found")
    owner = await session.get(User, booking.company.owner_id)
    payments = await _payments(session, booking.id)
    _, refundable = _refundable(payments)
    item = booking_item(booking)
    return BookingDetailOut(
        **item.model_dump(),
        field_id=booking.field_id,
        slot_count=booking.slot_count,
        customer_phone=booking.customer_phone,
        notes=booking.notes,
        discount_cents=booking.discount_cents,
        promotion_name=booking.promotion.name if booking.promotion else None,
        cancelled_at=booking.cancelled_at,
        cancelled_by=booking.cancelled_by,
        cancellation_reason=booking.cancellation_reason,
        hold_expires_at=booking.hold_expires_at,
        series_id=booking.series_id,
        owner_id=booking.company.owner_id,
        owner_name=owner.full_name if owner else "",
        company_phone=booking.company.phone,
        company_email=booking.company.email,
        payments=[PaymentOut.model_validate(p) for p in payments],
        refundable_cents=max(refundable, 0),
        can_cancel=booking.status in ACTIVE_BOOKING_STATUSES and booking.end_at >= utcnow(),
    )


async def cancel(
    session: AsyncSession, request: Request, ctx: AdminContext, booking_id: uuid.UUID, reason: str
) -> BookingDetailOut:
    booking = await bookings.cancel_by_platform(session, booking_id, reason)
    await record(
        session,
        Action.BOOKING_CANCELLED,
        request=request,
        admin=ctx.admin,
        target_type="booking",
        target_id=booking.id,
        target_label=booking.reference,
        reason=reason,
        details={"payment_status": booking.payment_status.value, "price_cents": booking.price_cents},
    )
    return await booking_detail(session, booking_id)


async def refund(
    session: AsyncSession,
    request: Request,
    ctx: AdminContext,
    booking_id: uuid.UUID,
    amount_cents: int | None,
    reason: str,
) -> BookingDetailOut:
    """Refund all or part of a card payment, whatever the booking's state (disputes, goodwill). The
    slot and the booking stay as they are: cancel the booking to free the slot."""
    booking = await session.scalar(select(Booking).where(Booking.id == booking_id).with_for_update())
    if booking is None:
        raise NotFound("Booking not found")
    payment, remaining = _refundable(await _payments(session, booking.id, lock=True))
    if payment is None or remaining <= 0:
        raise Conflict("Nothing left to refund on this booking", code="not_refundable")
    amount = amount_cents if amount_cents is not None else remaining
    if amount > remaining:
        raise ValidationFailed(
            f"At most {remaining / 100:.2f} {payment.currency.upper()} can be refunded",
            code="refund_too_large",
            details={"refundable_cents": remaining},
        )
    before = {"refunded_cents": payment.refunded_cents, "state": payment.state.value}
    await get_payment_gateway().refund(
        payment.provider_payment_id,
        amount,
        idempotency_key=f"admin-refund-{payment.id}-{payment.refunded_cents}-{amount}",
    )
    payment.refunded_cents += amount
    if payment.refunded_cents >= payment.amount_cents:
        payment.state = PaymentState.REFUNDED
        booking.payment_status = PaymentStatus.REFUNDED
    else:
        payment.state = PaymentState.PARTIALLY_REFUNDED
    await record(
        session,
        Action.PAYMENT_REFUNDED,
        request=request,
        admin=ctx.admin,
        target_type="booking",
        target_id=booking.id,
        target_label=booking.reference,
        reason=reason,
        details={
            "payment_id": str(payment.id),
            "provider_payment_id": payment.provider_payment_id,
            "amount_cents": amount,
            "currency": payment.currency,
            "before": before,
            "after": {"refunded_cents": payment.refunded_cents, "state": payment.state.value},
        },
    )
    await session.flush()
    return await booking_detail(session, booking_id)


async def list_payments(session: AsyncSession, filters: PaymentFilters) -> Page[PaymentItemOut]:
    page = filters.paging
    stmt = (
        select(Payment, Booking.reference, Booking.customer_name, Company.id, Company.name)
        .join(Booking, Booking.id == Payment.booking_id)
        .join(Company, Company.id == Booking.company_id)
    )
    if filters.q:
        stmt = stmt.where(
            contains_any(
                filters.q, Booking.reference, Payment.provider_payment_id, Booking.customer_name, Booking.customer_email
            )
        )
    if filters.state:
        stmt = stmt.where(Payment.state == filters.state)
    if filters.date_from:
        stmt = stmt.where(Payment.created_at >= _day_start(filters.date_from))
    if filters.date_to:
        stmt = stmt.where(Payment.created_at < _day_start(filters.date_to) + timedelta(days=1))
    total = await count(session, stmt)
    rows = (await session.execute(page_of(stmt.order_by(Payment.created_at.desc(), Payment.id), page))).all()
    items = [
        PaymentItemOut(
            **PaymentOut.model_validate(payment).model_dump(),
            booking_reference=reference,
            customer_name=customer,
            company_id=company_id,
            company_name=company_name,
        )
        for payment, reference, customer, company_id, company_name in rows
    ]
    return Page(items=items, total=total, page=page.page, page_size=page.page_size)
