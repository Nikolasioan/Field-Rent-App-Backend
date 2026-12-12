"""One-time App Attest challenges: issued by us, bound into Apple's attestation, used once.

Redis when configured (shared by every API process), otherwise process memory (development, tests).
"""

import asyncio
import base64
import secrets
import time
from typing import Protocol

from redis.asyncio import Redis

from app.core.config import get_settings

CHALLENGE_TTL_SECONDS = 300
_PREFIX = "app_attest:challenge:"
_MEMORY_LIMIT = 50_000  # outstanding challenges kept in memory, at most


def new_challenge() -> str:
    """32 random bytes, base64url without padding (43 characters)."""
    return base64.urlsafe_b64encode(secrets.token_bytes(32)).rstrip(b"=").decode()


class ChallengeStore(Protocol):
    async def issue(self) -> str: ...

    async def consume(self, challenge: str) -> bool:
        """True exactly once for a challenge we issued that hasn't expired."""
        ...


class RedisChallengeStore:
    def __init__(self, url: str) -> None:
        self._redis = Redis.from_url(url, decode_responses=True)

    async def issue(self) -> str:
        challenge = new_challenge()
        await self._redis.set(_PREFIX + challenge, "1", ex=CHALLENGE_TTL_SECONDS)
        return challenge

    async def consume(self, challenge: str) -> bool:
        return await self._redis.getdel(_PREFIX + challenge) is not None  # atomic: one winner


class MemoryChallengeStore:
    def __init__(self) -> None:
        self._expiry: dict[str, float] = {}
        self._lock = asyncio.Lock()

    async def issue(self) -> str:
        challenge = new_challenge()
        now = time.monotonic()
        async with self._lock:
            if len(self._expiry) >= _MEMORY_LIMIT:
                self._expiry = {c: t for c, t in self._expiry.items() if t > now}
                while len(self._expiry) >= _MEMORY_LIMIT:  # still full: drop the oldest
                    self._expiry.pop(next(iter(self._expiry)))
            self._expiry[challenge] = now + CHALLENGE_TTL_SECONDS
        return challenge

    async def consume(self, challenge: str) -> bool:
        async with self._lock:
            expires = self._expiry.pop(challenge, None)
        return expires is not None and expires > time.monotonic()


_store: ChallengeStore | None = None


def get_challenge_store() -> ChallengeStore:
    global _store
    if _store is None:
        url = get_settings().redis_url
        _store = RedisChallengeStore(url) if url else MemoryChallengeStore()
    return _store


def set_challenge_store(store: ChallengeStore | None) -> None:
    global _store
    _store = store
