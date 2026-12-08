import uuid
from enum import StrEnum
from typing import TYPE_CHECKING

from sqlalchemy import Boolean, CheckConstraint, ForeignKey, Integer, SmallInteger, String, Text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, TimestampMixin, UUIDPrimaryKeyMixin
from app.db.types import pg_enum

if TYPE_CHECKING:
    from app.modules.companies.models import Company


class Sport(StrEnum):
    FOOTBALL = "football"
    BASKETBALL = "basketball"
    TENNIS = "tennis"
    PADEL = "padel"
    VOLLEYBALL = "volleyball"


class Surface(StrEnum):
    NATURAL_GRASS = "natural_grass"
    ARTIFICIAL_TURF = "artificial_turf"
    CLAY = "clay"
    HARD = "hard"
    PARQUET = "parquet"
    SAND = "sand"
    SYNTHETIC = "synthetic"
    OTHER = "other"


class Field(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "fields"
    __table_args__ = (CheckConstraint("base_price_cents >= 0 AND base_price_cents <= 10000000", name="price_range"),)

    company_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("companies.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(80))
    sport: Mapped[Sport] = mapped_column(pg_enum(Sport, "sport"), index=True)
    surface: Mapped[Surface] = mapped_column(pg_enum(Surface, "surface"), default=Surface.OTHER)
    is_indoor: Mapped[bool] = mapped_column(Boolean, default=False)
    has_lighting: Mapped[bool] = mapped_column(Boolean, default=True)
    players_per_side: Mapped[int | None] = mapped_column(SmallInteger)  # e.g. 5 for 5x5 football
    description: Mapped[str | None] = mapped_column(Text)
    base_price_cents: Mapped[int] = mapped_column(Integer)  # default price of one slot
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)

    company: Mapped["Company"] = relationship(back_populates="fields", lazy="raise")
    photos: Mapped[list["FieldPhoto"]] = relationship(
        back_populates="field", order_by="FieldPhoto.position", lazy="selectin", cascade="all, delete-orphan"
    )


class FieldPhoto(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "field_photos"

    field_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("fields.id", ondelete="CASCADE"), index=True
    )
    path: Mapped[str] = mapped_column(String(200))
    position: Mapped[int] = mapped_column(Integer, default=0)

    field: Mapped[Field] = relationship(back_populates="photos", lazy="raise")
