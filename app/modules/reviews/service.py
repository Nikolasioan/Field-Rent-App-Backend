import uuid
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import Forbidden, NotFound
from app.core.schemas import Page, PageParams
from app.core.time import utcnow
from app.modules.bookings.models import Booking, BookingStatus
from app.modules.companies.models import Company
from app.modules.notifications import events as push_events
from app.modules.reviews.models import Review
from app.modules.reviews.schemas import ReviewIn, ReviewOut, ReviewSort, ReviewSummaryOut
from app.modules.users.models import User, UserRole


def display_name(full_name: str) -> str:
    parts = full_name.split()
    if not parts:
        return "Player"
    if len(parts) == 1:
        return parts[0]
    return f"{parts[0]} {parts[-1][0]}."


async def _active_company(session: AsyncSession, company_id: uuid.UUID, *, lock: bool = False) -> Company:
    stmt = select(Company).where(Company.id == company_id, Company.is_active.is_(True))
    if lock:
        stmt = stmt.with_for_update()
    company = await session.scalar(stmt)
    if company is None:
        raise NotFound("Company not found")
    return company


async def list_reviews(
    session: AsyncSession, company_id: uuid.UUID, user: User | None, sort: ReviewSort, page: PageParams
) -> Page[ReviewOut]:
    await _active_company(session, company_id)
    base = select(Review, User.full_name).join(User, User.id == Review.user_id).where(Review.company_id == company_id)
    total = await session.scalar(select(func.count()).where(Review.company_id == company_id)) or 0
    orders: dict[ReviewSort, list[Any]] = {
        ReviewSort.NEWEST: [Review.created_at.desc()],
        ReviewSort.HIGHEST: [Review.rating.desc(), Review.created_at.desc()],
        ReviewSort.LOWEST: [Review.rating.asc(), Review.created_at.desc()],
    }
    order = orders[sort]
    rows = (await session.execute(base.order_by(*order, Review.id).offset(page.offset).limit(page.page_size))).all()
    return Page(
        items=[_out(review, name, user) for review, name in rows], total=total, page=page.page, page_size=page.page_size
    )


async def summary(session: AsyncSession, company_id: uuid.UUID, user: User | None) -> ReviewSummaryOut:
    company = await _active_company(session, company_id)
    rows = (
        await session.execute(
            select(Review.rating, func.count()).where(Review.company_id == company_id).group_by(Review.rating)
        )
    ).all()
    distribution = {stars: 0 for stars in range(1, 6)}
    distribution.update({int(rating): int(count) for rating, count in rows})
    my_review = None
    can_review = False
    if user is not None:
        mine = await session.scalar(select(Review).where(Review.company_id == company_id, Review.user_id == user.id))
        my_review = _out(mine, user.full_name, user) if mine else None
        can_review = await _has_completed_booking(session, company_id, user.id)
    return ReviewSummaryOut(
        rating_avg=float(company.rating_avg),
        rating_count=company.rating_count,
        distribution=distribution,
        my_review=my_review,
        can_review=can_review,
    )


async def _has_completed_booking(session: AsyncSession, company_id: uuid.UUID, user_id: uuid.UUID) -> bool:
    found = await session.scalar(
        select(Booking.id)
        .where(
            Booking.company_id == company_id,
            Booking.user_id == user_id,
            Booking.status == BookingStatus.CONFIRMED,
            Booking.no_show.is_(False),  # the venue says they never came: nothing to review
            Booking.end_at <= utcnow(),
        )
        .limit(1)
    )
    return found is not None


async def upsert_my_review(session: AsyncSession, company_id: uuid.UUID, user: User, data: ReviewIn) -> ReviewOut:
    # Locked: the venue's rating is recomputed below, and two first reviews sent at once by the same
    # person must not both try to insert.
    company = await _active_company(session, company_id, lock=True)
    if company.owner_id == user.id:
        raise Forbidden("You can't review your own company", code="own_company")
    if not await _has_completed_booking(session, company_id, user.id):
        raise Forbidden("You can review a venue after you have played there", code="review_requires_booking")
    review = await session.scalar(
        select(Review).where(Review.company_id == company_id, Review.user_id == user.id).with_for_update()
    )
    if review is None:
        review = Review(company_id=company_id, user_id=user.id, rating=data.rating, comment=data.comment)
        session.add(review)
        await session.flush()
        await push_events.review_posted(session, review, company, display_name(user.full_name))
    else:
        review.rating = data.rating
        review.comment = data.comment
    await session.flush()
    await recompute_rating(session, company_id)
    await session.refresh(review)
    return _out(review, user.full_name, user)


async def delete_my_review(session: AsyncSession, company_id: uuid.UUID, user: User) -> None:
    review = await session.scalar(select(Review).where(Review.company_id == company_id, Review.user_id == user.id))
    if review is None:
        raise NotFound("Review not found")
    await session.delete(review)
    await session.flush()
    await recompute_rating(session, company_id)


async def reply(session: AsyncSession, review_id: uuid.UUID, owner: User, text: str | None) -> ReviewOut:
    stmt = (
        select(Review, User.full_name)
        .join(User, User.id == Review.user_id)
        .join(Company, Company.id == Review.company_id)
        .where(Review.id == review_id)
    )
    if owner.role != UserRole.ADMIN:
        stmt = stmt.where(Company.owner_id == owner.id)
    row = (await session.execute(stmt)).first()
    if row is None:
        raise NotFound("Review not found")
    review, author = row
    had_reply = review.owner_reply is not None
    review.owner_reply = text
    review.owner_replied_at = utcnow() if text else None
    await session.flush()
    if text and not had_reply and review.user_id != owner.id:
        company = await session.get(Company, review.company_id)
        assert company is not None
        await push_events.review_replied(session, review, company)
    await session.refresh(review)
    return _out(review, author, owner)


async def recompute_rating(session: AsyncSession, company_id: uuid.UUID) -> None:
    avg, count = (
        await session.execute(select(func.avg(Review.rating), func.count()).where(Review.company_id == company_id))
    ).one()
    company = await session.get(Company, company_id, with_for_update=True)
    assert company is not None
    company.rating_count = int(count)
    company.rating_avg = Decimal(avg or 0).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _out(review: Review, author_full_name: str, viewer: User | None) -> ReviewOut:
    return ReviewOut(
        id=review.id,
        company_id=review.company_id,
        rating=review.rating,
        comment=review.comment,
        author_name=display_name(author_full_name),
        created_at=review.created_at,
        updated_at=review.updated_at,
        owner_reply=review.owner_reply,
        owner_replied_at=review.owner_replied_at,
        is_mine=viewer is not None and viewer.id == review.user_id,
    )
