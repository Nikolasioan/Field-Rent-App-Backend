from typing import Annotated, Literal

from pydantic import EmailStr, StringConstraints, field_validator

from app.core.schemas import Name, Phone, RequestModel, ResponseModel
from app.modules.users.schemas import Password, UserOut, validate_password_strength

Email = Annotated[EmailStr, StringConstraints(max_length=254)]
OpaqueToken = Annotated[str, StringConstraints(min_length=20, max_length=200)]


class RegisterRequest(RequestModel):
    email: Email
    password: Password
    full_name: Name
    phone: Phone | None = None
    # Admin accounts can never be created through the API.
    account_type: Literal["player", "owner"] = "player"
    device_name: Annotated[str, StringConstraints(max_length=100)] | None = None

    _strength = field_validator("password")(validate_password_strength)


class LoginRequest(RequestModel):
    email: Email
    password: Annotated[str, StringConstraints(min_length=1, max_length=128)]
    device_name: Annotated[str, StringConstraints(max_length=100)] | None = None


class RefreshRequest(RequestModel):
    refresh_token: OpaqueToken


class LogoutRequest(RequestModel):
    refresh_token: OpaqueToken
    all_devices: bool = False


class ForgotPasswordRequest(RequestModel):
    email: Email


class ResetPasswordRequest(RequestModel):
    email: Email
    code: Annotated[str, StringConstraints(pattern=r"^\d{6}$")]
    new_password: Password

    _strength = field_validator("new_password")(validate_password_strength)


class TokenResponse(ResponseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"  # noqa: S105
    expires_in: int
    user: UserOut
