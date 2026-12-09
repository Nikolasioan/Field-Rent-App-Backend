import uuid
from datetime import datetime
from typing import Annotated

from pydantic import StringConstraints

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
    email_verified: bool
    has_password: bool
    # Linked sign-in providers: "google", "facebook".
    providers: list[str]
    # Explore's "Recommended" order learns from the person's bookings, favourites, views and follows.
    personalization_enabled: bool


class PublicUserOut(ResponseModel):
    """What other people (e.g. a company reading a review) may see about a user."""

    id: uuid.UUID
    full_name: str


class UpdateMeRequest(RequestModel):
    full_name: Name | None = None
    phone: Phone | None = None
    personalization_enabled: bool | None = None


class DeleteAccountRequest(RequestModel):
    # Accounts with a password confirm with it; Google/Facebook-only accounts with an emailed code.
    password: Annotated[str, StringConstraints(max_length=128)] | None = None
    code: Annotated[str, StringConstraints(pattern=r"^\d{6}$")] | None = None
