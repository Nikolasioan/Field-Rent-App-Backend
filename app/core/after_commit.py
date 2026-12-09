"""Run background work only once the request's transaction has committed.

    after_commit(session, "push", dispatch_due)

Callbacks registered under the same name run once per transaction. If the transaction rolls back,
nothing runs. Failures are logged, never raised: the request has already succeeded.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)

_KEY = "after_commit"
_tasks: set["asyncio.Task[None]"] = set()


def after_commit(session: "AsyncSession", name: str, callback: Callable[[], Awaitable[object]]) -> None:
    session.info.setdefault(_KEY, {})[name] = callback


async def _run(name: str, callback: Callable[[], Awaitable[object]]) -> None:
    try:
        await callback()
    except Exception:
        logger.exception("After-commit task '%s' failed", name)


def run_after_commit(session: "AsyncSession") -> None:
    callbacks: dict[str, Callable[[], Awaitable[object]]] = session.info.pop(_KEY, {})
    for name, callback in callbacks.items():
        task = asyncio.create_task(_run(name, callback))
        _tasks.add(task)
        task.add_done_callback(_tasks.discard)


def discard_after_commit(session: "AsyncSession") -> None:
    session.info.pop(_KEY, None)


async def wait_for_after_commit_tasks() -> None:
    while _tasks:
        await asyncio.gather(*list(_tasks), return_exceptions=True)
