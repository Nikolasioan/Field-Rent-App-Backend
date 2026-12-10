"""A wall against guessing discount codes.

Every code that turns out wrong counts against the person (and their IP). After too many in an hour
no code is even looked at until the hour is over, so a script can't try its way through the
alphabet: a right guess after the limit gets the same "too many attempts" answer as a wrong one.
"""

import logging
from collections.abc import Awaitable, Callable

from fastapi import Request

from app.core.config import get_settings
from app.core.errors import TooManyRequests
from app.core.rate_limit import client_ip, get_backend
from app.modules.promotions.service import PromoCodeRejected

logger = logging.getLogger(__name__)

SCOPE = "promo_code_fail"
MAX_WRONG_CODES = 10
WINDOW_SECONDS = 3600


def _keys(request: Request) -> list[str]:
    keys = [f"{SCOPE}:ip:{client_ip(request)}"]
    user_id = getattr(request.state, "user_id", None)
    if user_id:
        keys.append(f"{SCOPE}:u:{user_id}")
    return keys


async def ensure_allowed(request: Request) -> None:
    if not get_settings().rate_limits_enabled:
        return
    backend = get_backend()
    for key in _keys(request):
        try:
            count, reset_in = await backend.peek(key, WINDOW_SECONDS)
        except Exception:  # never take bookings down because Redis is unavailable
            logger.warning("Rate limit backend unavailable", exc_info=True)
            return
        if count >= MAX_WRONG_CODES:
            raise TooManyRequests(retry_after=reset_in)


async def record_failure(request: Request) -> None:
    if not get_settings().rate_limits_enabled:
        return
    backend = get_backend()
    for key in _keys(request):
        try:
            await backend.hit(key, WINDOW_SECONDS)
        except Exception:
            logger.warning("Rate limit backend unavailable", exc_info=True)
            return


async def guarded[T](request: Request, has_code: bool, action: Callable[[], Awaitable[T]]) -> T:
    """Run a request that may carry a code: refuse while blocked, count the code if it's wrong."""
    if has_code:
        await ensure_allowed(request)
    try:
        return await action()
    except PromoCodeRejected:
        await record_failure(request)
        raise
