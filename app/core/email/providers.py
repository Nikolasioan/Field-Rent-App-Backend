"""Email delivery backends.

Pick one with EMAIL_PROVIDER:
- ``console``: log every message (development; the default when SMTP is not configured)
- ``smtp``: any SMTP relay (Amazon SES, SendGrid, Mailgun, Brevo, Postmark, Gmail Workspace, ...)
- ``memory``: keep messages in a list (tests)

Every provider receives a fully rendered message, so adding another one (an HTTP API, a queue) only
means implementing ``send``.
"""

import logging
import smtplib
import ssl
from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from typing import Protocol

import anyio

from app.core.config import Settings

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class OutgoingEmail:
    to: str
    subject: str
    text: str
    html: str | None = None


class EmailProvider(Protocol):
    async def send(self, message: OutgoingEmail) -> None: ...


class ConsoleProvider:
    """Prints messages to the log instead of sending them. Never used in production."""

    async def send(self, message: OutgoingEmail) -> None:
        logger.info("[dev email] to=%s subject=%s\n%s", message.to, message.subject, message.text)


class MemoryProvider:
    def __init__(self) -> None:
        self.outbox: list[OutgoingEmail] = []

    async def send(self, message: OutgoingEmail) -> None:
        self.outbox.append(message)


class SmtpProvider:
    def __init__(self, settings: Settings) -> None:
        if not settings.smtp_host:
            raise ValueError("SMTP_HOST is required for the smtp email provider")
        self._host = settings.smtp_host
        self._port = settings.smtp_port
        self._username = settings.smtp_username
        self._password = settings.smtp_password.get_secret_value() if settings.smtp_password else None
        self._sender = settings.smtp_from
        self._starttls = settings.smtp_starttls
        self._ssl = settings.smtp_ssl

    async def send(self, message: OutgoingEmail) -> None:
        await anyio.to_thread.run_sync(self._send_sync, message)

    def _send_sync(self, message: OutgoingEmail) -> None:
        msg = EmailMessage()
        msg["From"] = self._sender
        msg["To"] = message.to
        msg["Subject"] = message.subject
        msg["Date"] = formatdate(localtime=False)
        msg["Message-ID"] = make_msgid(domain=self._sender.rsplit("@", 1)[-1].strip("> "))
        msg.set_content(message.text)
        if message.html:
            msg.add_alternative(message.html, subtype="html")
        context = ssl.create_default_context()
        smtp: smtplib.SMTP
        if self._ssl:
            smtp = smtplib.SMTP_SSL(self._host, self._port, timeout=15, context=context)
        else:
            smtp = smtplib.SMTP(self._host, self._port, timeout=15)
        with smtp:
            if self._starttls and not self._ssl:
                smtp.starttls(context=context)
            if self._username and self._password:
                smtp.login(self._username, self._password)
            smtp.send_message(msg)


def build_provider(settings: Settings) -> EmailProvider:
    name = settings.email_provider or ("smtp" if settings.smtp_host else "console")
    if name == "smtp":
        return SmtpProvider(settings)
    if name == "memory":
        return MemoryProvider()
    if name == "console":
        return ConsoleProvider()
    raise ValueError(f"Unknown EMAIL_PROVIDER '{name}'")
