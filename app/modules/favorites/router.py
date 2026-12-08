import uuid

from fastapi import APIRouter, status

from app.api.deps import CurrentUser, Pagination, SessionDep
from app.core.schemas import Page
from app.modules.companies.schemas import CompanySummaryOut
from app.modules.favorites import service

router = APIRouter(prefix="/me/favorites", tags=["favorites"])


@router.get("", response_model=Page[CompanySummaryOut])
async def list_favorites(user: CurrentUser, session: SessionDep, page: Pagination) -> Page[CompanySummaryOut]:
    return await service.list_favorites(session, user, page)


@router.put("/{company_id}", status_code=status.HTTP_204_NO_CONTENT)
async def add_favorite(company_id: uuid.UUID, user: CurrentUser, session: SessionDep) -> None:
    await service.add(session, user, company_id)


@router.delete("/{company_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_favorite(company_id: uuid.UUID, user: CurrentUser, session: SessionDep) -> None:
    await service.remove(session, user, company_id)
