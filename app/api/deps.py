"""Common FastAPI dependencies: database session and the authenticated user."""

from typing import Annotated

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_session
from app.core.errors import Forbidden, Unauthorized
from app.core.schemas import PageParams
from app.core.security import decode_access_token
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
    request.state.user_id = str(user.id)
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
    if user.role not in (UserRole.OWNER, UserRole.ADMIN):
        raise Forbidden("Only company accounts can do this", code="owner_only")
    return user


CurrentUser = Annotated[User, Depends(get_current_user)]
OptionalUser = Annotated[User | None, Depends(get_optional_user)]
CurrentOwner = Annotated[User, Depends(get_current_owner)]
Pagination = Annotated[PageParams, Depends()]
