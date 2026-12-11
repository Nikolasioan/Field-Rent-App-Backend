import uuid

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.errors import Conflict, Unauthorized, ValidationFailed
from app.core.security import verify_password
from app.core.time import utcnow
from app.modules.auth import emails
from app.modules.auth.codes import consume_code, invalidate_codes, issue_code
from app.modules.auth.models import CodePurpose
from app.modules.auth.service import revoke_all_sessions
from app.modules.bookings.models import Booking, BookingStatus
from app.modules.companies.models import Company
from app.modules.favorites.models import Favorite
from app.modules.leagues.membership import leagues_needing_successor, release_user
from app.modules.notifications.service import forget_user as forget_notifications
from app.modules.recommendations.activity import forget_activity
from app.modules.reviews.models import Review
from app.modules.reviews.service import recompute_rating
from app.modules.users.models import User
from app.modules.users.schemas import UpdateMeRequest, UserOut


async def update_me(session: AsyncSession, user: User, data: UpdateMeRequest) -> UserOut:
    changes = data.model_dump(exclude_unset=True)
    if "full_name" in changes and changes["full_name"] is None:
        raise ValidationFailed("Name cannot be empty", code="required_field")
    if "personalization_enabled" in changes and changes["personalization_enabled"] is None:
        raise ValidationFailed("'personalization_enabled' cannot be empty", code="required_field")
    for key, value in changes.items():
        setattr(user, key, value)
    if changes.get("personalization_enabled") is False:
        await forget_activity(session, user.id)  # turning it off also erases what was learned
    await session.flush()
    return UserOut.model_validate(user)


async def send_deletion_code(session: AsyncSession, user: User) -> None:
    """Accounts without a password (Google/Facebook only) confirm deletion with an emailed code."""
    ttl = get_settings().email_code_ttl_minutes
    code = await issue_code(session, user, CodePurpose.ACCOUNT_DELETION, ttl)
    emails.account_deletion_code(session, user, code, ttl)


async def delete_account(session: AsyncSession, user: User, password: str | None, code: str | None) -> None:
    """GDPR / Play Store account deletion: personal data is erased, booking records are anonymised
    (companies keep their accounting history without knowing who the customer was)."""
    if user.password_hash is not None:
        if not password or not verify_password(password, user.password_hash):
            raise Unauthorized("Password is incorrect", code="invalid_credentials")
    elif not code:
        raise ValidationFailed("Enter the code we emailed you", code="code_required")
    now = utcnow()
    # A payment that was never finished (its hold ran out) is not a booking: the app shows it as
    # expired and offers no way to cancel it, so it must not stand in the way.
    upcoming = await session.scalar(
        select(func.count()).where(
            Booking.user_id == user.id,
            Booking.end_at > now,
            (Booking.status == BookingStatus.CONFIRMED)
            | ((Booking.status == BookingStatus.PENDING_PAYMENT) & (Booking.hold_expires_at > now)),
        )
    )
    if upcoming:
        raise Conflict("Cancel your upcoming bookings before deleting your account", code="has_upcoming_bookings")
    owned = await session.scalar(select(func.count()).where(Company.owner_id == user.id, Company.is_active.is_(True)))
    if owned:
        raise Conflict("Deactivate your companies before deleting your account", code="has_companies")
    orphaned = await leagues_needing_successor(session, user)
    if orphaned:
        raise Conflict(
            "Make someone else main coordinator of your leagues, or delete them, before deleting your account",
            code="sole_main_coordinator",
            details=[{"league_id": str(league.id), "name": league.name} for league in orphaned],
        )

    reviewed: list[uuid.UUID] = list(
        (await session.scalars(select(Review.company_id).where(Review.user_id == user.id))).all()
    )
    await session.execute(delete(Review).where(Review.user_id == user.id))
    for company_id in reviewed:
        await recompute_rating(session, company_id)
    await session.execute(delete(Favorite).where(Favorite.user_id == user.id))
    await forget_activity(session, user.id)
    bookings = (await session.scalars(select(Booking).where(Booking.user_id == user.id))).all()
    for booking in bookings:
        booking.customer_name = "Deleted user"
        booking.customer_phone = None
        booking.customer_email = None
        booking.notes = None

    if user.password_hash is None and code:
        await consume_code(session, user, CodePurpose.ACCOUNT_DELETION, code)

    await release_user(session, user)  # before the name goes: other coordinators are told who left
    emails.security_notice(session, user, "account_deleted")
    await forget_notifications(session, user.id)
    user.identities.clear()  # frees the Google/Facebook accounts to sign up again
    await invalidate_codes(session, user)
    await revoke_all_sessions(session, user.id)
    user.email = f"deleted-{user.id}@deleted.invalid"
    user.full_name = "Deleted user"
    user.phone = None
    user.password_hash = None
    user.email_verified_at = None
    user.is_active = False
    user.deleted_at = now
