"""Async SQLAlchemy engine and session management."""

from collections.abc import AsyncIterator

from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine

from app.core.after_commit import discard_after_commit, run_after_commit
from app.core.config import get_settings
from app.core.email import discard_outbox, dispatch_outbox

_settings = get_settings()

engine: AsyncEngine = create_async_engine(
    _settings.database_url,
    pool_size=_settings.database_pool_size,
    pool_pre_ping=True,
)

SessionFactory = async_sessionmaker(engine, expire_on_commit=False, autoflush=False)


async def get_session() -> AsyncIterator[AsyncSession]:
    """FastAPI dependency: one session (and transaction) per request.

    The transaction is committed when the endpoint returns normally and rolled back on any error,
    so services never need to remember to commit.
    """
    async with SessionFactory() as session:
        try:
            yield session
            await session.commit()
            dispatch_outbox(session)
            run_after_commit(session)
        except Exception:
            await session.rollback()
            discard_outbox(session)
            discard_after_commit(session)
            raise
