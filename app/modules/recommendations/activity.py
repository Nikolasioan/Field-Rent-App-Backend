"""Recording, forgetting and expiring the browsing signal (venue page views).

Views are recorded by the server when a signed-in person opens a venue page, never through an
endpoint of their own: nothing extra is exposed, and a view can only ever shape the viewer's own
recommendations, so inflating it gains nothing.
"""

import uuid
from datetime import timedelta

from sqlalchemy import delete, func
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import SessionFactory
from app.core.time import utcnow
from app.modules.recommendations.models import VenueView
from app.modules.users.models import User

VIEW_RETENTION = timedelta(days=180)
# Re-opening the same page within this window (back and forth while choosing) counts once.
VIEW_DEBOUNCE = timedelta(minutes=30)
MAX_VIEW_COUNT = 1000


async def record_view(session: AsyncSession, user: User | None, company_id: uuid.UUID) -> None:
    if user is None or not user.personalization_enabled:
        return
    now = utcnow()
    stmt = insert(VenueView).values(user_id=user.id, company_id=company_id, view_count=1, last_viewed_at=now)
    stmt = stmt.on_conflict_do_update(
        index_elements=[VenueView.user_id, VenueView.company_id],
        set_={"view_count": func.least(VenueView.view_count + 1, MAX_VIEW_COUNT), "last_viewed_at": now},
        where=VenueView.last_viewed_at < now - VIEW_DEBOUNCE,
    )
    await session.execute(stmt)


async def forget_activity(session: AsyncSession, user_id: uuid.UUID) -> None:
    """Erase the browsing history kept for recommendations (personalisation off, account deleted).
    Bookings, favourites, reviews and follows are the person's own records and stay where they are."""
    await session.execute(delete(VenueView).where(VenueView.user_id == user_id))


async def purge_old_views() -> int:
    async with SessionFactory() as session, session.begin():
        result = await session.execute(delete(VenueView).where(VenueView.last_viewed_at < utcnow() - VIEW_RETENTION))
    return int(getattr(result, "rowcount", 0) or 0)
