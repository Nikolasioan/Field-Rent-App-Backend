import uuid
from typing import Annotated

from fastapi import APIRouter, Query, Request

from app.api.deps import SessionDep
from app.core.schemas import Page
from app.modules.admin.deps import AdminContext, require
from app.modules.admin.permissions import Permission
from app.modules.admin.venues import service
from app.modules.admin.venues.schemas import (
    CheckedIn,
    VenueDetailOut,
    VenueFilters,
    VenueItemOut,
    VenueReinstateIn,
    VenueSuspendIn,
)

router = APIRouter(prefix="/venues", tags=["admin · venues"])

Viewer = Annotated[AdminContext, require(Permission.VIEW)]


@router.get("", response_model=Page[VenueItemOut])
async def list_venues(_: Viewer, filters: Annotated[VenueFilters, Query()], session: SessionDep) -> Page[VenueItemOut]:
    return await service.list_venues(session, filters)


@router.get("/{venue_id}", response_model=VenueDetailOut)
async def venue_detail(_: Viewer, venue_id: uuid.UUID, session: SessionDep) -> VenueDetailOut:
    return await service.venue_detail(session, venue_id)


@router.post("/{venue_id}/checked", response_model=VenueDetailOut)
async def mark_checked(
    request: Request,
    venue_id: uuid.UUID,
    data: CheckedIn,
    ctx: Annotated[AdminContext, require(Permission.MANAGE_VENUES)],
    session: SessionDep,
) -> VenueDetailOut:
    return await service.mark_checked(session, request, ctx, venue_id, data.note)


@router.post("/{venue_id}/suspend", response_model=VenueDetailOut)
async def suspend(
    request: Request,
    venue_id: uuid.UUID,
    data: VenueSuspendIn,
    ctx: Annotated[AdminContext, require(Permission.MANAGE_VENUES, step_up=True)],
    session: SessionDep,
) -> VenueDetailOut:
    return await service.suspend(
        session, request, ctx, venue_id, data.reason, cancel_upcoming=data.cancel_upcoming_bookings, notify=data.notify
    )


@router.post("/{venue_id}/reinstate", response_model=VenueDetailOut)
async def reinstate(
    request: Request,
    venue_id: uuid.UUID,
    data: VenueReinstateIn,
    ctx: Annotated[AdminContext, require(Permission.MANAGE_VENUES, step_up=True)],
    session: SessionDep,
) -> VenueDetailOut:
    return await service.reinstate(
        session, request, ctx, venue_id, data.reason, make_visible=data.make_visible, notify=data.notify
    )
