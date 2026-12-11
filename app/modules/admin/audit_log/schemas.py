import uuid
from datetime import datetime
from typing import Any

from pydantic import Field

from app.core.schemas import ApiDate, ResponseModel, SearchText
from app.modules.admin.schemas import ListQuery


class AuditFilters(ListQuery):
    q: SearchText | None = None  # admin email, target name or id
    admin_id: uuid.UUID | None = None
    # A whole category ("user", "auth") or one action ("user.suspended").
    action: str | None = Field(default=None, max_length=64, pattern=r"^[a-z_]+(\.[a-z_]+)?$")
    target_type: str | None = Field(default=None, max_length=32, pattern=r"^[a-z_]+$")
    target_id: str | None = Field(default=None, max_length=64, pattern=r"^[A-Za-z0-9\-]+$")
    date_from: ApiDate | None = None
    date_to: ApiDate | None = None


class AuditEntryOut(ResponseModel):
    id: int
    created_at: datetime
    admin_id: uuid.UUID | None
    admin_email: str | None
    action: str
    target_type: str | None
    target_id: str | None
    target_label: str | None
    reason: str | None
    details: dict[str, Any]
    ip: str | None
    user_agent: str | None
    request_id: str | None
