"""Review moderation: remove a review (the venue's rating is recalculated) or an owner's reply.
What was removed is kept in the audit log."""

import uuid

from fastapi import Request
from sqlalchemy import Select, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import Conflict, NotFound
from app.core.schemas import Page
from app.modules.admin import emails
from app.modules.admin.audit import Action, record
from app.modules.admin.deps import AdminContext
from app.modules.admin.query import contains_any, count, page_of
from app.modules.admin.reviews.schemas import AdminReviewOut, ReviewFilters, ReviewSort
from app.modules.companies.models import Company
from app.modules.reviews.models import Review
from app.modules.reviews.service import recompute_rating
from app.modules.users.models import User


def _out(review: Review, company: Company, author: User) -> AdminReviewOut:
    return AdminReviewOut(
        id=review.id,
        company_id=company.id,
        company_name=company.name,
        user_id=author.id,
        author_name=author.full_name,
        author_email=author.email,
        rating=review.rating,
        comment=review.comment,
        owner_reply=review.owner_reply,
        owner_replied_at=review.owner_replied_at,
        created_at=review.created_at,
        updated_at=review.updated_at,
    )


def _base() -> Select[Review, Company, User]:
    return (
        select(Review, Company, User)
        .join(Company, Company.id == Review.company_id)
        .join(User, User.id == Review.user_id)
    )


async def list_reviews(session: AsyncSession, filters: ReviewFilters) -> Page[AdminReviewOut]:
    stmt = _base()
    if filters.q:
        stmt = stmt.where(
            contains_any(filters.q, Review.comment, Review.owner_reply, Company.name, User.full_name, User.email)
        )
    if filters.rating_max is not None:
        stmt = stmt.where(Review.rating <= filters.rating_max)
    if filters.company_id:
        stmt = stmt.where(Review.company_id == filters.company_id)
    if filters.user_id:
        stmt = stmt.where(Review.user_id == filters.user_id)
    if filters.has_reply is not None:
        stmt = stmt.where(Review.owner_reply.is_not(None) if filters.has_reply else Review.owner_reply.is_(None))
    order = (
        [Review.rating.asc(), Review.created_at.desc()]
        if filters.sort == ReviewSort.LOWEST
        else [Review.created_at.desc()]
    )
    total = await count(session, stmt)
    rows = (await session.execute(page_of(stmt.order_by(*order, Review.id), filters.paging))).all()
    return Page(items=[_out(*row) for row in rows], total=total, page=filters.page, page_size=filters.page_size)


async def _get(session: AsyncSession, review_id: uuid.UUID) -> tuple[Review, Company, User]:
    row = (await session.execute(_base().where(Review.id == review_id).with_for_update(of=Review))).first()
    if row is None:
        raise NotFound("Review not found")
    return row[0], row[1], row[2]


def _snapshot(review: Review) -> dict[str, object]:
    return {
        "rating": review.rating,
        "comment": review.comment,
        "owner_reply": review.owner_reply,
        "author_id": str(review.user_id),
        "company_id": str(review.company_id),
        "created_at": review.created_at.isoformat(),
    }


async def remove_review(
    session: AsyncSession, request: Request, ctx: AdminContext, review_id: uuid.UUID, reason: str, notify: bool
) -> None:
    review, company, author = await _get(session, review_id)
    snapshot = _snapshot(review)
    await session.delete(review)
    await session.flush()
    await recompute_rating(session, company.id)
    if notify and author.deleted_at is None:
        emails.review_removed(session, author, company.name, reason)
    await record(
        session,
        Action.REVIEW_REMOVED,
        request=request,
        admin=ctx.admin,
        target_type="venue",
        target_id=company.id,
        target_label=company.name,
        reason=reason,
        details={"review_id": str(review_id), "review": snapshot, "author": author.email, "notified": notify},
    )


async def remove_reply(
    session: AsyncSession, request: Request, ctx: AdminContext, review_id: uuid.UUID, reason: str, notify: bool
) -> AdminReviewOut:
    review, company, author = await _get(session, review_id)
    if review.owner_reply is None:
        raise Conflict("This review has no reply", code="no_reply")
    snapshot = _snapshot(review)
    review.owner_reply = None
    review.owner_replied_at = None
    if notify:
        owner = await session.get(User, company.owner_id)
        if owner is not None:
            emails.reply_removed(session, owner, company.name, reason)
    await record(
        session,
        Action.REVIEW_REPLY_REMOVED,
        request=request,
        admin=ctx.admin,
        target_type="venue",
        target_id=company.id,
        target_label=company.name,
        reason=reason,
        details={"review_id": str(review_id), "review": snapshot, "notified": notify},
    )
    await session.flush()
    await session.refresh(review)
    return _out(review, company, author)
