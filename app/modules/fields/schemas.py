import uuid
from typing import Annotated

from pydantic import Field as PydField
from pydantic import StringConstraints

from app.core.schemas import LongText, RequestModel, ResponseModel, SingleLine
from app.modules.fields.models import Sport, Surface

FieldName = Annotated[str, StringConstraints(min_length=1, max_length=80), SingleLine]
PriceCents = Annotated[int, PydField(ge=0, le=10_000_000)]


class FieldCreate(RequestModel):
    name: FieldName
    sport: Sport
    surface: Surface = Surface.OTHER
    is_indoor: bool = False
    has_lighting: bool = True
    players_per_side: Annotated[int, PydField(ge=1, le=11)] | None = None
    description: LongText | None = None
    base_price_cents: PriceCents
    sort_order: Annotated[int, PydField(ge=0, le=1000)] = 0


class FieldUpdate(RequestModel):
    name: FieldName | None = None
    sport: Sport | None = None
    surface: Surface | None = None
    is_indoor: bool | None = None
    has_lighting: bool | None = None
    players_per_side: Annotated[int, PydField(ge=1, le=11)] | None = None
    description: LongText | None = None
    base_price_cents: PriceCents | None = None
    sort_order: Annotated[int, PydField(ge=0, le=1000)] | None = None
    is_active: bool | None = None
    # Closing a field with bookings ahead: the owner confirms they are cancelled (and refunded).
    cancel_upcoming_bookings: bool = False
    cancellation_reason: Annotated[str, StringConstraints(strip_whitespace=True, max_length=300)] | None = None


class FieldPhotoOut(ResponseModel):
    id: uuid.UUID
    url: str


class FieldOut(ResponseModel):
    id: uuid.UUID
    company_id: uuid.UUID
    name: str
    sport: Sport
    surface: Surface
    is_indoor: bool
    has_lighting: bool
    players_per_side: int | None
    description: str | None
    base_price_cents: int
    currency: str
    photos: list[FieldPhotoOut]
    is_active: bool
