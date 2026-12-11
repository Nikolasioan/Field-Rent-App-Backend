from typing import Annotated

from fastapi import APIRouter, Query

from app.api.deps import SessionDep
from app.modules.admin.dashboard import service
from app.modules.admin.dashboard.schemas import DashboardOut
from app.modules.admin.deps import AdminContext, require
from app.modules.admin.permissions import Permission

router = APIRouter(prefix="/dashboard", tags=["admin · dashboard"])


@router.get("", response_model=DashboardOut)
async def dashboard(
    _: Annotated[AdminContext, require(Permission.VIEW)],
    session: SessionDep,
    days: Annotated[int, Query(ge=1, le=366)] = 30,
) -> DashboardOut:
    return await service.dashboard(session, days)
