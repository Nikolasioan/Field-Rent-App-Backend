"""Sign-up and sign-in (email + password, Google, Facebook), sessions, email verification and
password reset."""

import uuid
from datetime import datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.errors import Conflict, Forbidden, TooManyRequests, Unauthorized, ValidationFailed
from app.core.security import (
    create_access_token,
    generate_opaque_token,
    hash_password,
    hash_token,
    password_needs_rehash,
    verify_password,
)
from app.core.time import utcnow
from app.modules.auth import emails
from app.modules.auth.alerts import security_alert
from app.modules.auth.codes import InvalidCode, consume_code, issue_code
from app.modules.auth.models import AuthMethod, AuthProvider, CodePurpose, RefreshToken, SocialIdentity
from app.modules.auth.providers import ProviderProfile
from app.modules.auth.schemas import AccountType, RegisterRequest, TokenResponse
from app.modules.notifications import events as push_events
from app.modules.notifications.service import unbind_session_devices
from app.modules.users.models import SUPPORTED_LOCALES, User, UserRole
from app.modules.users.schemas import UserOut


def normalize_email(email: str) -> str:
    return email.strip().lower()


def pick_locale(accept_language: str | None) -> str:
    """First supported language in an Accept-Language header ("el-GR,el;q=0.9,en;q=0.8" -> "el")."""
    for part in (accept_language or "").split(","):
        language = part.split(";")[0].strip().split("-")[0].lower()
        if language in SUPPORTED_LOCALES:
            return language
    return "en"


async def get_user_by_email(session: AsyncSession, email: str) -> User | None:
    return await session.scalar(select(User).where(User.email == normalize_email(email)))


def _terms_acceptance() -> dict[str, object]:
    return {"terms_accepted_at": utcnow(), "terms_version": get_settings().legal_version}


# --- Email + password -----------------------------------------------------------------------------


async def register(session: AsyncSession, data: RegisterRequest, locale: str) -> TokenResponse:
    email = normalize_email(data.email)
    if await get_user_by_email(session, email):
        raise Conflict("An account with this email already exists", code="email_taken")
    user = User(
        email=email,
        password_hash=hash_password(data.password),
        full_name=data.full_name,
        phone=data.phone,
        role=_role(data.account_type),
        locale=locale,
        is_active=True,
        token_version=0,
        last_login_at=utcnow(),
        **_terms_acceptance(),
    )
    session.add(user)
    try:
        await session.flush()
    except IntegrityError as exc:  # concurrent registration with the same email
        raise Conflict("An account with this email already exists", code="email_taken") from exc
    await send_verification_code(session, user, enforce_cooldown=False)
    return await issue_session(session, user, AuthMethod.PASSWORD, data.device_name)


async def login(
    session: AsyncSession, email: str, password: str, device_name: str | None, locale: str
) -> TokenResponse:
    user = await get_user_by_email(session, email)
    # verify_password runs even for unknown emails and password-less accounts (dummy hash),
    # so response times don't reveal which emails are registered or how they sign in.
    valid = verify_password(password, user.password_hash if user else None)
    if user is not None and valid:
        _check_not_suspended(user)  # only after the right password: it reveals the account exists
    if not user or not valid or not user.is_active or user.password_hash is None:
        raise Unauthorized("Incorrect email or password", code="invalid_credentials")
    if password_needs_rehash(user.password_hash):
        user.password_hash = hash_password(password)
    user.last_login_at = utcnow()
    user.locale = locale
    await push_events.new_sign_in(session, user, device_name, user.last_login_at)
    return await issue_session(session, user, AuthMethod.PASSWORD, device_name)


# --- Google / Facebook ----------------------------------------------------------------------------


