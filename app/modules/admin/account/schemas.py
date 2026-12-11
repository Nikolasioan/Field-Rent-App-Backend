import uuid
from datetime import datetime

from pydantic import Field

from app.core.schemas import RequestModel, ResponseModel
from app.modules.admin.schemas import AdminPassword


class PasswordChangeIn(RequestModel):
    current_password: str = Field(min_length=1, max_length=128)
    new_password: AdminPassword


class AdminSessionOut(ResponseModel):
    id: uuid.UUID
    created_at: datetime
    last_seen_at: datetime
    expires_at: datetime
    ip: str | None
    user_agent: str | None
    is_current: bool
