import uuid
from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Query, Request, status

from app.api.deps import CurrentOwner, CurrentUser, Pagination, SessionDep, VerifiedUser
from app.core.integrity import RequireIntegrity
from app.core.rate_limit import RateLimit
from app.core.schemas import Page
from app.modules.bookings import manual, service
from app.modules.bookings.schemas import (
    BookingCreate,
    BookingCreatedOut,
    BookingOut,
    BookingScope,
    CancelRequest,
    CustomerOut,
    OwnerBookingCreate,
    OwnerBookingOut,
    OwnerBookingsQuery,
    OwnerBookingUpdate,
    OwnerCancelRequest,
    OwnerSeriesCreate,
    OwnerSeriesCreatedOut,
    PaymentSheetOut,
    SeriesPreviewOut,
)
from app.modules.companies.service import get_owned_company
from app.modules.payments import service as payments
from app.modules.promotions.guard import guarded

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
    request: Request,
    data: BookingCreate,
    user: VerifiedUser,
    session: SessionDep,
    idempotency_key: IdempotencyKey = None,
) -> BookingCreatedOut:
    return await guarded(
        request,
        data.promo_code is not None,
        lambda: service.create_booking(session, user, data, idempotency_key),
    )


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


@owner_router.get("/companies/{company_id}/bookings/unpaid", response_model=list[OwnerBookingOut])
async def unpaid_bookings(company_id: uuid.UUID, owner: CurrentOwner, session: SessionDep) -> list[OwnerBookingOut]:
    """Played, pay-at-the-venue bookings not marked paid yet (last 90 days): money to collect."""
    return await service.list_unpaid(session, await get_owned_company(session, company_id, owner))


@owner_router.get("/companies/{company_id}/customers", response_model=list[CustomerOut])
async def search_customers(
    company_id: uuid.UUID,
    owner: CurrentOwner,
    session: SessionDep,
    q: Annotated[str, Query(min_length=2, max_length=50)],
) -> list[CustomerOut]:
    company = await get_owned_company(session, company_id, owner)
    return await manual.search_customers(session, company, q.strip())


_manual_limit = Depends(RateLimit("owner_booking_create", limit=300, window_seconds=3600))


@owner_router.post(
    "/fields/{field_id}/bookings",
    response_model=OwnerBookingOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=[_manual_limit],
)
async def create_manual_booking(
    field_id: uuid.UUID, data: OwnerBookingCreate, owner: CurrentOwner, session: SessionDep
) -> OwnerBookingOut:
    return await manual.create_owner_booking(session, owner, field_id, data)


@owner_router.post("/fields/{field_id}/bookings/series/preview", response_model=SeriesPreviewOut)
async def preview_series(
    field_id: uuid.UUID, data: OwnerSeriesCreate, owner: CurrentOwner, session: SessionDep
) -> SeriesPreviewOut:
    """Which weeks are free, before creating a weekly series. Changes nothing."""
    return await manual.preview_series(session, owner, field_id, data)


@owner_router.post(
    "/fields/{field_id}/bookings/series",
    response_model=OwnerSeriesCreatedOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=[_manual_limit],
)
async def create_series(
    field_id: uuid.UUID, data: OwnerSeriesCreate, owner: CurrentOwner, session: SessionDep
) -> OwnerSeriesCreatedOut:
    return await manual.create_series(session, owner, field_id, data)


@owner_router.get("/bookings/{booking_id}", response_model=OwnerBookingOut)
async def get_company_booking(booking_id: uuid.UUID, owner: CurrentOwner, session: SessionDep) -> OwnerBookingOut:
    return await service.owner_booking_detail(session, await service.get_owned_booking(session, owner, booking_id))


@owner_router.patch("/bookings/{booking_id}", response_model=OwnerBookingOut)
async def update_company_booking(
    booking_id: uuid.UUID, data: OwnerBookingUpdate, owner: CurrentOwner, session: SessionDep
) -> OwnerBookingOut:
    return await service.update_owner_booking(session, owner, booking_id, data)


@owner_router.post("/bookings/{booking_id}/cancel", response_model=OwnerBookingOut)
async def cancel_company_booking(
    booking_id: uuid.UUID, data: OwnerCancelRequest, owner: CurrentOwner, session: SessionDep
) -> OwnerBookingOut:
    return await service.cancel_by_company(session, owner, booking_id, data.reason, data.scope)


@owner_router.post("/bookings/{booking_id}/paid", response_model=OwnerBookingOut)
async def mark_booking_paid(booking_id: uuid.UUID, owner: CurrentOwner, session: SessionDep) -> OwnerBookingOut:
    return await service.mark_paid(session, owner, booking_id, True)


@owner_router.delete("/bookings/{booking_id}/paid", response_model=OwnerBookingOut)
async def mark_booking_unpaid(booking_id: uuid.UUID, owner: CurrentOwner, session: SessionDep) -> OwnerBookingOut:
    return await service.mark_paid(session, owner, booking_id, False)


@owner_router.post("/bookings/{booking_id}/no-show", response_model=OwnerBookingOut)
async def mark_no_show(booking_id: uuid.UUID, owner: CurrentOwner, session: SessionDep) -> OwnerBookingOut:
    return await service.mark_no_show(session, owner, booking_id, True)


@owner_router.delete("/bookings/{booking_id}/no-show", response_model=OwnerBookingOut)
async def clear_no_show(booking_id: uuid.UUID, owner: CurrentOwner, session: SessionDep) -> OwnerBookingOut:
    return await service.mark_no_show(session, owner, booking_id, False)
