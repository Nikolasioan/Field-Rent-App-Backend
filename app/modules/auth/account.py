"""Account security for a signed-in user: password, email address, linked Google/Facebook
accounts and signed-in devices."""

import uuid

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.errors import Conflict, NotFound, Unauthorized, ValidationFailed
from app.core.security import hash_password, verify_password
from app.core.time import utcnow
from app.modules.auth import emails
from app.modules.auth.alerts import security_alert
from app.modules.auth.codes import consume_code, issue_code
from app.modules.auth.models import AuthMethod, AuthProvider, CodePurpose, RefreshToken, SocialIdentity
from app.modules.auth.providers import ProviderProfile
from app.modules.auth.schemas import SessionOut, TokenResponse
from app.modules.auth.service import (
    get_user_by_email,
    issue_session,
    normalize_email,
    revoke_all_sessions,
    revoke_session,
)
from app.modules.users.models import User
from app.modules.users.schemas import UserOut


def require_password(user: User, password: str | None) -> None:
    """Re-authentication for sensitive changes on accounts that have a password."""
    if user.password_hash is None:
        return
    if not password or not verify_password(password, user.password_hash):
        raise Unauthorized("Password is incorrect", code="invalid_credentials")


# --- Password ---------------------------------------------------------------------------------


async def change_password(
    session: AsyncSession, user: User, current: str | None, new: str, device_name: str | None
) -> TokenResponse:
    """Change (or add) the password. Every other device is signed out; this one gets a new session."""
    had_password = user.password_hash is not None
    if had_password:
        if not current or not verify_password(current, user.password_hash):
            raise Unauthorized("Current password is incorrect", code="invalid_credentials")
        if current == new:
            raise ValidationFailed("The new password must be different", code="same_password")
    user.password_hash = hash_password(new)
    await revoke_all_sessions(session, user.id)
    await security_alert(session, user, "password_changed" if had_password else "password_set")
    return await issue_session(session, user, AuthMethod.PASSWORD, device_name)


# --- Email address ----------------------------------------------------------------------------


async def request_email_change(session: AsyncSession, user: User, new_email: str, password: str | None) -> None:
    require_password(user, password)
    new_email = normalize_email(new_email)
    if new_email == user.email:
        raise ValidationFailed("This is already your email", code="same_email")
    if await get_user_by_email(session, new_email):
        raise Conflict("An account with this email already exists", code="email_taken")
    ttl = get_settings().email_code_ttl_minutes
    code = await issue_code(session, user, CodePurpose.EMAIL_CHANGE, ttl, target_email=new_email)
    emails.email_change_code(session, user, new_email, code, ttl)


async def confirm_email_change(session: AsyncSession, user: User, code: str) -> UserOut:
    record = await consume_code(session, user, CodePurpose.EMAIL_CHANGE, code)
    assert record.target_email is not None
    old_email = user.email
    if await get_user_by_email(session, record.target_email):
        raise Conflict("An account with this email already exists", code="email_taken")
    user.email = record.target_email
    user.email_verified_at = utcnow()  # the code proved they own the new inbox
    try:
        await session.flush()
    except IntegrityError as exc:
        raise Conflict("An account with this email already exists", code="email_taken") from exc
    await security_alert(session, user, "email_changed", to=old_email, detail=user.email)
    return UserOut.model_validate(user)


# --- Linked accounts --------------------------------------------------------------------------


async def link_identity(session: AsyncSession, user: User, profile: ProviderProfile) -> UserOut:
    owner = await session.scalar(
        select(SocialIdentity.user_id).where(
            SocialIdentity.provider == profile.provider, SocialIdentity.subject == profile.subject
        )
    )
    if owner == user.id:
        return UserOut.model_validate(user)
    if owner is not None:
        raise Conflict(
            f"This {profile.provider.value.title()} account is already connected to another SportSpot account",
            code="identity_in_use",
        )
    if any(identity.provider == profile.provider for identity in user.identities):
        raise Conflict(
            f"Disconnect your current {profile.provider.value.title()} account first", code="provider_already_linked"
        )
    user.identities.append(
        SocialIdentity(provider=profile.provider, subject=profile.subject, email=profile.email, last_used_at=utcnow())
    )
    try:
        await session.flush()
    except IntegrityError as exc:
        raise Conflict("This account is already connected", code="identity_in_use") from exc
    await security_alert(session, user, "provider_linked", detail=profile.provider.value)
    return UserOut.model_validate(user)


async def unlink_identity(session: AsyncSession, user: User, provider: AuthProvider) -> UserOut:
    identity = next((i for i in user.identities if i.provider == provider), None)
    if identity is None:
        raise NotFound("This account isn't connected", code="identity_not_found")
    if user.password_hash is None and len(user.identities) == 1:
        raise Conflict("Add a password first, so you can still sign in after disconnecting", code="last_sign_in_method")
    user.identities.remove(identity)
    await session.flush()
    await security_alert(session, user, "provider_unlinked", detail=provider.value)
    return UserOut.model_validate(user)


# --- Signed-in devices ------------------------------------------------------------------------


async def list_sessions(session: AsyncSession, user: User, current: uuid.UUID | None) -> list[SessionOut]:
    """Every live session: one non-revoked, unexpired refresh token per family."""
    tokens = (
        await session.scalars(
            select(RefreshToken)
            .where(
                RefreshToken.user_id == user.id,
                RefreshToken.revoked_at.is_(None),
                RefreshToken.expires_at > func.now(),
            )
            .order_by(RefreshToken.created_at.desc())
        )
    ).all()
    return [
        SessionOut(
            id=token.family_id,
            device_name=token.device_name,
            auth_method=token.auth_method,
            started_at=token.session_started_at or token.created_at,
            last_active_at=token.created_at,  # a token is created at every refresh
            current=token.family_id == current,
        )
        for token in tokens
    ]


async def end_session(session: AsyncSession, user: User, family_id: uuid.UUID) -> None:
    if not await revoke_session(session, family_id, user.id):
        raise NotFound("Session not found", code="session_not_found")


async def end_other_sessions(session: AsyncSession, user: User, current: uuid.UUID | None) -> int:
    families = (
        await session.scalars(
            select(RefreshToken.family_id).where(
                RefreshToken.user_id == user.id,
                RefreshToken.revoked_at.is_(None),
                RefreshToken.family_id != current if current else RefreshToken.family_id.is_not(None),
            )
        )
    ).all()
    for family in set(families):
        await revoke_session(session, family, user.id)
    return len(set(families))
