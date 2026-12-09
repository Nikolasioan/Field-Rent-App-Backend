"""One-time email codes: issue, rate-limit re-sends, verify with an attempt limit."""

from datetime import timedelta

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.errors import TooManyRequests, ValidationFailed
from app.core.security import constant_time_equals, generate_numeric_code, hash_code
from app.core.time import utcnow
from app.modules.auth.models import CodePurpose, OneTimeCode
from app.modules.users.models import User


class InvalidCode(ValidationFailed):
    code = "invalid_code"
    message = "The code is invalid or has expired"


def _hash(user: User, purpose: CodePurpose, code: str) -> str:
    # Salted per user and purpose: a code for one thing can never be used for another.
    return hash_code(code, f"{user.id}:{purpose.value}")


async def _latest(session: AsyncSession, user: User, purpose: CodePurpose, *, lock: bool) -> OneTimeCode | None:
    query = (
        select(OneTimeCode)
        .where(OneTimeCode.user_id == user.id, OneTimeCode.purpose == purpose, OneTimeCode.used_at.is_(None))
        .order_by(OneTimeCode.created_at.desc())
        .limit(1)
    )
    if lock:
        query = query.with_for_update()
    return await session.scalar(query)


async def issue_code(
    session: AsyncSession,
    user: User,
    purpose: CodePurpose,
    ttl_minutes: int,
    *,
    target_email: str | None = None,
    enforce_cooldown: bool = True,
) -> str:
    """Create a new code (invalidating the previous one) and return it in clear text, to be emailed."""
    settings = get_settings()
    now = utcnow()
    previous = await _latest(session, user, purpose, lock=True)
    if enforce_cooldown and previous is not None:
        wait = settings.email_code_resend_seconds - int((now - previous.created_at).total_seconds())
        if wait > 0:
            raise TooManyRequests(retry_after=wait, message="Please wait a moment before asking for a new code")
    await session.execute(
        update(OneTimeCode)
        .where(OneTimeCode.user_id == user.id, OneTimeCode.purpose == purpose, OneTimeCode.used_at.is_(None))
        .values(used_at=now)
    )
    code = generate_numeric_code()
    session.add(
        OneTimeCode(
            user_id=user.id,
            purpose=purpose,
            code_hash=_hash(user, purpose, code),
            target_email=target_email,
            expires_at=now + timedelta(minutes=ttl_minutes),
            attempts=0,
            created_at=now,
        )
    )
    await session.flush()
    return code


async def consume_code(session: AsyncSession, user: User, purpose: CodePurpose, code: str) -> OneTimeCode:
    """Mark the code used and return it, or raise InvalidCode. Wrong guesses are counted even though
    the request fails, and the code dies after too many of them."""
    settings = get_settings()
    record = await _latest(session, user, purpose, lock=True)
    if record is None or record.expires_at <= utcnow() or record.attempts >= settings.password_reset_max_attempts:
        raise InvalidCode()
    if not constant_time_equals(record.code_hash, _hash(user, purpose, code)):
        record.attempts += 1
        await session.commit()  # keep the failed attempt; the request transaction will roll back
        raise InvalidCode()
    record.used_at = utcnow()
    return record


async def invalidate_codes(session: AsyncSession, user: User) -> None:
    await session.execute(
        update(OneTimeCode)
        .where(OneTimeCode.user_id == user.id, OneTimeCode.used_at.is_(None))
        .values(used_at=utcnow())
    )
