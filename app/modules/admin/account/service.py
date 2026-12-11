"""An admin's own account: password, signed-in browsers and recovery codes."""

import uuid

from fastapi import Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import NotFound, Unauthorized, ValidationFailed
from app.core.security import hash_password, verify_password
from app.core.time import utcnow
from app.modules.admin.account.schemas import AdminSessionOut
from app.modules.admin.audit import Action, record
from app.modules.admin.auth.service import check_password_policy, register_failure
from app.modules.admin.deps import AdminContext, session_is_live
from app.modules.admin.models import AdminSession
from app.modules.admin.security.keys import generate_recovery_codes, hash_recovery_code
from app.modules.admin.sessions import revoke_sessions


async def change_password(
    session: AsyncSession, request: Request, ctx: AdminContext, current_password: str, new_password: str
) -> None:
    admin = ctx.admin
    if not verify_password(current_password, admin.password_hash):
        await register_failure(session, admin, request, "password_change")
        raise Unauthorized("Your current password isn't right", code="invalid_credentials")
    if current_password == new_password:
        raise ValidationFailed("Choose a new password", code="same_password")
    check_password_policy(admin, new_password)
    admin.password_hash = hash_password(new_password)
    admin.password_changed_at = utcnow()
    await revoke_sessions(session, admin.id, keep=ctx.session.id)
    await record(
        session,
        Action.PASSWORD_CHANGED,
        request=request,
        admin=admin,
        target_type="admin",
        target_id=admin.id,
        target_label=admin.email,
    )


async def list_sessions(session: AsyncSession, ctx: AdminContext) -> list[AdminSessionOut]:
    rows = (
        await session.scalars(
            select(AdminSession)
            .where(
                AdminSession.admin_id == ctx.admin.id,
                AdminSession.revoked_at.is_(None),
                AdminSession.expires_at > utcnow(),
            )
            .order_by(AdminSession.last_seen_at.desc())
        )
    ).all()
    return [
        AdminSessionOut(
            id=row.id,
            created_at=row.created_at,
            last_seen_at=row.last_seen_at,
            expires_at=row.expires_at,
            ip=row.ip,
            user_agent=row.user_agent,
            is_current=row.id == ctx.session.id,
        )
        for row in rows
        if session_is_live(row, ctx.admin)
    ]


async def end_session(session: AsyncSession, request: Request, ctx: AdminContext, session_id: uuid.UUID) -> None:
    row = await session.scalar(
        select(AdminSession).where(AdminSession.id == session_id, AdminSession.admin_id == ctx.admin.id)
    )
    if row is None or row.revoked_at is not None:
        raise NotFound("Session not found")
    row.revoked_at = utcnow()
    await record(
        session,
        Action.SESSION_ENDED,
        request=request,
        admin=ctx.admin,
        target_type="admin",
        target_id=ctx.admin.id,
        target_label=ctx.admin.email,
        details={"session_id": str(session_id)},
    )


async def renew_recovery_codes(session: AsyncSession, request: Request, ctx: AdminContext) -> list[str]:
    codes = generate_recovery_codes()
    ctx.admin.recovery_codes = [hash_recovery_code(c) for c in codes]
    await record(
        session,
        Action.RECOVERY_CODES_RENEWED,
        request=request,
        admin=ctx.admin,
        target_type="admin",
        target_id=ctx.admin.id,
        target_label=ctx.admin.email,
    )
    return codes
