import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Request, status

from app.api.deps import CurrentUser, SessionDep, current_session_id
from app.core.integrity import RequireIntegrity
from app.core.rate_limit import RateLimit
from app.modules.auth import account, service
from app.modules.auth.models import AuthProvider
from app.modules.auth.providers import get_verifier, verify_facebook
from app.modules.auth.schemas import (
    ChangeEmailRequest,
    ChangePasswordRequest,
    ConfirmEmailChangeRequest,
    FacebookSignInRequest,
    ForgotPasswordRequest,
    GoogleSignInRequest,
    LinkFacebookRequest,
    LinkGoogleRequest,
    LoginRequest,
    LogoutRequest,
    RefreshRequest,
    RegisterRequest,
    ResetPasswordRequest,
    SessionOut,
    TokenResponse,
    VerifyEmailRequest,
)
from app.modules.users.schemas import UserOut

router = APIRouter(prefix="/auth", tags=["auth"])
# Account security of the signed-in user, next to the profile endpoints under /me.
account_router = APIRouter(prefix="/me", tags=["me"])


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


def _locale(accept_language: Annotated[str | None, Header()] = None) -> str:
    return service.pick_locale(accept_language)


Locale = Annotated[str, Depends(_locale)]


# --- Sign up / sign in ------------------------------------------------------------------------


@router.post(
    "/register",
    response_model=TokenResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(RateLimit("register", limit=5, window_seconds=3600)), Depends(RequireIntegrity("register"))],
)
async def register(data: RegisterRequest, session: SessionDep, locale: Locale) -> TokenResponse:
    return await service.register(session, data, locale)


@router.post(
    "/login",
    response_model=TokenResponse,
    dependencies=[Depends(_EmailRateLimit("login", limit=10, window_seconds=300)), Depends(RequireIntegrity("login"))],
)
async def login(data: LoginRequest, session: SessionDep, locale: Locale) -> TokenResponse:
    return await service.login(session, data.email, data.password, data.device_name, locale)


@router.post(
    "/google",
    response_model=TokenResponse,
    dependencies=[Depends(RateLimit("social", limit=20, window_seconds=300)), Depends(RequireIntegrity("google"))],
)
async def sign_in_with_google(data: GoogleSignInRequest, session: SessionDep, locale: Locale) -> TokenResponse:
    """Exchange a Google ID token (from Credential Manager) for a SportSpot session."""
    profile = await get_verifier(AuthProvider.GOOGLE).verify(data.id_token)
    return await service.social_sign_in(
        session,
        profile,
        account_type=data.account_type,
        accept_terms=data.accept_terms,
        device_name=data.device_name,
        locale=locale,
    )


@router.post(
    "/facebook",
    response_model=TokenResponse,
    dependencies=[Depends(RateLimit("social", limit=20, window_seconds=300)), Depends(RequireIntegrity("facebook"))],
)
async def sign_in_with_facebook(data: FacebookSignInRequest, session: SessionDep, locale: Locale) -> TokenResponse:
    """Exchange a Facebook user access token, or a Limited Login ID token (iOS), for a SportSpot session."""
    profile = await verify_facebook(access_token=data.access_token, id_token=data.id_token)
    return await service.social_sign_in(
        session,
        profile,
        account_type=data.account_type,
        accept_terms=data.accept_terms,
        device_name=data.device_name,
        locale=locale,
    )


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


# --- Email verification -----------------------------------------------------------------------


@router.post(
    "/email/verify",
    response_model=UserOut,
    dependencies=[Depends(RateLimit("verify_email", limit=10, window_seconds=900))],
)
async def verify_email(data: VerifyEmailRequest, user: CurrentUser, session: SessionDep) -> UserOut:
    return await service.verify_email(session, user, data.code)


@router.post(
    "/email/verify/resend",
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(RateLimit("verify_resend", limit=5, window_seconds=3600))],
)
async def resend_verification(user: CurrentUser, session: SessionDep) -> dict[str, str]:
    await service.send_verification_code(session, user)
    return {"message": "We sent you a new code."}


# --- Forgotten password -----------------------------------------------------------------------


@router.post(
    "/password/forgot",
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(_EmailRateLimit("forgot", limit=3, window_seconds=900)), Depends(RequireIntegrity("forgot"))],
)
async def forgot_password(data: ForgotPasswordRequest, session: SessionDep) -> dict[str, str]:
    await service.request_password_reset(session, data.email)
    return {"message": "If an account exists for this email, a reset code has been sent."}


@router.post(
    "/password/reset",
    response_model=TokenResponse,
    dependencies=[Depends(_EmailRateLimit("reset", limit=10, window_seconds=900)), Depends(RequireIntegrity("reset"))],
)
async def reset_password(data: ResetPasswordRequest, session: SessionDep) -> TokenResponse:
    return await service.reset_password(session, data.email, data.code, data.new_password, data.device_name)


# --- /me: password, email, linked accounts, devices -------------------------------------------

_sensitive = [Depends(RateLimit("account_security", limit=10, window_seconds=900))]


@account_router.post("/password", response_model=TokenResponse, dependencies=_sensitive)
async def change_password(data: ChangePasswordRequest, user: CurrentUser, session: SessionDep) -> TokenResponse:
    """Change or add the password. Signs out every other device and returns a new session for this one."""
    return await account.change_password(session, user, data.current_password, data.new_password, data.device_name)


@account_router.post("/email", status_code=status.HTTP_202_ACCEPTED, dependencies=_sensitive)
async def change_email(data: ChangeEmailRequest, user: CurrentUser, session: SessionDep) -> dict[str, str]:
    await account.request_email_change(session, user, data.new_email, data.password)
    return {"message": "We sent a code to your new email."}


@account_router.post("/email/confirm", response_model=UserOut, dependencies=_sensitive)
async def confirm_email_change(data: ConfirmEmailChangeRequest, user: CurrentUser, session: SessionDep) -> UserOut:
    return await account.confirm_email_change(session, user, data.code)


@account_router.post("/identities/google", response_model=UserOut, dependencies=_sensitive)
async def link_google(data: LinkGoogleRequest, user: CurrentUser, session: SessionDep) -> UserOut:
    profile = await get_verifier(AuthProvider.GOOGLE).verify(data.id_token)
    return await account.link_identity(session, user, profile)


@account_router.post("/identities/facebook", response_model=UserOut, dependencies=_sensitive)
async def link_facebook(data: LinkFacebookRequest, user: CurrentUser, session: SessionDep) -> UserOut:
    profile = await verify_facebook(access_token=data.access_token, id_token=data.id_token)
    return await account.link_identity(session, user, profile)


@account_router.delete("/identities/{provider}", response_model=UserOut, dependencies=_sensitive)
async def unlink(provider: AuthProvider, user: CurrentUser, session: SessionDep) -> UserOut:
    return await account.unlink_identity(session, user, provider)


@account_router.get("/sessions", response_model=list[SessionOut])
async def list_sessions(request: Request, user: CurrentUser, session: SessionDep) -> list[SessionOut]:
    return await account.list_sessions(session, user, current_session_id(request))


@account_router.post("/sessions/revoke-others", response_model=dict[str, int])
async def sign_out_other_devices(request: Request, user: CurrentUser, session: SessionDep) -> dict[str, int]:
    return {"revoked": await account.end_other_sessions(session, user, current_session_id(request))}


@account_router.delete("/sessions/{session_id}", status_code=status.HTTP_204_NO_CONTENT)
async def sign_out_device(session_id: uuid.UUID, user: CurrentUser, session: SessionDep) -> None:
    await account.end_session(session, user, session_id)
