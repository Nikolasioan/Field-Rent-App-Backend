import uuid

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import Conflict, Unauthorized, ValidationFailed
from app.core.security import hash_password, verify_password
from app.core.time import utcnow
from app.modules.auth.service import revoke_all_sessions
from app.modules.bookings.models import Booking, BookingStatus
from app.modules.companies.models import Company
from app.modules.favorites.models import Favorite
from app.modules.reviews.models import Review
from app.modules.reviews.service import recompute_rating
from app.modules.users.models import User
from app.modules.users.schemas import UpdateMeRequest, UserOut


async def update_me(session: AsyncSession, user: User, data: UpdateMeRequest) -> UserOut:
    changes = data.model_dump(exclude_unset=True)
    if "full_name" in changes and changes["full_name"] is None:
        raise ValidationFailed("Name cannot be empty", code="required_field")
    for key, value in changes.items():
        setattr(user, key, value)
    await session.flush()
    return UserOut.model_validate(user)


async def change_password(session: AsyncSession, user: User, current: str, new: str) -> None:
    if not verify_password(current, user.password_hash):
        raise Unauthorized("Current password is incorrect", code="invalid_credentials")
    if current == new:
        raise ValidationFailed("The new password must be different", code="same_password")
    user.password_hash = hash_password(new)
    await revoke_all_sessions(session, user.id)  # sign out every other device


async def delete_account(session: AsyncSession, user: User, password: str) -> None:
    """GDPR / Play Store account deletion: personal data is erased, booking records are anonymised
    (companies keep their accounting history without knowing who the customer was)."""
    if not verify_password(password, user.password_hash):
        raise Unauthorized("Password is incorrect", code="invalid_credentials")
    now = utcnow()
    upcoming = await session.scalar(
        select(func.count()).where(
            Booking.user_id == user.id,
            Booking.status.in_([BookingStatus.CONFIRMED, BookingStatus.PENDING_PAYMENT]),
            Booking.end_at > now,
        )
    )
    if upcoming:
        raise Conflict("Cancel your upcoming bookings before deleting your account", code="has_upcoming_bookings")
    owned = await session.scalar(select(func.count()).where(Company.owner_id == user.id, Company.is_active.is_(True)))
    if owned:
        raise Conflict("Deactivate your companies before deleting your account", code="has_companies")

    reviewed: list[uuid.UUID] = list(
        (await session.scalars(select(Review.company_id).where(Review.user_id == user.id))).all()
    )
    await session.execute(delete(Review).where(Review.user_id == user.id))
    for company_id in reviewed:
        await recompute_rating(session, company_id)
    await session.execute(delete(Favorite).where(Favorite.user_id == user.id))
    bookings = (await session.scalars(select(Booking).where(Booking.user_id == user.id))).all()
    for booking in bookings:
        booking.customer_name = "Deleted user"
        booking.customer_phone = None
        booking.customer_email = None
        booking.notes = None

    await revoke_all_sessions(session, user.id)
    user.email = f"deleted-{user.id}@deleted.invalid"
    user.full_name = "Deleted user"
    user.phone = None
    user.password_hash = hash_password(uuid.uuid4().hex)
    user.is_active = False
    user.deleted_at = now
