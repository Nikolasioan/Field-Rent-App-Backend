"""The admin audit log: who did what, to what, why, from where.

Actions are written in the same transaction as the change they describe, so the log never claims
something that was rolled back, and nothing changes without its entry. Failed sign-ins are written
in a transaction of their own (record_now), because the request that reports them fails.
"""

import uuid
from enum import StrEnum
from typing import Any

from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import SessionFactory
from app.core.rate_limit import client_ip
from app.modules.admin.models import AdminAccount, AdminAuditLog


class Action(StrEnum):
    # Sign-in and own account
    LOGIN = "auth.login"
    LOGIN_FAILED = "auth.login_failed"
    LOGIN_LOCKED = "auth.locked"
    LOGOUT = "auth.logout"
    STEP_UP = "auth.step_up"
    STEP_UP_FAILED = "auth.step_up_failed"
    RECOVERY_CODE_USED = "auth.recovery_code_used"
    SETUP_COMPLETED = "auth.setup_completed"
    PASSWORD_CHANGED = "account.password_changed"  # noqa: S105
    RECOVERY_CODES_RENEWED = "account.recovery_codes_renewed"
    SESSION_ENDED = "account.session_ended"
    # Admin team
    ADMIN_INVITED = "admin.invited"
    ADMIN_ROLE_CHANGED = "admin.role_changed"
    ADMIN_DEACTIVATED = "admin.deactivated"
    ADMIN_REACTIVATED = "admin.reactivated"
    ADMIN_SIGN_IN_RESET = "admin.sign_in_reset"
    # Users
    USER_SUSPENDED = "user.suspended"
    USER_REINSTATED = "user.reinstated"
    USER_SIGNED_OUT = "user.signed_out"
    # Venues
    VENUE_CHECKED = "venue.checked"
    VENUE_SUSPENDED = "venue.suspended"
    VENUE_REINSTATED = "venue.reinstated"
    # Bookings and payments
    BOOKING_CANCELLED = "booking.cancelled"
    PAYMENT_REFUNDED = "payment.refunded"
    # Content
    REVIEW_REMOVED = "review.removed"
    REVIEW_REPLY_REMOVED = "review.reply_removed"
    LEAGUE_REMOVED = "league.removed"


def _context(request: Request | None) -> dict[str, Any]:
    if request is None:
        return {}
    return {
        "ip": client_ip(request),
        "user_agent": (request.headers.get("user-agent") or "")[:300] or None,
        "request_id": getattr(request.state, "request_id", None),
    }


def _entry(
    action: Action,
    *,
    request: Request | None,
    admin: AdminAccount | None,
    admin_email: str | None,
    target_type: str | None,
    target_id: uuid.UUID | str | None,
    target_label: str | None,
    reason: str | None,
    details: dict[str, Any] | None,
) -> AdminAuditLog:
    return AdminAuditLog(
        admin_id=admin.id if admin else None,
        admin_email=admin.email if admin else admin_email,
        action=action.value,
        target_type=target_type,
        target_id=str(target_id) if target_id is not None else None,
        target_label=target_label[:200] if target_label else None,
        reason=reason,
        details=details or {},
        **_context(request),
    )


async def record(
    session: AsyncSession,
    action: Action,
    *,
    request: Request | None,
    admin: AdminAccount | None,
    admin_email: str | None = None,
    target_type: str | None = None,
    target_id: uuid.UUID | str | None = None,
    target_label: str | None = None,
    reason: str | None = None,
    details: dict[str, Any] | None = None,
) -> None:
    session.add(
        _entry(
            action,
            request=request,
            admin=admin,
            admin_email=admin_email,
            target_type=target_type,
            target_id=target_id,
            target_label=target_label,
            reason=reason,
            details=details,
        )
    )
    await session.flush()


async def record_now(
    action: Action,
    *,
    request: Request | None,
    admin: AdminAccount | None = None,
    admin_email: str | None = None,
    details: dict[str, Any] | None = None,
) -> None:
    """Committed at once in its own transaction: for events whose request ends in an error."""
    async with SessionFactory() as session:
        session.add(
            _entry(
                action,
                request=request,
                admin=admin,
                admin_email=admin_email,
                target_type="admin" if admin else None,
                target_id=admin.id if admin else None,
                target_label=admin.email if admin else None,
                reason=None,
                details=details,
            )
        )
        await session.commit()
