"""Security alerts: an email (always) and a push to the person's signed-in phones."""

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.auth import emails
from app.modules.auth.emails import SecurityEvent
from app.modules.notifications import events as push_events
from app.modules.users.models import User


async def security_alert(
    session: AsyncSession, user: User, event: SecurityEvent, *, to: str | None = None, detail: str = ""
) -> None:
    emails.security_notice(session, user, event, to=to, detail=detail)
    if event != "account_deleted":
        # Only the provider name goes in the push: never an email address on a lock screen.
        await push_events.security_event(session, user, event, detail if event.startswith("provider_") else "")
