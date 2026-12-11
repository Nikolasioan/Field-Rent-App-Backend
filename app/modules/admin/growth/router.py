from typing import Annotated

from fastapi import APIRouter, Query

from app.api.deps import SessionDep
from app.modules.admin.deps import AdminContext, require
from app.modules.admin.growth import service
from app.modules.admin.growth.schemas import GrowthOut
from app.modules.admin.permissions import Permission

router = APIRouter(prefix="/growth", tags=["admin · growth"])


@router.get("", response_model=GrowthOut)
async def growth(
    _: Annotated[AdminContext, require(Permission.VIEW)],
    session: SessionDep,
    days: Annotated[int, Query(ge=7, le=366)] = 30,
) -> GrowthOut:
    return await service.growth(session, days)
