"""Common FastAPI dependencies: database session and the authenticated user."""

import uuid
from typing import Annotated

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_session
from app.core.errors import Forbidden, Unauthorized
from app.core.schemas import PageParams
from app.core.security import decode_access_token
from app.modules.auth.models import RefreshToken
from app.modules.users.activity import mark_active
from app.modules.users.models import User, UserRole

SessionDep = Annotated[AsyncSession, Depends(get_session)]

_bearer = HTTPBearer(auto_error=False, description="Access token from /auth/login")


async def _resolve_user(
    request: Request, session: AsyncSession, credentials: HTTPAuthorizationCredentials | None
) -> User | None:
    if credentials is None or credentials.scheme.lower() != "bearer":
        return None
    claims = decode_access_token(credentials.credentials)
    if claims is None:
        raise Unauthorized("Invalid or expired token", code="invalid_token")
    user = await session.get(User, claims.user_id)
    # token_version lets us revoke every outstanding access token (password change, logout-all).
    if user is None or not user.is_active or user.token_version != claims.token_version:
        raise Unauthorized("Invalid or expired token", code="invalid_token")
    if claims.session_id is not None:
        # The session (refresh-token family) must still be live: signing a device out, or theft
        # detection, ends its access tokens immediately instead of when they expire.
        live = await session.scalar(
            select(RefreshToken.id)
            .where(
                RefreshToken.family_id == claims.session_id,
                RefreshToken.user_id == user.id,
                RefreshToken.revoked_at.is_(None),
                RefreshToken.expires_at > func.now(),
            )
            .limit(1)
        )
        if live is None:
            raise Unauthorized("Invalid or expired token", code="invalid_token")
    request.state.user_id = str(user.id)
    request.state.session_id = claims.session_id
    await mark_active(session, user)
    return user


async def get_current_user(
    request: Request,
    session: SessionDep,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> User:
    user = await _resolve_user(request, session, credentials)
    if user is None:
        raise Unauthorized()
    return user


async def get_optional_user(
    request: Request,
    session: SessionDep,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> User | None:
    return await _resolve_user(request, session, credentials)


async def get_current_owner(user: Annotated[User, Depends(get_current_user)]) -> User:
    if user.role != UserRole.OWNER:
        raise Forbidden("Only company accounts can do this", code="owner_only")
    return user


async def get_verified_user(user: Annotated[User, Depends(get_current_user)]) -> User:
    """Actions that involve other people (booking, reviewing, running a venue or a league) need a
    confirmed email, so they can always reach you and fake sign-ups can't spam them."""
    if not user.email_verified:
        raise Forbidden("Please confirm your email address first", code="email_not_verified")
    return user


async def get_verified_owner(owner: Annotated[User, Depends(get_current_owner)]) -> User:
    return await get_verified_user(owner)


def current_session_id(request: Request) -> uuid.UUID | None:
    """The session of the access token used for this request (after authentication)."""
    return getattr(request.state, "session_id", None)


CurrentUser = Annotated[User, Depends(get_current_user)]
VerifiedUser = Annotated[User, Depends(get_verified_user)]
VerifiedOwner = Annotated[User, Depends(get_verified_owner)]
OptionalUser = Annotated[User | None, Depends(get_optional_user)]
CurrentOwner = Annotated[User, Depends(get_current_owner)]
Pagination = Annotated[PageParams, Depends()]
