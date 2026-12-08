import uuid
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Annotated

from pydantic import Field as PydField
from pydantic import StringConstraints

from app.core.schemas import RequestModel, ResponseModel


class ReviewSort(StrEnum):
    NEWEST = "newest"
    HIGHEST = "highest"
    LOWEST = "lowest"


class ReviewIn(RequestModel):
    rating: Annotated[int, PydField(ge=1, le=5)]
    comment: Annotated[str, StringConstraints(max_length=1000)] | None = None


class OwnerReplyIn(RequestModel):
    reply: Annotated[str, StringConstraints(min_length=1, max_length=1000)]


class ReviewOut(ResponseModel):
    id: uuid.UUID
    company_id: uuid.UUID
    rating: int
    comment: str | None
    author_name: str  # "Maria K." – never the full surname or any contact detail
    created_at: datetime
    updated_at: datetime
    owner_reply: str | None
    owner_replied_at: datetime | None
    is_mine: bool


class ReviewSummaryOut(ResponseModel):
    rating_avg: Decimal
    rating_count: int
    distribution: dict[int, int]  # stars -> number of reviews
    my_review: ReviewOut | None
    can_review: bool  # the user has a completed booking at this company
