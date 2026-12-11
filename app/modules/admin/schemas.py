"""Schemas shared by the admin routes."""

import uuid
from datetime import datetime
from typing import Annotated

from pydantic import Field, StringConstraints

from app.core.schemas import PageParams, RequestModel, ResponseModel
from app.modules.admin.models import AdminRole

# Every action that affects someone else needs a reason: it goes to the audit log (and, where the
# person is told, into their email).
Reason = Annotated[str, StringConstraints(min_length=3, max_length=500)]
# Passwords for admin accounts: long ones (passphrases welcome).
AdminPassword = Annotated[str, StringConstraints(min_length=12, max_length=128)]
# An authenticator code (123456) or a recovery code (abcd-efgh-jk).
Code = Annotated[str, StringConstraints(min_length=6, max_length=20, pattern=r"^[A-Za-z0-9\- ]+$")]
OpaqueToken = Annotated[str, StringConstraints(min_length=20, max_length=100, pattern=r"^[A-Za-z0-9_\-]+$")]


class ReasonIn(RequestModel):
    reason: Reason


class AdminOut(ResponseModel):
    id: uuid.UUID
    email: str
    full_name: str
    role: AdminRole
    is_active: bool
    last_login_at: datetime | None
    created_at: datetime


class ListQuery(RequestModel):
    """Query string of an admin list: its filters plus the page. Unknown parameters are refused."""

    page: int = Field(1, ge=1, le=10_000)
    page_size: int = Field(25, ge=1, le=100)

    @property
    def paging(self) -> PageParams:
        return PageParams.model_construct(page=self.page, page_size=self.page_size)
