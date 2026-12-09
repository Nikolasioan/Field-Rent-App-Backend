import uuid

from fastapi import APIRouter, Depends, status

from app.api.deps import CurrentOwner, CurrentUser, OptionalUser, Pagination, SessionDep, VerifiedUser
from app.core.integrity import RequireIntegrity
from app.core.rate_limit import RateLimit
from app.core.schemas import Page
from app.modules.reviews import service
from app.modules.reviews.schemas import OwnerReplyIn, ReviewIn, ReviewOut, ReviewSort, ReviewSummaryOut

router = APIRouter(prefix="/companies/{company_id}/reviews", tags=["reviews"])
owner_router = APIRouter(prefix="/owner/reviews", tags=["owner · reviews"])


@router.get("", response_model=Page[ReviewOut])
async def list_reviews(
    company_id: uuid.UUID,
    session: SessionDep,
    user: OptionalUser,
    page: Pagination,
    sort: ReviewSort = ReviewSort.NEWEST,
) -> Page[ReviewOut]:
    return await service.list_reviews(session, company_id, user, sort, page)


@router.get("/summary", response_model=ReviewSummaryOut)
async def review_summary(company_id: uuid.UUID, session: SessionDep, user: OptionalUser) -> ReviewSummaryOut:
    return await service.summary(session, company_id, user)


@router.put(
    "/mine",
    response_model=ReviewOut,
    dependencies=[
        Depends(RateLimit("review_write", limit=20, window_seconds=3600)),
        Depends(RequireIntegrity("review")),
    ],
)
async def upsert_my_review(company_id: uuid.UUID, data: ReviewIn, user: VerifiedUser, session: SessionDep) -> ReviewOut:
    return await service.upsert_my_review(session, company_id, user, data)


@router.delete("/mine", status_code=status.HTTP_204_NO_CONTENT)
async def delete_my_review(company_id: uuid.UUID, user: CurrentUser, session: SessionDep) -> None:
    await service.delete_my_review(session, company_id, user)


@owner_router.put("/{review_id}/reply", response_model=ReviewOut)
async def reply(review_id: uuid.UUID, data: OwnerReplyIn, owner: CurrentOwner, session: SessionDep) -> ReviewOut:
    return await service.reply(session, review_id, owner, data.reply)


@owner_router.delete("/{review_id}/reply", response_model=ReviewOut)
async def delete_reply(review_id: uuid.UUID, owner: CurrentOwner, session: SessionDep) -> ReviewOut:
    return await service.reply(session, review_id, owner, None)
