import uuid
from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Query, status

from app.api.deps import CurrentOwner, CurrentUser, Pagination, SessionDep, VerifiedUser
from app.core.integrity import RequireIntegrity
from app.core.rate_limit import RateLimit
from app.core.schemas import Page
from app.modules.bookings import service
from app.modules.bookings.dashboard import company_dashboard
from app.modules.bookings.schemas import (
    BookingCreate,
    BookingCreatedOut,
    BookingOut,
    BookingScope,
    CancelRequest,
    DashboardOut,
    OwnerBookingCreate,
    OwnerBookingOut,
    OwnerBookingsQuery,
    OwnerBookingUpdate,
    OwnerCancelRequest,
    PaymentSheetOut,
)
from app.modules.companies.service import get_owned_company
from app.modules.payments import service as payments

router = APIRouter(prefix="/bookings", tags=["bookings"])
owner_router = APIRouter(prefix="/owner", tags=["owner · bookings"])

IdempotencyKey = Annotated[
    str | None, Header(alias="Idempotency-Key", min_length=8, max_length=64, pattern=r"^[A-Za-z0-9\-_]+$")
]


@router.post(
    "",
    response_model=BookingCreatedOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=[
        Depends(RateLimit("booking_create", limit=20, window_seconds=3600)),
        Depends(RequireIntegrity("booking")),
    ],
)
async def create_booking(
    data: BookingCreate, user: VerifiedUser, session: SessionDep, idempotency_key: IdempotencyKey = None
) -> BookingCreatedOut:
    return await service.create_booking(session, user, data, idempotency_key)


@router.get("", response_model=Page[BookingOut])
async def my_bookings(
    user: CurrentUser, session: SessionDep, page: Pagination, scope: BookingScope = BookingScope.UPCOMING
) -> Page[BookingOut]:
    return await service.list_my_bookings(session, user, scope, page)


@router.get("/{booking_id}", response_model=BookingOut)
async def get_booking(booking_id: uuid.UUID, user: CurrentUser, session: SessionDep) -> BookingOut:
    return service.booking_out(await service.get_my_booking(session, user, booking_id), user)


@router.post("/{booking_id}/cancel", response_model=BookingOut)
async def cancel_booking(
    booking_id: uuid.UUID, data: CancelRequest, user: CurrentUser, session: SessionDep
) -> BookingOut:
    return await service.cancel_by_player(session, user, booking_id, data.reason)


@router.post("/{booking_id}/payment", response_model=PaymentSheetOut)
async def resume_payment(booking_id: uuid.UUID, user: CurrentUser, session: SessionDep) -> PaymentSheetOut:
    """Reopen the payment sheet for a booking still waiting for payment (e.g. after the app closed)."""
    booking = await service.get_my_booking(session, user, booking_id)
    return await payments.resume_payment(session, booking)


# --- Company side ---------------------------------------------------------------------------------


@owner_router.get("/companies/{company_id}/bookings", response_model=list[OwnerBookingOut])
async def company_bookings(
    company_id: uuid.UUID,
    owner: CurrentOwner,
    session: SessionDep,
    date_from: date,
    date_to: date,
    field_id: uuid.UUID | None = None,
    include_cancelled: Annotated[bool, Query()] = False,
) -> list[OwnerBookingOut]:
    company = await get_owned_company(session, company_id, owner)
    query = OwnerBookingsQuery(
        date_from=date_from, date_to=date_to, field_id=field_id, include_cancelled=include_cancelled
    )
    return await service.list_company_bookings(session, company, query)


@owner_router.post("/fields/{field_id}/bookings", response_model=OwnerBookingOut, status_code=status.HTTP_201_CREATED)
async def create_manual_booking(
    field_id: uuid.UUID, data: OwnerBookingCreate, owner: CurrentOwner, session: SessionDep
) -> OwnerBookingOut:
    return await service.create_owner_booking(session, owner, field_id, data)


@owner_router.get("/bookings/{booking_id}", response_model=OwnerBookingOut)
async def get_company_booking(booking_id: uuid.UUID, owner: CurrentOwner, session: SessionDep) -> OwnerBookingOut:
    return service.owner_booking_out(await service.get_owned_booking(session, owner, booking_id))


@owner_router.patch("/bookings/{booking_id}", response_model=OwnerBookingOut)
async def update_company_booking(
    booking_id: uuid.UUID, data: OwnerBookingUpdate, owner: CurrentOwner, session: SessionDep
) -> OwnerBookingOut:
    return await service.update_internal_notes(session, owner, booking_id, data.internal_notes)


@owner_router.post("/bookings/{booking_id}/cancel", response_model=OwnerBookingOut)
async def cancel_company_booking(
    booking_id: uuid.UUID, data: OwnerCancelRequest, owner: CurrentOwner, session: SessionDep
) -> OwnerBookingOut:
    return await service.cancel_by_company(session, owner, booking_id, data.reason)


@owner_router.post("/bookings/{booking_id}/paid", response_model=OwnerBookingOut)
async def mark_booking_paid(booking_id: uuid.UUID, owner: CurrentOwner, session: SessionDep) -> OwnerBookingOut:
    return await service.mark_paid(session, owner, booking_id, True)


@owner_router.delete("/bookings/{booking_id}/paid", response_model=OwnerBookingOut)
async def mark_booking_unpaid(booking_id: uuid.UUID, owner: CurrentOwner, session: SessionDep) -> OwnerBookingOut:
    return await service.mark_paid(session, owner, booking_id, False)


@owner_router.get("/companies/{company_id}/dashboard", response_model=DashboardOut)
async def dashboard(company_id: uuid.UUID, owner: CurrentOwner, session: SessionDep) -> DashboardOut:
    return await company_dashboard(session, await get_owned_company(session, company_id, owner))
