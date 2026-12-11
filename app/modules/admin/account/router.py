import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Request, status

from app.api.deps import SessionDep
from app.core.rate_limit import RateLimit
from app.modules.admin.account import service
from app.modules.admin.account.schemas import AdminSessionOut, PasswordChangeIn
from app.modules.admin.auth.schemas import RecoveryCodesOut
from app.modules.admin.deps import AdminContext, CurrentAdmin, require

router = APIRouter(prefix="/account", tags=["admin · my account"])


@router.post(
    "/password",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(RateLimit("admin_password", limit=5, window_seconds=900))],
)
async def change_password(request: Request, data: PasswordChangeIn, ctx: CurrentAdmin, session: SessionDep) -> None:
    await service.change_password(session, request, ctx, data.current_password, data.new_password)


@router.get("/sessions", response_model=list[AdminSessionOut])
async def list_sessions(ctx: CurrentAdmin, session: SessionDep) -> list[AdminSessionOut]:
    return await service.list_sessions(session, ctx)


@router.delete("/sessions/{session_id}", status_code=status.HTTP_204_NO_CONTENT)
async def end_session(request: Request, session_id: uuid.UUID, ctx: CurrentAdmin, session: SessionDep) -> None:
    await service.end_session(session, request, ctx, session_id)


@router.post("/recovery-codes", response_model=RecoveryCodesOut)
async def renew_recovery_codes(
    request: Request, ctx: Annotated[AdminContext, require(None, step_up=True)], session: SessionDep
) -> RecoveryCodesOut:
    return RecoveryCodesOut(recovery_codes=await service.renew_recovery_codes(session, request, ctx))
