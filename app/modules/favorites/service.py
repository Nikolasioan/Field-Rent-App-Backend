import uuid

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import NotFound, ValidationFailed
from app.core.schemas import Page, PageParams
from app.modules.companies.models import Company
from app.modules.companies.schemas import CompanySummaryOut
from app.modules.companies.service import search_companies
from app.modules.favorites.models import Favorite
from app.modules.users.models import User

MAX_FAVORITES = 200


async def add(session: AsyncSession, user: User, company_id: uuid.UUID) -> None:
    exists = await session.scalar(select(Company.id).where(Company.id == company_id, Company.is_active.is_(True)))
    if exists is None:
        raise NotFound("Company not found")
    count = await session.scalar(select(func.count()).where(Favorite.user_id == user.id)) or 0
    if count >= MAX_FAVORITES:
        raise ValidationFailed("You have too many favorites", code="limit_reached")
    await session.execute(insert(Favorite).values(user_id=user.id, company_id=company_id).on_conflict_do_nothing())


async def remove(session: AsyncSession, user: User, company_id: uuid.UUID) -> None:
    await session.execute(delete(Favorite).where(Favorite.user_id == user.id, Favorite.company_id == company_id))


async def list_favorites(session: AsyncSession, user: User, page: PageParams) -> Page[CompanySummaryOut]:
    return await search_companies(session, page=page, user=user, favorites_only=True)
