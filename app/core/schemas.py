"""Base schemas shared by every module."""

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints


class RequestModel(BaseModel):
    """Base for request bodies: unknown fields are rejected (no mass-assignment), strings trimmed."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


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
Name = Annotated[str, StringConstraints(min_length=1, max_length=100)]
ShortText = Annotated[str, StringConstraints(max_length=300)]
LongText = Annotated[str, StringConstraints(max_length=2000)]
# E.164-ish: optional +, digits, spaces, dashes, parentheses
Phone = Annotated[str, StringConstraints(min_length=6, max_length=32, pattern=r"^\+?[0-9 ()\-]{6,31}$")]
