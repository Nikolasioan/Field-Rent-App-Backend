"""Small helpers for the admin lists: text search and pagination."""

from typing import Any

from sqlalchemy import ColumnElement, Select, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.schemas import PageParams


def escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def contains_any(text: str, *columns: Any) -> ColumnElement[bool]:
    """Case-insensitive "contains" on any of the columns; LIKE wildcards in the input are literal."""
    pattern = f"%{escape_like(text.strip())}%"
    return or_(*(column.ilike(pattern, escape="\\") for column in columns))


async def count(session: AsyncSession, stmt: Select[*tuple[Any, ...]]) -> int:
    return int(await session.scalar(select(func.count()).select_from(stmt.order_by(None).subquery())) or 0)


def page_of[*Ts](stmt: Select[*Ts], page: PageParams) -> Select[*Ts]:
    return stmt.offset(page.offset).limit(page.page_size)
