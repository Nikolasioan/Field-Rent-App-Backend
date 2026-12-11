import uuid
from datetime import datetime
from enum import StrEnum

from pydantic import Field

from app.core.schemas import RequestModel, ResponseModel, SearchText
from app.modules.admin.schemas import ListQuery, Reason


class ReviewSort(StrEnum):
    NEWEST = "newest"
    LOWEST = "lowest"


class ReviewFilters(ListQuery):
    q: SearchText | None = None
    rating_max: int | None = Field(default=None, ge=1, le=5)
    company_id: uuid.UUID | None = None
    user_id: uuid.UUID | None = None
    has_reply: bool | None = None
    sort: ReviewSort = ReviewSort.NEWEST


class AdminReviewOut(ResponseModel):
    id: uuid.UUID
    company_id: uuid.UUID
    company_name: str
    user_id: uuid.UUID
    author_name: str
    author_email: str
    rating: int
    comment: str | None
    owner_reply: str | None
    owner_replied_at: datetime | None
    created_at: datetime
    updated_at: datetime


class RemoveIn(RequestModel):
    reason: Reason
    notify: bool = True
