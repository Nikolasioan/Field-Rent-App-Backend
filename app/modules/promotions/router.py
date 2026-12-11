import uuid

from fastapi import APIRouter, Depends, Request, status

from app.api.deps import CurrentOwner, CurrentUser, SessionDep
from app.core.errors import ValidationFailed
from app.core.rate_limit import RateLimit
from app.core.schemas import ApiDate
from app.modules.bookings.service import resolve_slots
from app.modules.companies.service import get_owned_company
from app.modules.fields.service import get_public_field
from app.modules.promotions import results, service
from app.modules.promotions.guard import guarded
from app.modules.promotions.schemas import PromotionIn, PromotionOut, PromotionResultOut, QuoteIn, QuoteOut

router = APIRouter(tags=["promotions"])
# Every owner route checks the venue (or promotion) belongs to the signed-in owner: 404 otherwise.
owner_router = APIRouter(prefix="/owner", tags=["owner · promotions"])


@router.post(
    "/bookings/quote",
    response_model=QuoteOut,
    dependencies=[Depends(RateLimit("booking_quote", limit=120, window_seconds=3600))],
)
async def quote(request: Request, data: QuoteIn, user: CurrentUser, session: SessionDep) -> QuoteOut:
    """The price of these slots for this person, with the best deal or the code they typed. Changes
    nothing: the booking itself works the price out again."""

    async def run() -> QuoteOut:
        field = await get_public_field(session, data.field_id)
        chain = await resolve_slots(session, field, data.start_at, data.slot_count, enforce_window=True)
        price = await service.price_booking(
            session, company=field.company, field=field, chain=chain, user=user, code=data.promo_code, lock=False
        )
        return QuoteOut(
            list_price_cents=price.list_price_cents,
            discount_cents=price.discount_cents,
            price_cents=price.price_cents,
            currency=service.currency(),
            promotion=price.applied(),
            code_status=price.code_status,
        )

    return await guarded(request, data.promo_code is not None, run)


_writes = Depends(RateLimit("owner_promotions", limit=120, window_seconds=3600))


@owner_router.get("/companies/{company_id}/promotions", response_model=list[PromotionOut])
async def list_promotions(company_id: uuid.UUID, owner: CurrentOwner, session: SessionDep) -> list[PromotionOut]:
    return await service.list_promotions(session, await get_owned_company(session, company_id, owner))


@owner_router.post(
    "/companies/{company_id}/promotions",
    response_model=PromotionOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=[_writes],
)
async def create_promotion(
    company_id: uuid.UUID, data: PromotionIn, owner: CurrentOwner, session: SessionDep
) -> PromotionOut:
    company = await get_owned_company(session, company_id, owner, for_update=True)
    return await service.create_promotion(session, company, data)


@owner_router.get(
    "/companies/{company_id}/promotions/results",
    response_model=list[PromotionResultOut],
    dependencies=[Depends(RateLimit("owner_insights", limit=240, window_seconds=3600))],
)
async def company_results(
    company_id: uuid.UUID,
    owner: CurrentOwner,
    session: SessionDep,
    start: ApiDate | None = None,
    end: ApiDate | None = None,
) -> list[PromotionResultOut]:
    """How the promotions that ran between start and end (exclusive) did, for the dashboard."""
    if start is not None and end is not None and (end <= start or (end - start).days > 400):
        raise ValidationFailed("Pick a shorter range", code="invalid_range")
    company = await get_owned_company(session, company_id, owner)
    return await results.company_results(session, company, start, end)


@owner_router.get("/promotions/{promotion_id}", response_model=PromotionResultOut)
async def get_promotion(promotion_id: uuid.UUID, owner: CurrentOwner, session: SessionDep) -> PromotionResultOut:
    promo, company = await service.get_owned_promotion(session, owner, promotion_id)
    return await results.promotion_result(session, company, promo)


@owner_router.put("/promotions/{promotion_id}", response_model=PromotionOut, dependencies=[_writes])
async def update_promotion(
    promotion_id: uuid.UUID, data: PromotionIn, owner: CurrentOwner, session: SessionDep
) -> PromotionOut:
    return await service.update_promotion(session, owner, promotion_id, data)


@owner_router.post("/promotions/{promotion_id}/pause", response_model=PromotionOut, dependencies=[_writes])
async def pause_promotion(promotion_id: uuid.UUID, owner: CurrentOwner, session: SessionDep) -> PromotionOut:
    return await service.set_paused(session, owner, promotion_id, True)


@owner_router.post("/promotions/{promotion_id}/resume", response_model=PromotionOut, dependencies=[_writes])
async def resume_promotion(promotion_id: uuid.UUID, owner: CurrentOwner, session: SessionDep) -> PromotionOut:
    return await service.set_paused(session, owner, promotion_id, False)


@owner_router.post("/promotions/{promotion_id}/end", response_model=PromotionOut, dependencies=[_writes])
async def end_promotion(promotion_id: uuid.UUID, owner: CurrentOwner, session: SessionDep) -> PromotionOut:
    return await service.end_promotion(session, owner, promotion_id)


@owner_router.delete("/promotions/{promotion_id}", status_code=status.HTTP_204_NO_CONTENT, dependencies=[_writes])
async def delete_promotion(promotion_id: uuid.UUID, owner: CurrentOwner, session: SessionDep) -> None:
    await service.delete_promotion(session, owner, promotion_id)
