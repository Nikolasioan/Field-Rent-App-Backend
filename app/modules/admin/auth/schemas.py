from datetime import datetime

from pydantic import EmailStr, Field

from app.core.schemas import RequestModel, ResponseModel
from app.modules.admin.permissions import Permission
from app.modules.admin.schemas import AdminOut, AdminPassword, Code, OpaqueToken


class LoginIn(RequestModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=128)


class ChallengeOut(ResponseModel):
    challenge_token: str
    expires_in: int


class VerifyIn(RequestModel):
    challenge_token: OpaqueToken
    code: Code


class CodeIn(RequestModel):
    code: Code


class SessionOut(ResponseModel):
    admin: AdminOut
    permissions: list[Permission]
    csrf_token: str
    idle_timeout_seconds: int
    expires_at: datetime
    elevated_until: datetime | None
    recovery_codes_left: int


class StepUpOut(ResponseModel):
    elevated_until: datetime


class SetupStartIn(RequestModel):
    token: OpaqueToken


class SetupStartOut(ResponseModel):
    email: str
    full_name: str
    totp_secret: str
    otpauth_uri: str


class SetupCompleteIn(RequestModel):
    token: OpaqueToken
    password: AdminPassword
    code: Code


class RecoveryCodesOut(ResponseModel):
    recovery_codes: list[str]
