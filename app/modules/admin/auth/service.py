"""Admin sign-in: password, then an authenticator code (or a one-time recovery code).

- Unknown emails, wrong passwords, unfinished or deactivated accounts and locked accounts all get
  the same answer, in the same time (the password hash is checked either way).
- Wrong passwords and wrong codes count together; after ADMIN_MAX_FAILED_ATTEMPTS in a row the
  account locks for ADMIN_LOCKOUT_MINUTES and its sessions end.
- Authenticator codes are single use (the last accepted time step is stored).
- Every success and failure goes to the audit log.
"""

from datetime import timedelta
from typing import Literal

from fastapi import Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.errors import Unauthorized, ValidationFailed
from app.core.rate_limit import client_ip
from app.core.security import hash_password, password_needs_rehash, verify_password
from app.core.time import utcnow
from app.modules.admin import emails
from app.modules.admin.audit import Action, record, record_now
from app.modules.admin.auth.schemas import ChallengeOut, SetupStartOut
from app.modules.admin.models import AdminAccount, AdminLoginChallenge, AdminSession
from app.modules.admin.security import totp
from app.modules.admin.security.keys import (
    decrypt_secret,
    encrypt_secret,
    generate_recovery_codes,
    hash_recovery_code,
    hash_token,
    looks_like_recovery_code,
    new_token,
)
from app.modules.admin.sessions import revoke_sessions, start_session

CHALLENGE_TTL = timedelta(minutes=5)
ISSUER = "SportSpot Admin"

SecondFactor = Literal["totp", "recovery"]


def normalize_email(email: str) -> str:
    return email.strip().lower()


def _invalid_credentials() -> Unauthorized:
    return Unauthorized("Incorrect email or password", code="invalid_credentials")


def is_locked(admin: AdminAccount) -> bool:
    return admin.locked_until is not None and admin.locked_until > utcnow()


async def register_failure(session: AsyncSession, admin: AdminAccount, request: Request, stage: str) -> None:
    """Count a wrong password or code, lock the account when there are too many, and commit at once:
    the request is about to fail, and the count must survive the rollback."""
    settings = get_settings()
    admin.failed_attempts += 1
    locked = admin.failed_attempts >= settings.admin_max_failed_attempts
    await record(
        session,
        Action.STEP_UP_FAILED if stage == "step_up" else Action.LOGIN_FAILED,
        request=request,
        admin=admin,
        target_type="admin",
        target_id=admin.id,
        target_label=admin.email,
        details={"stage": stage, "attempt": admin.failed_attempts},
    )
    if locked:
        admin.failed_attempts = 0
        admin.locked_until = utcnow() + timedelta(minutes=settings.admin_lockout_minutes)
        await revoke_sessions(session, admin.id)
        await record(
            session,
            Action.LOGIN_LOCKED,
            request=request,
            admin=admin,
            target_type="admin",
            target_id=admin.id,
            target_label=admin.email,
            details={"minutes": settings.admin_lockout_minutes},
        )
    await session.commit()


def check_second_factor(admin: AdminAccount, code: str, *, allow_recovery: bool) -> SecondFactor | None:
    """Consumes the code when it is right (the time step, or the recovery code, can't be used again)."""
    code = code.replace(" ", "").strip()
    if code.isdigit():
        if admin.totp_secret is None:
            return None
        secret = decrypt_secret(admin.totp_secret, account_id=str(admin.id))
        step = totp.verify(secret, code, last_used_step=admin.totp_last_step)
        if step is None:
            return None
        admin.totp_last_step = step
        return "totp"
    if allow_recovery and looks_like_recovery_code(code):
        hashed = hash_recovery_code(code)
        if hashed in admin.recovery_codes:
            admin.recovery_codes = [c for c in admin.recovery_codes if c != hashed]
            return "recovery"
    return None


# --- Step 1: password ---------------------------------------------------------------------------------


async def login(session: AsyncSession, request: Request, email: str, password: str) -> ChallengeOut:
    email = normalize_email(email)
    admin = await session.scalar(select(AdminAccount).where(AdminAccount.email == email).with_for_update())
    valid = verify_password(password, admin.password_hash if admin else None)  # runs even for unknown emails
    if admin is None:
        await record_now(Action.LOGIN_FAILED, request=request, admin_email=email, details={"stage": "password"})
        raise _invalid_credentials()
    if is_locked(admin) or not admin.is_active or not admin.is_set_up:
        state = "locked" if is_locked(admin) else ("inactive" if not admin.is_active else "not_set_up")
        await record_now(
            Action.LOGIN_FAILED, request=request, admin=admin, details={"stage": "password", "state": state}
        )
        raise _invalid_credentials()
    if not valid:
        await register_failure(session, admin, request, "password")
        raise _invalid_credentials()

    assert admin.password_hash is not None
    if password_needs_rehash(admin.password_hash):
        admin.password_hash = hash_password(password)
    token = new_token()
    session.add(
        AdminLoginChallenge(
            admin_id=admin.id,
            token_hash=hash_token(token),
            expires_at=utcnow() + CHALLENGE_TTL,
            ip=client_ip(request),
        )
    )
    await session.flush()
    return ChallengeOut(challenge_token=token, expires_in=int(CHALLENGE_TTL.total_seconds()))


# --- Step 2: authenticator or recovery code -----------------------------------------------------------


