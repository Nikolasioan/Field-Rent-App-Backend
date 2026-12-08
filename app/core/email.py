"""Outgoing email. Uses SMTP when configured, otherwise logs messages (development only)."""

import asyncio
import logging
import smtplib
import ssl
from email.message import EmailMessage
from typing import TYPE_CHECKING

import anyio

from app.core.config import get_settings

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)


def _send_sync(to: str, subject: str, body: str) -> None:
    settings = get_settings()
    msg = EmailMessage()
    msg["From"] = settings.smtp_from
    msg["To"] = to
    msg["Subject"] = subject
    msg.set_content(body)
    assert settings.smtp_host is not None
    with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=15) as smtp:
        if settings.smtp_starttls:
            smtp.starttls(context=ssl.create_default_context())
        if settings.smtp_username and settings.smtp_password:
            smtp.login(settings.smtp_username, settings.smtp_password.get_secret_value())
        smtp.send_message(msg)


async def send_email(to: str, subject: str, body: str) -> None:
    """Best effort: failures are logged, never raised, so they cannot break a request."""
    settings = get_settings()
    if not settings.smtp_host:
        if settings.is_production:
            logger.error("SMTP is not configured; email '%s' was not sent", subject)
        else:
            logger.info("[dev email] to=%s subject=%s\n%s", to, subject, body)
        return
    try:
        await anyio.to_thread.run_sync(_send_sync, to, subject, body)
    except Exception:
        logger.exception("Failed to send email '%s'", subject)


# --- Transactional outbox -------------------------------------------------------------------------
# Emails queued during a request are only sent after its database transaction commits, so a
# rolled-back booking never produces a "booking confirmed" email.

_OUTBOX_KEY = "email_outbox"
_background_tasks: set["asyncio.Task[None]"] = set()


def queue_email(session: "AsyncSession", to: str | None, subject: str, body: str) -> None:
    if to:
        session.info.setdefault(_OUTBOX_KEY, []).append((to, subject, body))


def dispatch_outbox(session: "AsyncSession") -> None:
    messages = session.info.pop(_OUTBOX_KEY, [])
    for to, subject, body in messages:
        task = asyncio.create_task(send_email(to, subject, body))
        _background_tasks.add(task)  # keep a reference until done
        task.add_done_callback(_background_tasks.discard)


def discard_outbox(session: "AsyncSession") -> None:
    session.info.pop(_OUTBOX_KEY, None)