async def social_sign_in(
    session: AsyncSession,
    profile: ProviderProfile,
    *,
    account_type: AccountType,
    accept_terms: bool,
    device_name: str | None,
    locale: str,
) -> TokenResponse:
    """Sign in with a verified provider profile, creating or linking the account when needed.

    - Known provider account: sign in.
    - New provider account whose email matches an existing account:
      Google (email verified by Google) links automatically. If that existing account had never
      confirmed its email, its password is removed and its sessions ended: whoever registered the
      address before can't keep access to the real owner's account ("pre-hijacking").
      Facebook asks the person to sign in the usual way and connect Facebook from their settings.
    - Otherwise a new account is created with the email already verified, provided the person
      accepted the Terms of Service (the app shows them next to the Google and Facebook buttons).
    """
    method = AuthMethod(profile.provider.value)
    identity = await session.scalar(
        select(SocialIdentity).where(
            SocialIdentity.provider == profile.provider, SocialIdentity.subject == profile.subject
        )
    )
    now = utcnow()
    if identity is not None:
        user = await session.get(User, identity.user_id)
        if user is not None:
            _check_not_suspended(user)
        if user is None or not user.is_active:
            raise Unauthorized("This account is no longer active", code="account_inactive")
        identity.last_used_at = now
        if profile.email:
            identity.email = profile.email
        user.last_login_at = now
        user.locale = locale
        await push_events.new_sign_in(session, user, device_name, now)
        return await issue_session(session, user, method, device_name)

    if not profile.email or not profile.email_verified:
        raise ValidationFailed(
            "Your account doesn't share a confirmed email address. Sign up with your email instead.",
            code="provider_email_missing",
        )

    existing = await get_user_by_email(session, profile.email)
    if existing is not None:
        _check_not_suspended(existing)
        if not existing.is_active:
            raise Unauthorized("This account is no longer active", code="account_inactive")
        if profile.provider != AuthProvider.GOOGLE:
            raise Conflict(
                "You already have an account with this email. Sign in the way you usually do, then connect "
                f"{profile.provider.value.title()} in Sign-in & security.",
                code="account_exists",
            )
        if existing.email_verified_at is None:
            existing.password_hash = None
            await revoke_all_sessions(session, existing.id)
            existing.email_verified_at = now
        _attach_identity(existing, profile, now)
        existing.last_login_at = now
        existing.locale = locale
        await security_alert(session, existing, "provider_linked", detail=profile.provider.value)
        return await issue_session(session, existing, method, device_name)

    if not accept_terms:
        raise ValidationFailed(
            "You need to accept the Terms of Service to create an account", code="terms_not_accepted"
        )
    user = User(
        email=profile.email,
        password_hash=None,
        email_verified_at=now,
        full_name=_display_name(profile),
        role=_role(account_type),
        locale=locale,
        is_active=True,
        token_version=0,
        last_login_at=now,
        **_terms_acceptance(),
    )
    _attach_identity(user, profile, now)
    session.add(user)
    try:
        await session.flush()
    except IntegrityError as exc:  # the same sign-in submitted twice at once
        raise Conflict("Please try signing in again", code="sign_in_conflict") from exc
    response = await issue_session(session, user, method, device_name)
    response.is_new_user = True
    return response


def _check_not_suspended(user: User) -> None:
    if user.suspended_at is not None:
        raise Forbidden(
            "Your account is suspended. If you think this is a mistake, reply to the email we sent you.",
            code="account_suspended",
        )


def _attach_identity(user: User, profile: ProviderProfile, now: datetime) -> None:
    user.identities.append(
        SocialIdentity(provider=profile.provider, subject=profile.subject, email=profile.email, last_used_at=now)
    )


def _display_name(profile: ProviderProfile) -> str:
    name = (profile.name or "").strip()
    if not name and profile.email:
        name = profile.email.split("@")[0]
    return name[:100] or "SportSpot player"


def _role(account_type: AccountType) -> UserRole:
    return UserRole.OWNER if account_type == "owner" else UserRole.PLAYER


# --- Tokens and sessions --------------------------------------------------------------------------


async def refresh(session: AsyncSession, raw_token: str) -> TokenResponse:
    token = await session.scalar(
        select(RefreshToken).where(RefreshToken.token_hash == hash_token(raw_token)).with_for_update()
    )
    if token is None:
        raise Unauthorized("Invalid refresh token", code="invalid_token")
    if token.revoked_at is not None:
        # Reuse of a rotated token: assume theft and kill the whole session family.
        await revoke_session(session, token.family_id)
        await session.commit()  # keep the revocation even though the request fails
        raise Unauthorized("Session expired, please sign in again", code="invalid_token")
    if token.expires_at <= utcnow():
        raise Unauthorized("Session expired, please sign in again", code="invalid_token")
    user = await session.get(User, token.user_id)
    if user is None or not user.is_active:
        raise Unauthorized("Invalid refresh token", code="invalid_token")

    response, new_token = await _create_tokens(
        session,
        user,
        family_id=token.family_id,
        device_name=token.device_name,
        auth_method=token.auth_method,
        started_at=token.session_started_at or token.created_at,
    )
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
        await revoke_session(session, token.family_id)


