"""Dependencies guarding every admin route.

1. admin_gate (whole router): the console is switched on and the caller's address is allowed.
   Otherwise 404, so the admin API looks like it doesn't exist.
2. Unsafe methods (POST, PUT, PATCH, DELETE) must come from the console's own origin.
3. current_admin: a live cookie session (idle and absolute limits), an active account, and for
   unsafe methods the session's CSRF token in the X-CSRF-Token header.
4. require(permission) for the role; StepUp for sensitive actions (a fresh authenticator code).
"""

import ipaddress
from dataclasses import dataclass
from datetime import timedelta
from functools import lru_cache
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy import select

from app.api.deps import SessionDep
from app.core.config import get_settings
from app.core.errors import AppError, Forbidden, NotFound, Unauthorized
from app.core.rate_limit import client_ip
from app.core.security import constant_time_equals
from app.core.time import utcnow
from app.modules.admin.cookies import read_session_token
from app.modules.admin.models import AdminAccount, AdminSession
from app.modules.admin.permissions import Permission, permissions_for
from app.modules.admin.security.keys import csrf_token_for, hash_token

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
CSRF_HEADER = "X-CSRF-Token"
# Last-seen is written at most this often, so reading pages doesn't write on every request.
_TOUCH_EVERY = timedelta(seconds=60)


class StepUpRequired(AppError):
    status_code = 403
    code = "step_up_required"
    message = "Enter a code from your authenticator app to continue"


@lru_cache
def _allowlist(entries: tuple[str, ...]) -> tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...]:
    return tuple(ipaddress.ip_network(entry.strip(), strict=False) for entry in entries if entry.strip())


def ip_allowed(ip: str) -> bool:
    networks = _allowlist(tuple(get_settings().admin_ip_allowlist))
    if not networks:
        return True
    try:
        address = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return any(address in network for network in networks)


async def admin_gate(request: Request) -> None:
    settings = get_settings()
    if not settings.admin_enabled or not ip_allowed(client_ip(request)):
        raise NotFound()
    if request.method not in SAFE_METHODS:
        _check_origin(request)


def _check_origin(request: Request) -> None:
    """Browsers send Origin on every unsafe request; it must be the console. Sec-Fetch-Site, when
    present, must say same-origin. Scripts without an Origin still need the session's CSRF token."""
    origin = request.headers.get("origin")
    if origin is not None and origin.rstrip("/") != get_settings().admin_origin.rstrip("/"):
        raise Forbidden("Request refused", code="bad_origin")
    fetch_site = request.headers.get("sec-fetch-site")
    if fetch_site is not None and fetch_site not in ("same-origin", "none"):
        raise Forbidden("Request refused", code="bad_origin")


@dataclass(slots=True)
class AdminContext:
    admin: AdminAccount
    session: AdminSession
    csrf_token: str

    def can(self, permission: Permission) -> bool:
        return permission in permissions_for(self.admin.role)


def session_is_live(row: AdminSession, admin: AdminAccount) -> bool:
    settings = get_settings()
    now = utcnow()
    return (
        row.revoked_at is None
        and row.expires_at > now
        and row.last_seen_at + timedelta(minutes=settings.admin_session_idle_minutes) > now
        and admin.is_active
        and admin.is_set_up
    )


async def get_admin_context(request: Request, session: SessionDep) -> AdminContext:
    token = read_session_token(request)
    if token is None:
        raise Unauthorized("Please sign in", code="not_signed_in")
    row = await session.scalar(select(AdminSession).where(AdminSession.token_hash == hash_token(token)))
    admin = await session.get(AdminAccount, row.admin_id) if row is not None else None
    if row is None or admin is None or not session_is_live(row, admin):
        raise Unauthorized("Your session has ended. Please sign in again.", code="session_expired")
    csrf = csrf_token_for(token)
    if request.method not in SAFE_METHODS:
        sent = request.headers.get(CSRF_HEADER, "")
        if not constant_time_equals(sent, csrf):
            raise Forbidden("Request refused", code="bad_csrf_token")
    now = utcnow()
    if now - row.last_seen_at >= _TOUCH_EVERY:
        row.last_seen_at = now
    request.state.admin_id = str(admin.id)
    return AdminContext(admin=admin, session=row, csrf_token=csrf)


CurrentAdmin = Annotated[AdminContext, Depends(get_admin_context)]


def require(permission: Permission | None, *, step_up: bool = False):  # type: ignore[no-untyped-def]
    """The role must allow the permission (checked first), and with step_up the session must have
    entered an authenticator code in the last few minutes."""

    async def dependency(ctx: CurrentAdmin) -> AdminContext:
        if permission is not None and not ctx.can(permission):
            raise Forbidden("Your role can't do this", code="missing_permission")
        if step_up and (ctx.session.elevated_until is None or ctx.session.elevated_until <= utcnow()):
            raise StepUpRequired()
        return ctx

    return Depends(dependency)
