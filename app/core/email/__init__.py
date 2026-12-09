"""Outgoing email: a pluggable provider plus a transactional outbox.

Emails queued during a request are only sent after its database transaction commits, so a
rolled-back booking never produces a "booking confirmed" email and a failed sign-up never sends a
verification code. Delivery failures are logged, never raised, so they cannot break a request.
"""

import asyncio
import logging
from typing import TYPE_CHECKING

from app.core.config import get_settings
from app.core.email.providers import EmailProvider, MemoryProvider, OutgoingEmail, build_provider

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

__all__ = [
    "EmailProvider",
    "MemoryProvider",
    "OutgoingEmail",
    "discard_outbox",
    "dispatch_outbox",
    "get_email_provider",
    "queue_email",
    "send_email",
    "set_email_provider",
    "wait_for_pending_emails",
]

logger = logging.getLogger(__name__)

_provider: EmailProvider | None = None


def get_email_provider() -> EmailProvider:
    global _provider
    if _provider is None:
        _provider = build_provider(get_settings())
    return _provider


def set_email_provider(provider: EmailProvider | None) -> None:
    global _provider
    _provider = provider


async def send_email(to: str, subject: str, body: str, html: str | None = None) -> None:
    """Send now. Best effort: failures are logged, never raised."""
    try:
        await get_email_provider().send(OutgoingEmail(to=to, subject=subject, text=body, html=html))
    except Exception:
        logger.exception("Failed to send email '%s'", subject)


# --- Transactional outbox -------------------------------------------------------------------------

_OUTBOX_KEY = "email_outbox"
_background_tasks: set["asyncio.Task[None]"] = set()


def queue_email(session: "AsyncSession", to: str | None, subject: str, body: str, html: str | None = None) -> None:
    if to:
        session.info.setdefault(_OUTBOX_KEY, []).append(OutgoingEmail(to=to, subject=subject, text=body, html=html))


def dispatch_outbox(session: "AsyncSession") -> None:
    messages: list[OutgoingEmail] = session.info.pop(_OUTBOX_KEY, [])
    for message in messages:
        task = asyncio.create_task(send_email(message.to, message.subject, message.text, message.html))
        _background_tasks.add(task)  # keep a reference until done
        task.add_done_callback(_background_tasks.discard)


def discard_outbox(session: "AsyncSession") -> None:
    session.info.pop(_OUTBOX_KEY, None)


async def wait_for_pending_emails() -> None:
    """Wait until every dispatched email has been handed to the provider (tests, graceful shutdown)."""
    while _background_tasks:
        await asyncio.gather(*list(_background_tasks), return_exceptions=True)
