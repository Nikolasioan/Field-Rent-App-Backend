"""Creating and ending admin sessions."""

import uuid
from datetime import timedelta

from fastapi import Request
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.rate_limit import client_ip
from app.core.time import utcnow
from app.modules.admin.models import AdminAccount, AdminSession
from app.modules.admin.security.keys import hash_token, new_token


async def start_session(session: AsyncSession, admin: AdminAccount, request: Request) -> tuple[str, AdminSession]:
    """Return the raw token (for the cookie) and the stored session."""
    now = utcnow()
    token = new_token()
    row = AdminSession(
        admin_id=admin.id,
        token_hash=hash_token(token),
        last_seen_at=now,
        expires_at=now + timedelta(hours=get_settings().admin_session_max_hours),
        ip=client_ip(request),
        user_agent=(request.headers.get("user-agent") or "")[:300] or None,
    )
    session.add(row)
    await session.flush()
    return token, row


async def revoke_sessions(session: AsyncSession, admin_id: uuid.UUID, *, keep: uuid.UUID | None = None) -> None:
    stmt = (
        update(AdminSession)
        .where(AdminSession.admin_id == admin_id, AdminSession.revoked_at.is_(None))
        .values(revoked_at=utcnow())
    )
    if keep is not None:
        stmt = stmt.where(AdminSession.id != keep)
    await session.execute(stmt)
