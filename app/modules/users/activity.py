"""Remember which days people use the app, for the admin console's growth statistics.

Called on every signed-in request, but writes at most once per person per day: the person's row
already says which day it last recorded.
"""

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.time import platform_today
from app.modules.users.models import User, UserActivityDay


async def mark_active(session: AsyncSession, user: User) -> None:
    today = platform_today()
    if user.last_active_on == today:
        return
    user.last_active_on = today
    await session.execute(insert(UserActivityDay).values(user_id=user.id, day=today).on_conflict_do_nothing())
