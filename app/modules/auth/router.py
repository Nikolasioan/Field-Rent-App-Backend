from fastapi import APIRouter, Depends, Request, status

from app.api.deps import SessionDep
from app.core.rate_limit import RateLimit
from app.modules.auth import service
from app.modules.auth.schemas import (
    ForgotPasswordRequest,
    LoginRequest,
    LogoutRequest,
    RefreshRequest,
    RegisterRequest,
    ResetPasswordRequest,
    TokenResponse,
)

router = APIRouter(prefix="/auth", tags=["auth"])


async def _email_key(request: Request) -> str:
    """Rate-limit key per target email, so one account can't be brute-forced from many IPs."""
    try:
        body = await request.json()
        return str(body.get("email", "")).strip().lower()[:254]
    except Exception:
        return ""


class _EmailRateLimit(RateLimit):
    async def __call__(self, request: Request) -> None:
        await self.check(request, await _email_key(request))


@router.post(
    "/register",
    response_model=TokenResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(RateLimit("register", limit=5, window_seconds=3600))],
)
async def register(data: RegisterRequest, session: SessionDep) -> TokenResponse:
    return await service.register(session, data)


@router.post(
    "/login",
    response_model=TokenResponse,
    dependencies=[Depends(_EmailRateLimit("login", limit=10, window_seconds=300))],
)
async def login(data: LoginRequest, session: SessionDep) -> TokenResponse:
    return await service.login(session, data.email, data.password, data.device_name)


@router.post(
    "/refresh",
    response_model=TokenResponse,
    dependencies=[Depends(RateLimit("refresh", limit=30, window_seconds=300))],
)
async def refresh(data: RefreshRequest, session: SessionDep) -> TokenResponse:
    return await service.refresh(session, data.refresh_token)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(data: LogoutRequest, session: SessionDep) -> None:
    await service.logout(session, data.refresh_token, data.all_devices)


@router.post(
    "/password/forgot",
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(_EmailRateLimit("forgot", limit=3, window_seconds=900))],
)
async def forgot_password(data: ForgotPasswordRequest, session: SessionDep) -> dict[str, str]:
    await service.request_password_reset(session, data.email)
    return {"message": "If an account exists for this email, a reset code has been sent."}


@router.post(
    "/password/reset",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(_EmailRateLimit("reset", limit=10, window_seconds=900))],
)
async def reset_password(data: ResetPasswordRequest, session: SessionDep) -> None:
    await service.reset_password(session, data.email, data.code, data.new_password)
