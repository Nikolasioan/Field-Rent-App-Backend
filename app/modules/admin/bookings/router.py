import uuid
from typing import Annotated

from fastapi import APIRouter, Query, Request

from app.api.deps import SessionDep
from app.core.schemas import Page
from app.modules.admin.bookings import service
from app.modules.admin.bookings.schemas import (
    AdminCancelIn,
    BookingDetailOut,
    BookingFilters,
    BookingItemOut,
    PaymentFilters,
    PaymentItemOut,
    RefundIn,
)
from app.modules.admin.deps import AdminContext, require
from app.modules.admin.permissions import Permission

router = APIRouter(tags=["admin · bookings and payments"])

Viewer = Annotated[AdminContext, require(Permission.VIEW)]


@router.get("/bookings", response_model=Page[BookingItemOut])
async def list_bookings(
    _: Viewer, filters: Annotated[BookingFilters, Query()], session: SessionDep
) -> Page[BookingItemOut]:
    return await service.list_bookings(session, filters)


@router.get("/bookings/{booking_id}", response_model=BookingDetailOut)
async def booking_detail(_: Viewer, booking_id: uuid.UUID, session: SessionDep) -> BookingDetailOut:
    return await service.booking_detail(session, booking_id)


@router.post("/bookings/{booking_id}/cancel", response_model=BookingDetailOut)
async def cancel_booking(
    request: Request,
    booking_id: uuid.UUID,
    data: AdminCancelIn,
    ctx: Annotated[AdminContext, require(Permission.MANAGE_BOOKINGS, step_up=True)],
    session: SessionDep,
) -> BookingDetailOut:
    return await service.cancel(session, request, ctx, booking_id, data.reason)


@router.post("/bookings/{booking_id}/refund", response_model=BookingDetailOut)
async def refund(
    request: Request,
    booking_id: uuid.UUID,
    data: RefundIn,
    ctx: Annotated[AdminContext, require(Permission.REFUND, step_up=True)],
    session: SessionDep,
) -> BookingDetailOut:
    return await service.refund(session, request, ctx, booking_id, data.amount_cents, data.reason)


@router.get("/payments", response_model=Page[PaymentItemOut])
async def list_payments(
    _: Viewer, filters: Annotated[PaymentFilters, Query()], session: SessionDep
) -> Page[PaymentItemOut]:
    return await service.list_payments(session, filters)
