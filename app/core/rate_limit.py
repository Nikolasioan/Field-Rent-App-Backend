"""Fixed-window rate limiting backed by Redis (in-memory fallback for development and tests).

Usage as a route dependency:

    @router.post("/login", dependencies=[Depends(RateLimit("login", limit=10, window_seconds=60))])

Limits are keyed by client IP and, when the request is authenticated, also by user id, so neither
rotating IPs nor sharing one IP between many users defeats them.
"""

import asyncio
import logging
import time
from collections.abc import Callable
from typing import Protocol

from fastapi import Request
from redis.asyncio import Redis

from app.core.config import get_settings
from app.core.errors import TooManyRequests

logger = logging.getLogger(__name__)


class RateLimitBackend(Protocol):
    async def hit(self, key: str, window_seconds: int) -> tuple[int, int]:
        """Register one hit. Return (hits in current window, seconds until the window resets)."""
        ...

    async def peek(self, key: str, window_seconds: int) -> tuple[int, int]:
        """Hits in the current window so far, without adding one."""
        ...

    async def reset(self) -> None: ...


class RedisBackend:
    def __init__(self, url: str):
        self._redis = Redis.from_url(url, decode_responses=True)

    async def hit(self, key: str, window_seconds: int) -> tuple[int, int]:
        window = int(time.time() // window_seconds)
        redis_key = f"rl:{key}:{window}"
        async with self._redis.pipeline(transaction=True) as pipe:
            pipe.incr(redis_key)
            pipe.expire(redis_key, window_seconds + 1)
            count, _ = await pipe.execute()
        reset_in = window_seconds - int(time.time()) % window_seconds
        return int(count), reset_in

    async def peek(self, key: str, window_seconds: int) -> tuple[int, int]:
        window = int(time.time() // window_seconds)
        count = await self._redis.get(f"rl:{key}:{window}")
        return int(count or 0), window_seconds - int(time.time()) % window_seconds

    async def reset(self) -> None:
        async for key in self._redis.scan_iter("rl:*"):
            await self._redis.delete(key)


class MemoryBackend:
    def __init__(self) -> None:
        self._hits: dict[str, int] = {}
        self._lock = asyncio.Lock()

    async def hit(self, key: str, window_seconds: int) -> tuple[int, int]:
        window = int(time.time() // window_seconds)
        bucket = f"{key}:{window}"
        async with self._lock:
            self._hits[bucket] = self._hits.get(bucket, 0) + 1
            if len(self._hits) > 50_000:  # bounded memory
                self._hits.clear()
            count = self._hits[bucket]
        return count, window_seconds - int(time.time()) % window_seconds

    async def peek(self, key: str, window_seconds: int) -> tuple[int, int]:
        window = int(time.time() // window_seconds)
        return self._hits.get(f"{key}:{window}", 0), window_seconds - int(time.time()) % window_seconds

    async def reset(self) -> None:
        self._hits.clear()


_backend: RateLimitBackend | None = None


def get_backend() -> RateLimitBackend:
    global _backend
    if _backend is None:
        url = get_settings().redis_url
        _backend = RedisBackend(url) if url else MemoryBackend()
    return _backend


def set_backend(backend: RateLimitBackend) -> None:
    global _backend
    _backend = backend


def client_ip(request: Request) -> str:
    # Behind a reverse proxy, run uvicorn with --proxy-headers and --forwarded-allow-ips set to the
    # proxy address; Starlette then puts the real client address here. Never parse
    # X-Forwarded-For ourselves: clients can forge it.
    return request.client.host if request.client else "unknown"


class RateLimit:
    def __init__(
        self,
        scope: str,
        *,
        limit: int,
        window_seconds: int,
        key_func: Callable[[Request], str] | None = None,
    ):
        self.scope = scope
        self.limit = limit
        self.window_seconds = window_seconds
        self.key_func = key_func

    async def __call__(self, request: Request) -> None:
        await self.check(request, self.key_func(request) if self.key_func else None)

    async def check(self, request: Request, extra_key: str | None = None) -> None:
        if not get_settings().rate_limits_enabled:
            return
        keys = [f"{self.scope}:ip:{client_ip(request)}"]
        if extra_key:
            keys.append(f"{self.scope}:k:{extra_key}")
        user_id = getattr(request.state, "user_id", None)
        if user_id:
            keys.append(f"{self.scope}:u:{user_id}")

        backend = get_backend()
        for key in keys:
            try:
                count, reset_in = await backend.hit(key, self.window_seconds)
            except Exception:  # never take the API down because Redis is unavailable
                logger.warning("Rate limit backend unavailable", exc_info=True)
                return
            if count > self.limit:
                raise TooManyRequests(retry_after=reset_in)