async def verify(
    session: AsyncSession, request: Request, challenge_token: str, code: str
) -> tuple[str, AdminSession, AdminAccount]:
    challenge = await session.scalar(
        select(AdminLoginChallenge)
        .where(AdminLoginChallenge.token_hash == hash_token(challenge_token))
        .with_for_update()
    )
    expired = Unauthorized("This sign-in has expired. Please start again.", code="challenge_expired")
    if challenge is None or challenge.used_at is not None or challenge.expires_at <= utcnow():
        raise expired
    # The code must be entered from where the password was.
    if challenge.ip != client_ip(request):
        raise expired
    admin = await session.get(AdminAccount, challenge.admin_id, with_for_update=True)
    if admin is None or not admin.is_active or not admin.is_set_up or is_locked(admin):
        challenge.used_at = utcnow()
        await session.commit()
        raise expired

    method = check_second_factor(admin, code, allow_recovery=True)
    if method is None:
        await register_failure(session, admin, request, "code")
        if is_locked(admin):
            challenge.used_at = utcnow()
            await session.commit()
            raise expired
        raise Unauthorized("That code isn't right. Try the newest one from your app.", code="invalid_code")

    now = utcnow()
    challenge.used_at = now
    admin.failed_attempts = 0
    admin.locked_until = None
    admin.last_login_at = now
    admin.last_login_ip = client_ip(request)
    token, row = await start_session(session, admin, request)
    await record(
        session,
        Action.LOGIN,
        request=request,
        admin=admin,
        target_type="admin",
        target_id=admin.id,
        target_label=admin.email,
        details={"method": method, "recovery_codes_left": len(admin.recovery_codes)},
    )
    if method == "recovery":
        await record(
            session,
            Action.RECOVERY_CODE_USED,
            request=request,
            admin=admin,
            target_type="admin",
            target_id=admin.id,
            target_label=admin.email,
        )
    emails.admin_signed_in(session, admin, client_ip(request), request.headers.get("user-agent"))
    return token, row, admin


# --- Sensitive actions: enter a code again ------------------------------------------------------------


async def step_up(session: AsyncSession, request: Request, admin: AdminAccount, row: AdminSession, code: str) -> None:
    locked_admin = await session.get(AdminAccount, admin.id, with_for_update=True, populate_existing=True)
    assert locked_admin is not None
    if check_second_factor(locked_admin, code, allow_recovery=False) is None:
        await register_failure(session, locked_admin, request, "step_up")
        raise Unauthorized("That code isn't right. Try the newest one from your app.", code="invalid_code")
    locked_admin.failed_attempts = 0
    row.elevated_until = utcnow() + timedelta(minutes=get_settings().admin_step_up_minutes)
    await record(session, Action.STEP_UP, request=request, admin=locked_admin)


async def logout(session: AsyncSession, request: Request, admin: AdminAccount, row: AdminSession) -> None:
    row.revoked_at = utcnow()
    await record(session, Action.LOGOUT, request=request, admin=admin)


# --- Setting up from an invitation or a sign-in reset -------------------------------------------------


async def _admin_for_setup(session: AsyncSession, token: str) -> AdminAccount:
    admin = await session.scalar(
        select(AdminAccount).where(AdminAccount.setup_token_hash == hash_token(token)).with_for_update()
    )
    if admin is None or not admin.is_active or admin.setup_expires_at is None or admin.setup_expires_at <= utcnow():
        raise ValidationFailed(
            "This link has expired or was already used. Ask a super admin for a new one.", code="setup_link_invalid"
        )
    return admin


async def setup_start(session: AsyncSession, token: str) -> SetupStartOut:
    admin = await _admin_for_setup(session, token)
    secret = totp.generate_secret()
    admin.totp_pending_secret = encrypt_secret(secret, account_id=str(admin.id))
    return SetupStartOut(
        email=admin.email,
        full_name=admin.full_name,
        totp_secret=secret,
        otpauth_uri=totp.provisioning_uri(secret, admin.email, ISSUER),
    )


def check_password_policy(admin: AdminAccount, password: str) -> None:
    lowered = password.lower()
    if lowered == admin.email or admin.email.split("@")[0] in lowered:
        raise ValidationFailed("Don't use your email address in your password", code="weak_password")
    if len(set(password)) < 6:
        raise ValidationFailed("Use a less repetitive password", code="weak_password")


async def setup_complete(session: AsyncSession, request: Request, token: str, password: str, code: str) -> list[str]:
    admin = await _admin_for_setup(session, token)
    if admin.totp_pending_secret is None:
        raise ValidationFailed("Start again from the link", code="setup_not_started")
    check_password_policy(admin, password)
    secret = decrypt_secret(admin.totp_pending_secret, account_id=str(admin.id))
    step = totp.verify(secret, code.replace(" ", ""), last_used_step=None)
    if step is None:
        raise ValidationFailed(
            "That code isn't right. Check your phone's clock and try the newest code.", code="invalid_code"
        )
    now = utcnow()
    codes = generate_recovery_codes()
    admin.password_hash = hash_password(password)
    admin.password_changed_at = now
    admin.totp_secret = admin.totp_pending_secret
    admin.totp_pending_secret = None
    admin.totp_last_step = step
    admin.recovery_codes = [hash_recovery_code(c) for c in codes]
    admin.setup_token_hash = None
    admin.setup_expires_at = None
    admin.failed_attempts = 0
    admin.locked_until = None
    await revoke_sessions(session, admin.id)
    await record(
        session,
        Action.SETUP_COMPLETED,
        request=request,
        admin=admin,
        target_type="admin",
        target_id=admin.id,
        target_label=admin.email,
    )
    return codes
