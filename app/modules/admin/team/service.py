"""Managing admin accounts (super admins only). Nobody can change, deactivate or reset themselves,
and there is always at least one active super admin."""

import uuid
from datetime import timedelta

from fastapi import Request
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.errors import Conflict, Forbidden, NotFound
from app.core.time import utcnow
from app.modules.admin import emails
from app.modules.admin.audit import Action, record
from app.modules.admin.auth.service import is_locked, normalize_email
from app.modules.admin.deps import AdminContext
from app.modules.admin.models import AdminAccount, AdminRole
from app.modules.admin.security.keys import hash_token, new_token
from app.modules.admin.sessions import revoke_sessions
from app.modules.admin.team.schemas import InviteIn, SetupLinkOut, TeamMemberOut


def member_out(admin: AdminAccount) -> TeamMemberOut:
    return TeamMemberOut(
        id=admin.id,
        email=admin.email,
        full_name=admin.full_name,
        role=admin.role,
        is_active=admin.is_active,
        last_login_at=admin.last_login_at,
        created_at=admin.created_at,
        is_set_up=admin.is_set_up,
        is_locked=is_locked(admin),
        setup_pending=admin.setup_token_hash is not None,
    )


async def list_members(session: AsyncSession) -> list[TeamMemberOut]:
    rows = (
        await session.scalars(select(AdminAccount).order_by(AdminAccount.is_active.desc(), AdminAccount.full_name))
    ).all()
    return [member_out(a) for a in rows]


def _issue_setup_token(admin: AdminAccount) -> str:
    token = new_token()
    admin.setup_token_hash = hash_token(token)
    admin.setup_expires_at = utcnow() + timedelta(hours=get_settings().admin_setup_link_hours)
    return token


async def create_admin(
    session: AsyncSession, *, email: str, full_name: str, role: AdminRole, created_by: AdminAccount | None
) -> tuple[AdminAccount, str]:
    """Used by the console and by scripts/create_admin.py (the very first super admin)."""
    email = normalize_email(email)
    if await session.scalar(select(AdminAccount.id).where(AdminAccount.email == email)):
        raise Conflict("There is already an admin with this email", code="admin_exists")
    admin = AdminAccount(
        email=email,
        full_name=full_name,
        role=role,
        is_active=True,
        failed_attempts=0,
        recovery_codes=[],
        created_by_id=created_by.id if created_by else None,
    )
    token = _issue_setup_token(admin)
    session.add(admin)
    try:
        await session.flush()
    except IntegrityError as exc:
        raise Conflict("There is already an admin with this email", code="admin_exists") from exc
    return admin, token


async def invite(session: AsyncSession, request: Request, ctx: AdminContext, data: InviteIn) -> SetupLinkOut:
    admin, token = await create_admin(
        session, email=str(data.email), full_name=data.full_name, role=data.role, created_by=ctx.admin
    )
    emails.admin_invitation(session, admin, token, ctx.admin)
    await record(
        session,
        Action.ADMIN_INVITED,
        request=request,
        admin=ctx.admin,
        target_type="admin",
        target_id=admin.id,
        target_label=admin.email,
        details={"role": data.role.value},
    )
    await session.refresh(admin)
    return SetupLinkOut(member=member_out(admin), setup_url=emails.setup_link(token))


async def _other_admin(session: AsyncSession, ctx: AdminContext, admin_id: uuid.UUID) -> AdminAccount:
    if admin_id == ctx.admin.id:
        raise Forbidden("You can't change your own admin account here", code="self_change")
    admin = await session.get(AdminAccount, admin_id, with_for_update=True)
    if admin is None:
        raise NotFound("Admin not found")
    return admin


async def _ensure_other_super_admin(session: AsyncSession, admin: AdminAccount) -> None:
    if admin.role != AdminRole.SUPER_ADMIN or not admin.is_active:
        return
    others = await session.scalar(
        select(func.count()).where(
            AdminAccount.role == AdminRole.SUPER_ADMIN,
            AdminAccount.is_active.is_(True),
            AdminAccount.id != admin.id,
        )
    )
    if not others:
        raise Conflict("There must always be at least one active super admin", code="last_super_admin")


async def change_role(
    session: AsyncSession, request: Request, ctx: AdminContext, admin_id: uuid.UUID, role: AdminRole, reason: str
) -> TeamMemberOut:
    admin = await _other_admin(session, ctx, admin_id)
    if admin.role == role:
        return member_out(admin)
    if role != AdminRole.SUPER_ADMIN:
        await _ensure_other_super_admin(session, admin)
    before = admin.role
    admin.role = role
    await revoke_sessions(session, admin.id)  # new rights apply from the next sign-in
    await record(
        session,
        Action.ADMIN_ROLE_CHANGED,
        request=request,
        admin=ctx.admin,
        target_type="admin",
        target_id=admin.id,
        target_label=admin.email,
        reason=reason,
        details={"before": before.value, "after": role.value},
    )
    return member_out(admin)


async def set_active(
    session: AsyncSession, request: Request, ctx: AdminContext, admin_id: uuid.UUID, active: bool, reason: str
) -> TeamMemberOut:
    admin = await _other_admin(session, ctx, admin_id)
    if admin.is_active == active:
        return member_out(admin)
    if not active:
        await _ensure_other_super_admin(session, admin)
        await revoke_sessions(session, admin.id)
        admin.setup_token_hash = None
        admin.setup_expires_at = None
    admin.is_active = active
    await record(
        session,
        Action.ADMIN_REACTIVATED if active else Action.ADMIN_DEACTIVATED,
        request=request,
        admin=ctx.admin,
        target_type="admin",
        target_id=admin.id,
        target_label=admin.email,
        reason=reason,
    )
    return member_out(admin)


async def reset_sign_in(
    session: AsyncSession, request: Request, ctx: AdminContext, admin_id: uuid.UUID, reason: str
) -> SetupLinkOut:
    """Lost phone or a suspected leak: password, authenticator and recovery codes are wiped, every
    session ends, and a new setup link is issued."""
    admin = await _other_admin(session, ctx, admin_id)
    if not admin.is_active:
        raise Conflict("Reactivate this admin first", code="admin_inactive")
    admin.password_hash = None
    admin.totp_secret = None
    admin.totp_pending_secret = None
    admin.totp_last_step = None
    admin.recovery_codes = []
    admin.failed_attempts = 0
    admin.locked_until = None
    token = _issue_setup_token(admin)
    await revoke_sessions(session, admin.id)
    emails.admin_sign_in_reset(session, admin, token)
    await record(
        session,
        Action.ADMIN_SIGN_IN_RESET,
        request=request,
        admin=ctx.admin,
        target_type="admin",
        target_id=admin.id,
        target_label=admin.email,
        reason=reason,
    )
    return SetupLinkOut(member=member_out(admin), setup_url=emails.setup_link(token))
