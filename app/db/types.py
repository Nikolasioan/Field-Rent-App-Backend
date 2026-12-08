"""Shared column types."""

from enum import Enum
from typing import Any

from sqlalchemy import Enum as SAEnum


def pg_enum(enum_cls: type[Enum], name: str) -> SAEnum:
    """Native Postgres enum that stores the enum *values* (lowercase strings), not member names."""
    return SAEnum(
        enum_cls,
        name=name,
        values_callable=lambda members: [m.value for m in members],
        validate_strings=True,
    )


def enum_values(enum_cls: type[Enum]) -> list[Any]:
    return [m.value for m in enum_cls]
