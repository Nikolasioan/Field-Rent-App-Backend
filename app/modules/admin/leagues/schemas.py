import uuid
from datetime import datetime
from enum import StrEnum

from app.core.schemas import ResponseModel, SearchText
from app.modules.admin.schemas import ListQuery
from app.modules.fields.models import Sport
from app.modules.leagues.models import LeagueFormat


class LeagueVisibility(StrEnum):
    PUBLIC = "public"
    PRIVATE = "private"


class LeagueFilters(ListQuery):
    q: SearchText | None = None
    sport: Sport | None = None
    visibility: LeagueVisibility | None = None
    company_id: uuid.UUID | None = None


class CoordinatorOut(ResponseModel):
    user_id: uuid.UUID
    full_name: str
    email: str
    role: str


class AdminLeagueOut(ResponseModel):
    id: uuid.UUID
    name: str
    season: str | None
    sport: Sport
    format: LeagueFormat
    is_public: bool
    company_id: uuid.UUID | None
    company_name: str | None
    teams: int
    matches: int
    completed_matches: int
    members: int
    created_at: datetime


class AdminLeagueDetailOut(AdminLeagueOut):
    description: str | None
    timezone: str
    accepts_requests: bool
    coordinators: list[CoordinatorOut]
