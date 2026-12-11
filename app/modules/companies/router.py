import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, UploadFile, status

from app.api.deps import CurrentOwner, OptionalUser, Pagination, SessionDep, VerifiedOwner
from app.core.integrity import RequireIntegrity
from app.core.schemas import Page, SearchText
from app.modules.companies import service
from app.modules.companies.schemas import (
    CompanyCreate,
    CompanyDetailOut,
    CompanySummaryOut,
    CompanyUpdate,
    OwnerCompanyOut,
)
from app.modules.companies.service import CompanySort
from app.modules.fields.models import Sport
from app.modules.media.storage import save_image


def _round(value: float | None, digits: int) -> float | None:
    return None if value is None else round(value, digits)


public_router = APIRouter(prefix="/companies", tags=["companies"])
owner_router = APIRouter(prefix="/owner/companies", tags=["owner · companies"])


@public_router.get("", response_model=Page[CompanySummaryOut])
async def search(
    session: SessionDep,
    user: OptionalUser,
    page: Pagination,
    q: SearchText | None = None,
    city: SearchText | None = None,
    sport: Sport | None = None,
    lat: Annotated[float | None, Query(ge=-90, le=90)] = None,
    lng: Annotated[float | None, Query(ge=-180, le=180)] = None,
    radius_km: Annotated[float | None, Query(gt=0, le=500)] = None,
    min_rating: Annotated[float | None, Query(ge=0, le=5)] = None,
    sort: CompanySort = CompanySort.RECOMMENDED,
    deals_only: bool = False,
) -> Page[CompanySummaryOut]:
    return await service.search_companies(
        session,
        page=page,
        user=user,
        query=q or None,
        city=city or None,
        sport=sport,
        # Rounded: about 10 cm is plenty, and denormal floats would underflow in the distance maths.
        lat=_round(lat, 6),
        lng=_round(lng, 6),
        radius_km=_round(radius_km, 3),
        min_rating=_round(min_rating, 2),
        sort=sort,
        deals_only=deals_only,
    )


@public_router.get("/{company_id}", response_model=CompanyDetailOut)
async def get_company(company_id: uuid.UUID, session: SessionDep, user: OptionalUser) -> CompanyDetailOut:
    return await service.get_public_company(session, company_id, user)


@owner_router.get("", response_model=list[OwnerCompanyOut])
async def my_companies(owner: CurrentOwner, session: SessionDep) -> list[OwnerCompanyOut]:
    return await service.list_owned_companies(session, owner)


@owner_router.post(
    "",
    response_model=OwnerCompanyOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(RequireIntegrity("create_venue"))],
)
async def create_company(data: CompanyCreate, owner: VerifiedOwner, session: SessionDep) -> OwnerCompanyOut:
    return await service.create_company(session, owner, data)


@owner_router.get("/{company_id}", response_model=OwnerCompanyOut)
async def get_my_company(company_id: uuid.UUID, owner: CurrentOwner, session: SessionDep) -> OwnerCompanyOut:
    return await service.get_owner_company(session, company_id, owner)


@owner_router.patch("/{company_id}", response_model=OwnerCompanyOut)
async def update_company(
    company_id: uuid.UUID, data: CompanyUpdate, owner: CurrentOwner, session: SessionDep
) -> OwnerCompanyOut:
    return await service.update_company(session, company_id, owner, data)


@owner_router.put("/{company_id}/images/{kind}", response_model=OwnerCompanyOut)
async def upload_company_image(
    company_id: uuid.UUID,
    kind: Literal["logo", "cover"],
    file: UploadFile,
    owner: CurrentOwner,
    session: SessionDep,
) -> OwnerCompanyOut:
    await service.get_owned_company(session, company_id, owner)  # authorise before touching the file
    path = await save_image(file, f"companies/{company_id}", max_side=512 if kind == "logo" else 1600)
    return await service.set_company_image(session, company_id, owner, kind, path)
