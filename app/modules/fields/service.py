import uuid

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.config import get_settings
from app.core.errors import NotFound, ValidationFailed
from app.modules.companies.models import Company
from app.modules.fields.models import Field, FieldPhoto
from app.modules.fields.schemas import FieldCreate, FieldOut, FieldPhotoOut, FieldUpdate
from app.modules.media.storage import delete_image, media_url
from app.modules.users.models import User, UserRole

MAX_FIELDS_PER_COMPANY = 50
MAX_PHOTOS_PER_FIELD = 10


def field_out(field: Field) -> FieldOut:
    return FieldOut(
        id=field.id,
        company_id=field.company_id,
        name=field.name,
        sport=field.sport,
        surface=field.surface,
        is_indoor=field.is_indoor,
        has_lighting=field.has_lighting,
        players_per_side=field.players_per_side,
        description=field.description,
        base_price_cents=field.base_price_cents,
        currency=get_settings().currency,
        photos=[FieldPhotoOut(id=p.id, url=media_url(p.path) or "") for p in field.photos],
        is_active=field.is_active,
    )


async def get_public_field(session: AsyncSession, field_id: uuid.UUID) -> Field:
    """An active field of an active company, with its company loaded."""
    field = await session.scalar(
        select(Field)
        .join(Company, Company.id == Field.company_id)
        .where(Field.id == field_id, Field.is_active.is_(True), Company.is_active.is_(True))
        .options(selectinload(Field.company))
    )
    if field is None:
        raise NotFound("Field not found")
    return field


async def get_owned_field(
    session: AsyncSession, field_id: uuid.UUID, owner: User, *, for_update: bool = False
) -> Field:
    stmt = (
        select(Field)
        .join(Company, Company.id == Field.company_id)
        .where(Field.id == field_id)
        .options(selectinload(Field.company))
    )
    if owner.role != UserRole.ADMIN:
        stmt = stmt.where(Company.owner_id == owner.id)
    if for_update:
        stmt = stmt.with_for_update(of=Field)
    field = await session.scalar(stmt)
    if field is None:
        raise NotFound("Field not found")
    return field


async def create_field(session: AsyncSession, company: Company, data: FieldCreate) -> FieldOut:
    count = await session.scalar(select(func.count()).where(Field.company_id == company.id)) or 0
    if count >= MAX_FIELDS_PER_COMPANY:
        raise ValidationFailed("This company has reached the maximum number of fields", code="limit_reached")
    field = Field(company_id=company.id, is_active=True, **data.model_dump())
    field.photos = []
    session.add(field)
    await session.flush()
    return field_out(field)


async def update_field(session: AsyncSession, field: Field, data: FieldUpdate) -> FieldOut:
    """The caller holds the field's row lock, which also keeps new bookings out while it closes."""
    changes = data.model_dump(exclude_unset=True, exclude={"cancel_upcoming_bookings", "cancellation_reason"})
    closing = changes.get("is_active") is False and field.is_active
    for key, value in changes.items():
        if value is None and key not in ("players_per_side", "description"):
            raise ValidationFailed(f"'{key}' cannot be empty", code="required_field")
    if closing:  # after the checks above, so nothing is cancelled and refunded for a rejected change
        from app.modules.bookings.service import release_for_closure  # bookings depends on fields

        await release_for_closure(
            session,
            field_id=field.id,
            cancel=data.cancel_upcoming_bookings,
            reason=data.cancellation_reason or "The field is closed on the app",
        )
    for key, value in changes.items():
        setattr(field, key, value)
    await session.flush()
    return field_out(field)


async def add_photo(session: AsyncSession, field: Field, path: str) -> FieldOut:
    if len(field.photos) >= MAX_PHOTOS_PER_FIELD:
        await delete_image(path)
        raise ValidationFailed(f"A field can have at most {MAX_PHOTOS_PER_FIELD} photos", code="limit_reached")
    position = max((p.position for p in field.photos), default=-1) + 1
    field.photos.append(FieldPhoto(path=path, position=position))
    await session.flush()
    return field_out(field)


async def delete_photo(session: AsyncSession, field: Field, photo_id: uuid.UUID) -> FieldOut:
    photo = next((p for p in field.photos if p.id == photo_id), None)
    if photo is None:
        raise NotFound("Photo not found")
    field.photos.remove(photo)
    await session.flush()
    await delete_image(photo.path)
    return field_out(field)
