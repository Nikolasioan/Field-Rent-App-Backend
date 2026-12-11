from pydantic import EmailStr

from app.core.schemas import Name, RequestModel, ResponseModel
from app.modules.admin.models import AdminRole
from app.modules.admin.schemas import AdminOut, Reason


class TeamMemberOut(AdminOut):
    is_set_up: bool
    is_locked: bool
    setup_pending: bool


class InviteIn(RequestModel):
    email: EmailStr
    full_name: Name
    role: AdminRole


class RoleIn(RequestModel):
    role: AdminRole
    reason: Reason


class SetupLinkOut(ResponseModel):
    """Also emailed; shown once so it can be passed on another way if email is slow."""

    member: TeamMemberOut
    setup_url: str
