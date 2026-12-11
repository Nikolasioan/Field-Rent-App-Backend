import uuid
from typing import Annotated

from fastapi import APIRouter, Request, status

from app.api.deps import SessionDep
from app.modules.admin.deps import AdminContext, require
from app.modules.admin.permissions import Permission
from app.modules.admin.schemas import ReasonIn
from app.modules.admin.team import service
from app.modules.admin.team.schemas import InviteIn, RoleIn, SetupLinkOut, TeamMemberOut

router = APIRouter(prefix="/admins", tags=["admin · team"])

Manager = Annotated[AdminContext, require(Permission.MANAGE_ADMINS)]
Sensitive = Annotated[AdminContext, require(Permission.MANAGE_ADMINS, step_up=True)]


@router.get("", response_model=list[TeamMemberOut])
async def list_admins(_: Manager, session: SessionDep) -> list[TeamMemberOut]:
    return await service.list_members(session)


@router.post("", response_model=SetupLinkOut, status_code=status.HTTP_201_CREATED)
async def invite(request: Request, data: InviteIn, ctx: Sensitive, session: SessionDep) -> SetupLinkOut:
    return await service.invite(session, request, ctx, data)


@router.post("/{admin_id}/role", response_model=TeamMemberOut)
async def change_role(
    request: Request, admin_id: uuid.UUID, data: RoleIn, ctx: Sensitive, session: SessionDep
) -> TeamMemberOut:
    return await service.change_role(session, request, ctx, admin_id, data.role, data.reason)


@router.post("/{admin_id}/deactivate", response_model=TeamMemberOut)
async def deactivate(
    request: Request, admin_id: uuid.UUID, data: ReasonIn, ctx: Sensitive, session: SessionDep
) -> TeamMemberOut:
    return await service.set_active(session, request, ctx, admin_id, False, data.reason)


@router.post("/{admin_id}/reactivate", response_model=TeamMemberOut)
async def reactivate(
    request: Request, admin_id: uuid.UUID, data: ReasonIn, ctx: Sensitive, session: SessionDep
) -> TeamMemberOut:
    return await service.set_active(session, request, ctx, admin_id, True, data.reason)


@router.post("/{admin_id}/reset-sign-in", response_model=SetupLinkOut)
async def reset_sign_in(
    request: Request, admin_id: uuid.UUID, data: ReasonIn, ctx: Sensitive, session: SessionDep
) -> SetupLinkOut:
    return await service.reset_sign_in(session, request, ctx, admin_id, data.reason)
