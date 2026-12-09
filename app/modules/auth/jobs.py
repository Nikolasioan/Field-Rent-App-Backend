"""Housekeeping: delete refresh tokens and one-time codes that can never be used again."""

from datetime import timedelta

from sqlalchemy import delete, or_

from app.core.database import SessionFactory
from app.core.time import utcnow
from app.modules.auth.models import OneTimeCode, RefreshToken

# Revoked tokens are kept for a while so reuse of a stolen token is still detected.
_KEEP_REVOKED = timedelta(days=30)
_KEEP_CODES = timedelta(days=7)


async def purge_expired_credentials() -> int:
    now = utcnow()
    async with SessionFactory() as session, session.begin():
        tokens = await session.execute(
            delete(RefreshToken).where(
                or_(RefreshToken.expires_at < now, RefreshToken.revoked_at < now - _KEEP_REVOKED)
            )
        )
        codes = await session.execute(delete(OneTimeCode).where(OneTimeCode.expires_at < now - _KEEP_CODES))
    return int(tokens.rowcount) + int(codes.rowcount)  # type: ignore[attr-defined]
