import uuid
from typing import Annotated

from fastapi import APIRouter, Query, Request, status

from app.api.deps import SessionDep
from app.core.schemas import Page
from app.modules.admin.deps import AdminContext, require
from app.modules.admin.leagues import service
from app.modules.admin.leagues.schemas import AdminLeagueDetailOut, AdminLeagueOut, LeagueFilters
from app.modules.admin.permissions import Permission
from app.modules.admin.reviews.schemas import RemoveIn

router = APIRouter(prefix="/leagues", tags=["admin · leagues"])

Viewer = Annotated[AdminContext, require(Permission.VIEW)]


@router.get("", response_model=Page[AdminLeagueOut])
async def list_leagues(
    _: Viewer, filters: Annotated[LeagueFilters, Query()], session: SessionDep
) -> Page[AdminLeagueOut]:
    return await service.list_leagues(session, filters)


@router.get("/{league_id}", response_model=AdminLeagueDetailOut)
async def league_detail(_: Viewer, league_id: uuid.UUID, session: SessionDep) -> AdminLeagueDetailOut:
    return await service.league_detail(session, league_id)


@router.post("/{league_id}/remove", status_code=status.HTTP_204_NO_CONTENT)
async def remove_league(
    request: Request,
    league_id: uuid.UUID,
    data: RemoveIn,
    ctx: Annotated[AdminContext, require(Permission.MODERATE_CONTENT, step_up=True)],
    session: SessionDep,
) -> None:
    await service.remove_league(session, request, ctx, league_id, data.reason, data.notify)
