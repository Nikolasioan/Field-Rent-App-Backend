"""Registration, login, token rotation and password reset."""

import uuid
from datetime import timedelta

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.email import send_email
from app.core.errors import Conflict, Unauthorized, ValidationFailed
from app.core.security import (
    constant_time_equals,
    create_access_token,
    generate_numeric_code,
    generate_opaque_token,
    hash_code,
    hash_password,
    hash_token,
    password_needs_rehash,
    verify_password,
)
from app.core.time import utcnow
from app.modules.auth.models import PasswordResetCode, RefreshToken
from app.modules.auth.schemas import RegisterRequest, TokenResponse
from app.modules.users.models import User, UserRole
from app.modules.users.schemas import UserOut


def normalize_email(email: str) -> str:
    return email.strip().lower()


async def get_user_by_email(session: AsyncSession, email: str) -> User | None:
    return await session.scalar(select(User).where(User.email == normalize_email(email)))


async def register(session: AsyncSession, data: RegisterRequest) -> TokenResponse:
    email = normalize_email(data.email)
    if await get_user_by_email(session, email):
        raise Conflict("An account with this email already exists", code="email_taken")
    user = User(
        email=email,
        password_hash=hash_password(data.password),
        full_name=data.full_name,
        phone=data.phone,
        role=UserRole.OWNER if data.account_type == "owner" else UserRole.PLAYER,
        is_active=True,
        token_version=0,
    )
    session.add(user)
    try:
        await session.flush()
    except IntegrityError as exc:  # concurrent registration with the same email
        raise Conflict("An account with this email already exists", code="email_taken") from exc
    return await _issue_tokens(session, user, family_id=uuid.uuid4(), device_name=data.device_name)


async def login(session: AsyncSession, email: str, password: str, device_name: str | None) -> TokenResponse:
    user = await get_user_by_email(session, email)
    # verify_password runs even for unknown emails (dummy hash) so timing doesn't leak accounts.
    valid = verify_password(password, user.password_hash if user else None)
    if not user or not valid or not user.is_active:
        raise Unauthorized("Incorrect email or password", code="invalid_credentials")
    if password_needs_rehash(user.password_hash):
        user.password_hash = hash_password(password)
    user.last_login_at = utcnow()
    return await _issue_tokens(session, user, family_id=uuid.uuid4(), device_name=device_name)


async def refresh(session: AsyncSession, raw_token: str) -> TokenResponse:
    token = await session.scalar(
        select(RefreshToken).where(RefreshToken.token_hash == hash_token(raw_token)).with_for_update()
    )
    if token is None:
        raise Unauthorized("Invalid refresh token", code="invalid_token")
    if token.revoked_at is not None:
        # Reuse of a rotated token: assume theft and kill the whole session family.
        await _revoke_family(session, token.family_id)
        await session.commit()  # keep the revocation even though the request fails
        raise Unauthorized("Session expired, please sign in again", code="invalid_token")
    if token.expires_at <= utcnow():
        raise Unauthorized("Session expired, please sign in again", code="invalid_token")
    user = await session.get(User, token.user_id)
    if user is None or not user.is_active:
        raise Unauthorized("Invalid refresh token", code="invalid_token")

    response, new_token = await _create_tokens(session, user, family_id=token.family_id, device_name=token.device_name)
    token.revoked_at = utcnow()
    token.replaced_by_id = new_token.id
    return response


async def logout(session: AsyncSession, raw_token: str, all_devices: bool) -> None:
    token = await session.scalar(select(RefreshToken).where(RefreshToken.token_hash == hash_token(raw_token)))
    if token is None:
        return  # idempotent; do not reveal whether the token existed
    if all_devices:
        await revoke_all_sessions(session, token.user_id)
    else:
        await _revoke_family(session, token.family_id)


async def revoke_all_sessions(session: AsyncSession, user_id: uuid.UUID) -> None:
    await session.execute(
        update(RefreshToken)
        .where(RefreshToken.user_id == user_id, RefreshToken.revoked_at.is_(None))
        .values(revoked_at=utcnow())
    )
    await session.execute(update(User).where(User.id == user_id).values(token_version=User.token_version + 1))


async def request_password_reset(session: AsyncSession, email: str) -> None:
    """Always succeeds from the caller's point of view, so it can't be used to discover accounts."""
    settings = get_settings()
    user = await get_user_by_email(session, email)
    if user is None or not user.is_active:
        return
    # Invalidate previous codes
    await session.execute(
        update(PasswordResetCode)
        .where(PasswordResetCode.user_id == user.id, PasswordResetCode.used_at.is_(None))
        .values(used_at=utcnow())
    )
    code = generate_numeric_code()
    session.add(
        PasswordResetCode(
            user_id=user.id,
            code_hash=hash_code(code, str(user.id)),
            expires_at=utcnow() + timedelta(minutes=settings.password_reset_ttl_minutes),
            attempts=0,
        )
    )
    await send_email(
        user.email,
        "Your SportSpot password reset code",
        f"Hi {user.full_name},\n\nYour password reset code is {code}. "
        f"It expires in {settings.password_reset_ttl_minutes} minutes.\n\n"
        "If you didn't ask for this, you can ignore this email.",
    )


async def reset_password(session: AsyncSession, email: str, code: str, new_password: str) -> None:
    settings = get_settings()
    invalid = ValidationFailed("The code is invalid or has expired", code="invalid_reset_code")
    user = await get_user_by_email(session, email)
    if user is None:
        raise invalid
    reset = await session.scalar(
        select(PasswordResetCode)
        .where(PasswordResetCode.user_id == user.id, PasswordResetCode.used_at.is_(None))
        .order_by(PasswordResetCode.created_at.desc())
        .limit(1)
        .with_for_update()
    )
    if reset is None or reset.expires_at <= utcnow() or reset.attempts >= settings.password_reset_max_attempts:
        raise invalid
    if not constant_time_equals(reset.code_hash, hash_code(code, str(user.id))):
        reset.attempts += 1
        # Persist the failed attempt even though we raise (the request transaction rolls back).
        await session.commit()
        raise invalid
    reset.used_at = utcnow()
    user.password_hash = hash_password(new_password)
    await revoke_all_sessions(session, user.id)


async def _revoke_family(session: AsyncSession, family_id: uuid.UUID) -> None:
    await session.execute(
        update(RefreshToken)
        .where(RefreshToken.family_id == family_id, RefreshToken.revoked_at.is_(None))
        .values(revoked_at=utcnow())
    )


async def _issue_tokens(
    session: AsyncSession, user: User, *, family_id: uuid.UUID, device_name: str | None
) -> TokenResponse:
    response, _ = await _create_tokens(session, user, family_id=family_id, device_name=device_name)
    return response


async def _create_tokens(
    session: AsyncSession, user: User, *, family_id: uuid.UUID, device_name: str | None
) -> tuple[TokenResponse, RefreshToken]:
    settings = get_settings()
    await session.flush()
    await session.refresh(user)
    access, expires_in = create_access_token(user.id, user.role.value, user.token_version)
    raw_refresh = generate_opaque_token()
    token = RefreshToken(
        user_id=user.id,
        token_hash=hash_token(raw_refresh),
        family_id=family_id,
        expires_at=utcnow() + timedelta(days=settings.refresh_token_ttl_days),
        device_name=device_name,
    )
    session.add(token)
    await session.flush()
    response = TokenResponse(
        access_token=access, refresh_token=raw_refresh, expires_in=expires_in, user=UserOut.model_validate(user)
    )
    return response, token
