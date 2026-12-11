import uuid

from fastapi import APIRouter, Depends

from app.api.deps import CurrentOwner, SessionDep
from app.core.rate_limit import RateLimit
from app.core.schemas import ApiDate
from app.modules.companies.service import get_owned_company
from app.modules.insights.periods import Period
from app.modules.insights.schemas import InsightsOut, TodayOut
from app.modules.insights.service import company_insights
from app.modules.insights.today import company_today

# Every route checks that the signed-in owner owns the venue (404 otherwise, like a missing one).
owner_router = APIRouter(prefix="/owner", tags=["owner · dashboard"])


@owner_router.get("/companies/{company_id}/dashboard", response_model=TodayOut)
async def today(company_id: uuid.UUID, owner: CurrentOwner, session: SessionDep) -> TodayOut:
    return await company_today(session, await get_owned_company(session, company_id, owner))


@owner_router.get(
    "/companies/{company_id}/insights",
    response_model=InsightsOut,
    # A year of a big venue is real work: generous for people, a wall for scripts.
    dependencies=[Depends(RateLimit("owner_insights", limit=240, window_seconds=3600))],
)
async def insights(
    company_id: uuid.UUID,
    owner: CurrentOwner,
    session: SessionDep,
    period: Period = Period.MONTH,
    date: ApiDate | None = None,
    end: ApiDate | None = None,
    field_id: uuid.UUID | None = None,
) -> InsightsOut:
    """`date` picks the period around it; for `period=custom` it's the first day and `end` the last
    (both included, at most a year)."""
    company = await get_owned_company(session, company_id, owner)
    return await company_insights(session, company, period, date, field_id, last=end)