async def revoke_all_sessions(session: AsyncSession, user_id: uuid.UUID) -> None:
    await session.execute(
        update(RefreshToken)
        .where(RefreshToken.user_id == user_id, RefreshToken.revoked_at.is_(None))
        .values(revoked_at=utcnow())
    )
    await session.execute(update(User).where(User.id == user_id).values(token_version=User.token_version + 1))
    await unbind_session_devices(session, user_id=user_id)


async def revoke_session(session: AsyncSession, family_id: uuid.UUID, user_id: uuid.UUID | None = None) -> int:
    query = update(RefreshToken).where(RefreshToken.family_id == family_id, RefreshToken.revoked_at.is_(None))
    if user_id is not None:
        query = query.where(RefreshToken.user_id == user_id)
    result = await session.execute(query.values(revoked_at=utcnow()))
    await unbind_session_devices(session, session_id=family_id)
    return int(result.rowcount)  # type: ignore[attr-defined]


async def issue_session(
    session: AsyncSession, user: User, auth_method: AuthMethod, device_name: str | None
) -> TokenResponse:
    """Start a new session (a new refresh-token family) for the user."""
    response, _ = await _create_tokens(
        session, user, family_id=uuid.uuid4(), device_name=device_name, auth_method=auth_method, started_at=utcnow()
    )
    return response


async def _create_tokens(
    session: AsyncSession,
    user: User,
    *,
    family_id: uuid.UUID,
    device_name: str | None,
    auth_method: AuthMethod | None,
    started_at: datetime,
) -> tuple[TokenResponse, RefreshToken]:
    settings = get_settings()
    await session.flush()
    await session.refresh(user)
    access, expires_in = create_access_token(user.id, user.role.value, user.token_version, family_id)
    raw_refresh = generate_opaque_token()
    token = RefreshToken(
        user_id=user.id,
        token_hash=hash_token(raw_refresh),
        family_id=family_id,
        expires_at=utcnow() + timedelta(days=settings.refresh_token_ttl_days),
        device_name=device_name,
        auth_method=auth_method,
        session_started_at=started_at,
    )
    session.add(token)
    await session.flush()
    response = TokenResponse(
        access_token=access, refresh_token=raw_refresh, expires_in=expires_in, user=UserOut.model_validate(user)
    )
    return response, token


# --- Email verification ---------------------------------------------------------------------------


async def send_verification_code(session: AsyncSession, user: User, *, enforce_cooldown: bool = True) -> None:
    if user.email_verified:
        return
    ttl = get_settings().email_verification_ttl_minutes
    code = await issue_code(session, user, CodePurpose.EMAIL_VERIFICATION, ttl, enforce_cooldown=enforce_cooldown)
    emails.verification_code(session, user, code, ttl)


async def verify_email(session: AsyncSession, user: User, code: str) -> UserOut:
    if not user.email_verified:
        await consume_code(session, user, CodePurpose.EMAIL_VERIFICATION, code)
        user.email_verified_at = utcnow()
        await session.flush()
    return UserOut.model_validate(user)


# --- Password reset -------------------------------------------------------------------------------


async def request_password_reset(session: AsyncSession, email: str) -> None:
    """Always succeeds from the caller's point of view, so it can't be used to discover accounts."""
    user = await get_user_by_email(session, email)
    if user is None or not user.is_active:
        return
    ttl = get_settings().password_reset_ttl_minutes
    # A silent no-op inside the cooldown: an error would reveal that the account exists.
    try:
        code = await issue_code(session, user, CodePurpose.PASSWORD_RESET, ttl)
    except TooManyRequests:
        return
    emails.password_reset_code(session, user, code, ttl)


async def reset_password(
    session: AsyncSession, email: str, code: str, new_password: str, device_name: str | None
) -> TokenResponse:
    """Set a new password with an emailed code, end every other session and sign this device in.
    Works for Google/Facebook-only accounts too (it adds a password)."""
    user = await get_user_by_email(session, email)
    if user is None or not user.is_active:
        raise InvalidCode()
    await consume_code(session, user, CodePurpose.PASSWORD_RESET, code)
    had_password = user.password_hash is not None
    user.password_hash = hash_password(new_password)
    if user.email_verified_at is None:
        user.email_verified_at = utcnow()  # the code proved they read this inbox
    await revoke_all_sessions(session, user.id)
    await security_alert(session, user, "password_changed" if had_password else "password_set")
    return await issue_session(session, user, AuthMethod.EMAIL_CODE, device_name)
