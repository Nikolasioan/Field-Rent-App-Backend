from typing import Annotated

from fastapi import APIRouter, Query

from app.api.deps import SessionDep
from app.core.schemas import Page
from app.modules.admin.audit_log import service
from app.modules.admin.audit_log.schemas import AuditEntryOut, AuditFilters
from app.modules.admin.deps import AdminContext, require
from app.modules.admin.permissions import Permission

router = APIRouter(prefix="/audit", tags=["admin · audit log"])


@router.get("", response_model=Page[AuditEntryOut])
async def list_entries(
    _: Annotated[AdminContext, require(Permission.VIEW_AUDIT)],
    filters: Annotated[AuditFilters, Query()],
    session: SessionDep,
) -> Page[AuditEntryOut]:
    return await service.list_entries(session, filters)
