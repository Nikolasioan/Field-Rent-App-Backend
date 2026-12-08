import uuid
from datetime import datetime
from typing import Annotated

from pydantic import StringConstraints, field_validator

from app.core.schemas import Name, Phone, RequestModel, ResponseModel
from app.modules.users.models import UserRole

Password = Annotated[str, StringConstraints(min_length=8, max_length=128)]


def validate_password_strength(value: str) -> str:
    if value.strip() != value:
        raise ValueError("Password must not start or end with spaces")
    if not any(c.isalpha() for c in value) or not any(c.isdigit() for c in value):
        raise ValueError("Password must contain at least one letter and one number")
    return value


class UserOut(ResponseModel):
    id: uuid.UUID
    email: str
    full_name: str
    phone: str | None
    role: UserRole
    created_at: datetime


class PublicUserOut(ResponseModel):
    """What other people (e.g. a company reading a review) may see about a user."""

    id: uuid.UUID
    full_name: str


class UpdateMeRequest(RequestModel):
    full_name: Name | None = None
    phone: Phone | None = None


class ChangePasswordRequest(RequestModel):
    current_password: Annotated[str, StringConstraints(max_length=128)]
    new_password: Password

    _strength = field_validator("new_password")(validate_password_strength)


class DeleteAccountRequest(RequestModel):
    password: Annotated[str, StringConstraints(max_length=128)]
