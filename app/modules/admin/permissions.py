"""What each admin role may do. Every admin route names the permission it needs."""

from enum import StrEnum

from app.modules.admin.models import AdminRole


class Permission(StrEnum):
    VIEW = "view"  # dashboards, users, venues, bookings, reviews, leagues (read only)
    VIEW_AUDIT = "view_audit"
    MANAGE_USERS = "manage_users"  # suspend, reinstate, sign out
    MANAGE_VENUES = "manage_venues"  # mark checked, suspend, reinstate
    MANAGE_BOOKINGS = "manage_bookings"  # cancel
    REFUND = "refund"
    MODERATE_CONTENT = "moderate_content"  # reviews, owner replies, leagues
    MANAGE_ADMINS = "manage_admins"


_SUPPORT = frozenset(Permission) - {Permission.MANAGE_ADMINS}

ROLE_PERMISSIONS: dict[AdminRole, frozenset[Permission]] = {
    AdminRole.SUPER_ADMIN: frozenset(Permission),
    AdminRole.SUPPORT: _SUPPORT,
    AdminRole.VIEWER: frozenset({Permission.VIEW}),
}


def permissions_for(role: AdminRole) -> frozenset[Permission]:
    return ROLE_PERMISSIONS[role]
