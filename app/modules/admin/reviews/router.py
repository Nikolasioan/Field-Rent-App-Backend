import uuid
from typing import Annotated

from fastapi import APIRouter, Query, Request, status

from app.api.deps import SessionDep
from app.core.schemas import Page
from app.modules.admin.deps import AdminContext, require
from app.modules.admin.permissions import Permission
from app.modules.admin.reviews import service
from app.modules.admin.reviews.schemas import AdminReviewOut, RemoveIn, ReviewFilters

router = APIRouter(prefix="/reviews", tags=["admin · reviews"])

Moderator = Annotated[AdminContext, require(Permission.MODERATE_CONTENT)]


@router.get("", response_model=Page[AdminReviewOut])
async def list_reviews(
    _: Annotated[AdminContext, require(Permission.VIEW)],
    filters: Annotated[ReviewFilters, Query()],
    session: SessionDep,
) -> Page[AdminReviewOut]:
    return await service.list_reviews(session, filters)


@router.post("/{review_id}/remove", status_code=status.HTTP_204_NO_CONTENT)
async def remove_review(
    request: Request, review_id: uuid.UUID, data: RemoveIn, ctx: Moderator, session: SessionDep
) -> None:
    await service.remove_review(session, request, ctx, review_id, data.reason, data.notify)


@router.post("/{review_id}/remove-reply", response_model=AdminReviewOut)
async def remove_reply(
    request: Request, review_id: uuid.UUID, data: RemoveIn, ctx: Moderator, session: SessionDep
) -> AdminReviewOut:
    return await service.remove_reply(session, request, ctx, review_id, data.reason, data.notify)
