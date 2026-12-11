import uuid
from typing import Annotated

from fastapi import APIRouter, Query, Request

from app.api.deps import SessionDep
from app.core.schemas import Page
from app.modules.admin.deps import AdminContext, require
from app.modules.admin.permissions import Permission
from app.modules.admin.schemas import ReasonIn
from app.modules.admin.users import service
from app.modules.admin.users.schemas import ReinstateIn, SuspendIn, UserDetailOut, UserFilters, UserItemOut

router = APIRouter(prefix="/users", tags=["admin · users"])

Viewer = Annotated[AdminContext, require(Permission.VIEW)]
Manager = Annotated[AdminContext, require(Permission.MANAGE_USERS, step_up=True)]


@router.get("", response_model=Page[UserItemOut])
async def list_users(_: Viewer, filters: Annotated[UserFilters, Query()], session: SessionDep) -> Page[UserItemOut]:
    return await service.list_users(session, filters)


@router.get("/{user_id}", response_model=UserDetailOut)
async def user_detail(_: Viewer, user_id: uuid.UUID, session: SessionDep) -> UserDetailOut:
    return await service.user_detail(session, user_id)


@router.post("/{user_id}/suspend", response_model=UserDetailOut)
async def suspend(
    request: Request, user_id: uuid.UUID, data: SuspendIn, ctx: Manager, session: SessionDep
) -> UserDetailOut:
    return await service.suspend(session, request, ctx, user_id, data.reason, data.notify)


@router.post("/{user_id}/reinstate", response_model=UserDetailOut)
async def reinstate(
    request: Request, user_id: uuid.UUID, data: ReinstateIn, ctx: Manager, session: SessionDep
) -> UserDetailOut:
    return await service.reinstate(session, request, ctx, user_id, data.reason, data.notify)


@router.post("/{user_id}/sign-out", response_model=UserDetailOut)
async def sign_out_everywhere(
    request: Request, user_id: uuid.UUID, data: ReasonIn, ctx: Manager, session: SessionDep
) -> UserDetailOut:
    return await service.sign_out_everywhere(session, request, ctx, user_id, data.reason)
