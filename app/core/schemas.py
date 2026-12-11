"""Base schemas shared by every module."""

import unicodedata
from datetime import date, datetime
from typing import Annotated, Any

from pydantic import AfterValidator, AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints, model_validator

# Dates the API accepts at all. Anything outside is a typo or a probe, and far-off years overflow the
# date arithmetic (time zones, "+1 day") instead of failing cleanly.
MIN_DATE = date(2000, 1, 1)
MAX_DATE = date(2100, 12, 31)

# Line breaks and tabs are fine in free text; every other control character (NUL above all, which
# PostgreSQL refuses) is not.
_ALLOWED_CONTROLS = frozenset("\n\r\t")


def _bad_char(value: str, *, multiline: bool) -> bool:
    for char in value:
        if unicodedata.category(char) in ("Cc", "Cs") and not (multiline and char in _ALLOWED_CONTROLS):
            return True
        if not multiline and char in ("\u2028", "\u2029"):  # Unicode line and paragraph separators
            return True
    return False


def _check_strings(value: Any) -> None:
    """Every string in a request body, however deeply nested (settings, lists of players...)."""
    if isinstance(value, str):
        if _bad_char(value, multiline=True):
            raise ValueError("Text can't contain control characters")
    elif isinstance(value, dict):
        for key, item in value.items():
            _check_strings(key)
            _check_strings(item)
    elif isinstance(value, list | tuple):
        for item in value:
            _check_strings(item)


def _single_line(value: str) -> str:
    """Names and titles end up in email subjects and notification titles: one line only."""
    if _bad_char(value, multiline=False):
        raise ValueError("Use a single line without special characters")
    return value


def _in_range_date(value: date) -> date:
    if not MIN_DATE <= value <= MAX_DATE:
        raise ValueError(f"Date must be between {MIN_DATE.year} and {MAX_DATE.year}")
    return value


def _in_range_datetime(value: datetime) -> datetime:
    _in_range_date(value.date())
    return value


class RequestModel(BaseModel):
    """Base for request bodies: unknown fields are rejected (no mass-assignment), strings trimmed."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    @model_validator(mode="before")
    @classmethod
    def _no_control_characters(cls, data: Any) -> Any:
        _check_strings(data)
        return data


class ResponseModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class Page[T](ResponseModel):
    items: list[T]
    total: int
    page: int
    page_size: int

    @property
    def has_next(self) -> bool:
        return self.page * self.page_size < self.total


class PageParams(BaseModel):
    page: int = Field(1, ge=1, le=10_000)
    page_size: int = Field(20, ge=1, le=50)

    @property
    def offset(self) -> int:
        return (self.page - 1) * self.page_size


# Reusable constrained types
SingleLine = AfterValidator(_single_line)
Name = Annotated[str, StringConstraints(min_length=1, max_length=100), SingleLine]
ShortText = Annotated[str, StringConstraints(max_length=300)]
LongText = Annotated[str, StringConstraints(max_length=2000)]
# E.164-ish: optional +, digits, spaces, dashes, parentheses
Phone = Annotated[str, StringConstraints(min_length=6, max_length=32, pattern=r"^\+?[0-9 ()\-]{6,31}$")]

# Search boxes and other free text in query strings (request bodies are checked by RequestModel).
SearchText = Annotated[str, StringConstraints(max_length=100), SingleLine]

# Calendar dates and instants a client may send: within MIN_DATE..MAX_DATE.
ApiDate = Annotated[date, AfterValidator(_in_range_date)]
ApiDatetime = Annotated[AwareDatetime, AfterValidator(_in_range_datetime)]
NaiveOrAwareDatetime = Annotated[datetime, AfterValidator(_in_range_datetime)]
