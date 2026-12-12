import uuid
from datetime import datetime
from typing import Annotated, Literal

from pydantic import EmailStr, StringConstraints, field_validator, model_validator

from app.core.schemas import Name, Phone, RequestModel, ResponseModel, SingleLine
from app.modules.auth.models import AuthMethod
from app.modules.users.schemas import Password, UserOut, validate_password_strength

Email = Annotated[EmailStr, StringConstraints(max_length=254)]
OpaqueToken = Annotated[str, StringConstraints(min_length=20, max_length=200)]
# Provider tokens are verified with the provider; the limits only stop absurd payloads early.
GoogleIdToken = Annotated[str, StringConstraints(min_length=20, max_length=4096, pattern=r"^[A-Za-z0-9_\-.]+$")]
FacebookAccessToken = Annotated[str, StringConstraints(min_length=20, max_length=1024, pattern=r"^[A-Za-z0-9_\-|]+$")]
# Facebook Limited Login (iOS) gives an OpenID Connect ID token (a JWT) instead of an access token.
FacebookIdToken = Annotated[str, StringConstraints(min_length=20, max_length=8192, pattern=r"^[A-Za-z0-9_\-.]+$")]
Code = Annotated[str, StringConstraints(pattern=r"^\d{6}$")]
DeviceName = Annotated[str, StringConstraints(max_length=100), SingleLine]
# Admin accounts can never be created through the API.
AccountType = Literal["player", "owner"]


class RegisterRequest(RequestModel):
    email: Email
    password: Password
    full_name: Name
    phone: Phone | None = None
    account_type: AccountType = "player"
    device_name: DeviceName | None = None
    # The sign-up page says "By creating an account you accept the Terms"; the app sends true.
    accept_terms: bool

    _strength = field_validator("password")(validate_password_strength)

    @field_validator("accept_terms")
    @classmethod
    def _terms_accepted(cls, value: bool) -> bool:
        if not value:
            raise ValueError("You need to accept the Terms of Service to create an account")
        return value


class LoginRequest(RequestModel):
    email: Email
    password: Annotated[str, StringConstraints(min_length=1, max_length=128)]
    device_name: DeviceName | None = None


class GoogleSignInRequest(RequestModel):
    id_token: GoogleIdToken
    # Only used when the sign-in creates a new account.
    account_type: AccountType = "player"
    accept_terms: bool = False
    device_name: DeviceName | None = None


class FacebookCredential(RequestModel):
    """Exactly one of: a user access token (Android, classic Facebook Login) or a Limited Login ID
    token (iOS, when the person declines App Tracking Transparency or the app asks for Limited Login)."""

    access_token: FacebookAccessToken | None = None
    id_token: FacebookIdToken | None = None

    @model_validator(mode="after")
    def _exactly_one(self) -> "FacebookCredential":
        if (self.access_token is None) == (self.id_token is None):
            raise ValueError("Send either access_token or id_token")
        return self


class FacebookSignInRequest(FacebookCredential):
    account_type: AccountType = "player"
    accept_terms: bool = False
    device_name: DeviceName | None = None


class RefreshRequest(RequestModel):
    refresh_token: OpaqueToken


class LogoutRequest(RequestModel):
    refresh_token: OpaqueToken
    all_devices: bool = False


class ForgotPasswordRequest(RequestModel):
    email: Email


class ResetPasswordRequest(RequestModel):
    email: Email
    code: Code
    new_password: Password
    device_name: DeviceName | None = None

    _strength = field_validator("new_password")(validate_password_strength)


class VerifyEmailRequest(RequestModel):
    code: Code


class TokenResponse(ResponseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"  # noqa: S105
    expires_in: int
    user: UserOut
    # True when a Google or Facebook sign-in just created the account (the app can then ask for a phone).
    is_new_user: bool = False


# --- Account security (/me/...) -------------------------------------------------------------------


class ChangePasswordRequest(RequestModel):
    # Required when the account already has a password; omitted to add one to a Google/Facebook account.
    current_password: Annotated[str, StringConstraints(max_length=128)] | None = None
    new_password: Password
    device_name: DeviceName | None = None

    _strength = field_validator("new_password")(validate_password_strength)


class ChangeEmailRequest(RequestModel):
    new_email: Email
    # Required when the account has a password.
    password: Annotated[str, StringConstraints(max_length=128)] | None = None


class ConfirmEmailChangeRequest(RequestModel):
    code: Code


class LinkGoogleRequest(RequestModel):
    id_token: GoogleIdToken


class LinkFacebookRequest(FacebookCredential):
    pass


class SessionOut(ResponseModel):
    id: uuid.UUID
    device_name: str | None
    auth_method: AuthMethod | None
    started_at: datetime
    last_active_at: datetime
    current: bool
