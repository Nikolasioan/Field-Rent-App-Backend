import uuid
from datetime import date
from typing import Annotated

from fastapi import APIRouter, Query, status
from pydantic import Field as PydField

from app.api.deps import CurrentOwner, OptionalUser, SessionDep
from app.core.schemas import RequestModel, ResponseModel
from app.modules.availability import service
from app.modules.availability.schemas import (
    DayAvailabilityOut,
    DaySummaryOut,
    ExceptionIn,
    ExceptionOut,
    RuleIn,
    RuleOut,
    ScheduleOut,
)
from app.modules.fields.service import get_owned_field, get_public_field

public_router = APIRouter(prefix="/fields/{field_id}/availability", tags=["availability"])
owner_router = APIRouter(prefix="/owner", tags=["owner · schedule"])


@public_router.get("", response_model=DayAvailabilityOut)
async def day_availability(
    field_id: uuid.UUID, day: Annotated[date, Query(alias="date")], session: SessionDep, user: OptionalUser
) -> DayAvailabilityOut:
    field = await get_public_field(session, field_id)
    return await service.get_day_availability(session, field, day, viewer=user, with_deals=True)


@public_router.get("/calendar", response_model=list[DaySummaryOut])
async def calendar(
    field_id: uuid.UUID,
    start: date,
    session: SessionDep,
    days: Annotated[int, Query(ge=1, le=service.MAX_CALENDAR_DAYS)] = 14,
) -> list[DaySummaryOut]:
    field = await get_public_field(session, field_id)
    return await service.get_calendar(session, field, start, days)


@owner_router.get("/fields/{field_id}/schedule", response_model=ScheduleOut)
async def get_schedule(field_id: uuid.UUID, owner: CurrentOwner, session: SessionDep) -> ScheduleOut:
    return await service.get_schedule(session, await get_owned_field(session, field_id, owner))


@owner_router.get("/fields/{field_id}/availability", response_model=DayAvailabilityOut)
async def owner_day_availability(
    field_id: uuid.UUID, day: Annotated[date, Query(alias="date")], owner: CurrentOwner, session: SessionDep
) -> DayAvailabilityOut:
    """Same as the public endpoint, but also works for hidden venues/fields (previews, manual bookings)."""
    field = await get_owned_field(session, field_id, owner)
    return await service.get_day_availability(session, field, day)


@owner_router.post("/fields/{field_id}/rules", response_model=RuleOut, status_code=status.HTTP_201_CREATED)
async def create_rule(field_id: uuid.UUID, data: RuleIn, owner: CurrentOwner, session: SessionDep) -> RuleOut:
    field = await get_owned_field(session, field_id, owner, for_update=True)
    return await service.create_rule(session, field, data)


@owner_router.put("/rules/{rule_id}", response_model=RuleOut)
async def update_rule(rule_id: uuid.UUID, data: RuleIn, owner: CurrentOwner, session: SessionDep) -> RuleOut:
    rule = await service.get_owned_rule(session, rule_id, owner)
    return await service.update_rule(session, rule, data)


@owner_router.delete("/rules/{rule_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_rule(rule_id: uuid.UUID, owner: CurrentOwner, session: SessionDep) -> None:
    await service.delete_rule(session, await service.get_owned_rule(session, rule_id, owner))


class CopyRulesRequest(RequestModel):
    target_field_ids: list[uuid.UUID] = PydField(min_length=1, max_length=50)
    replace_existing: bool = True


class CopyRulesResult(ResponseModel):
    copied: int


@owner_router.post("/fields/{field_id}/rules/copy", response_model=CopyRulesResult)
async def copy_rules(
    field_id: uuid.UUID, data: CopyRulesRequest, owner: CurrentOwner, session: SessionDep
) -> CopyRulesResult:
    source = await get_owned_field(session, field_id, owner)
    targets = [await get_owned_field(session, fid, owner, for_update=True) for fid in set(data.target_field_ids)]
    return CopyRulesResult(copied=await service.copy_rules(session, source, targets, data.replace_existing))


@owner_router.post("/fields/{field_id}/exceptions", response_model=ExceptionOut, status_code=status.HTTP_201_CREATED)
async def create_exception(
    field_id: uuid.UUID, data: ExceptionIn, owner: CurrentOwner, session: SessionDep
) -> ExceptionOut:
    field = await get_owned_field(session, field_id, owner, for_update=True)
    return await service.create_exception(session, field, data)


@owner_router.delete("/exceptions/{exception_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_exception(exception_id: uuid.UUID, owner: CurrentOwner, session: SessionDep) -> None:
    await service.delete_exception(session, exception_id, owner)
