"""Sign-in, sign-out, the current session, step-up and account setup."""

from fastapi import APIRouter, Depends, Request, Response, status

from app.api.deps import SessionDep
from app.core.config import get_settings
from app.core.rate_limit import RateLimit
from app.modules.admin.auth import service
from app.modules.admin.auth.schemas import (
    ChallengeOut,
    CodeIn,
    LoginIn,
    RecoveryCodesOut,
    SessionOut,
    SetupCompleteIn,
    SetupStartIn,
    SetupStartOut,
    StepUpOut,
    VerifyIn,
)
from app.modules.admin.cookies import clear_session_cookie, set_session_cookie
from app.modules.admin.deps import CurrentAdmin
from app.modules.admin.models import AdminAccount, AdminSession
from app.modules.admin.permissions import permissions_for
from app.modules.admin.schemas import AdminOut
from app.modules.admin.security.keys import csrf_token_for

router = APIRouter(prefix="/auth", tags=["admin · sign-in"])


def session_out(admin: AdminAccount, row: AdminSession, csrf_token: str) -> SessionOut:
    return SessionOut(
        admin=AdminOut.model_validate(admin),
        permissions=sorted(permissions_for(admin.role)),
        csrf_token=csrf_token,
        idle_timeout_seconds=get_settings().admin_session_idle_minutes * 60,
        expires_at=row.expires_at,
        elevated_until=row.elevated_until,
        recovery_codes_left=len(admin.recovery_codes),
    )


@router.post(
    "/login",
    response_model=ChallengeOut,
    dependencies=[Depends(RateLimit("admin_login", limit=10, window_seconds=900))],
)
async def login(request: Request, data: LoginIn, session: SessionDep) -> ChallengeOut:
    return await service.login(session, request, data.email, data.password)


@router.post(
    "/verify",
    response_model=SessionOut,
    dependencies=[Depends(RateLimit("admin_verify", limit=10, window_seconds=900))],
)
async def verify(request: Request, response: Response, data: VerifyIn, session: SessionDep) -> SessionOut:
    token, row, admin = await service.verify(session, request, data.challenge_token, data.code)
    set_session_cookie(response, token)
    return session_out(admin, row, csrf_token_for(token))


@router.get("/session", response_model=SessionOut)
async def current_session(ctx: CurrentAdmin) -> SessionOut:
    return session_out(ctx.admin, ctx.session, ctx.csrf_token)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(request: Request, response: Response, ctx: CurrentAdmin, session: SessionDep) -> Response:
    await service.logout(session, request, ctx.admin, ctx.session)
    response.status_code = status.HTTP_204_NO_CONTENT
    clear_session_cookie(response)
    return response


@router.post(
    "/step-up",
    response_model=StepUpOut,
    dependencies=[Depends(RateLimit("admin_step_up", limit=10, window_seconds=900))],
)
async def step_up(request: Request, data: CodeIn, ctx: CurrentAdmin, session: SessionDep) -> StepUpOut:
    await service.step_up(session, request, ctx.admin, ctx.session, data.code)
    assert ctx.session.elevated_until is not None
    return StepUpOut(elevated_until=ctx.session.elevated_until)


@router.post(
    "/setup/start",
    response_model=SetupStartOut,
    dependencies=[Depends(RateLimit("admin_setup", limit=20, window_seconds=3600))],
)
async def setup_start(data: SetupStartIn, session: SessionDep) -> SetupStartOut:
    return await service.setup_start(session, data.token)


@router.post(
    "/setup/complete",
    response_model=RecoveryCodesOut,
    dependencies=[Depends(RateLimit("admin_setup", limit=20, window_seconds=3600))],
)
async def setup_complete(request: Request, data: SetupCompleteIn, session: SessionDep) -> RecoveryCodesOut:
    codes = await service.setup_complete(session, request, data.token, data.password, data.code)
    return RecoveryCodesOut(recovery_codes=codes)
