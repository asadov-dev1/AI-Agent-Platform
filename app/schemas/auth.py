from pydantic import BaseModel, Field

from app.schemas.devices import DeviceIdentity


class RegisterRequest(BaseModel):
    username: str = Field(min_length=3, max_length=64)
    password: str = Field(min_length=8, max_length=128)


class LoginRequest(BaseModel):
    # Same bounds as registration: no valid account can exceed them, so
    # anything longer is rejected before it reaches the database or Argon2.
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=128)
    # Optional: binds the new refresh session to this installation so
    # revoking the device also ends the session.
    device: DeviceIdentity | None = None
    # Required only when the account has multi-factor authentication on:
    # a 6-digit TOTP code or a single-use recovery code.
    mfa_code: str | None = Field(default=None, min_length=1, max_length=32)


class RefreshRequest(BaseModel):
    # Issued tokens are 43 characters (secrets.token_urlsafe(32)).
    refresh_token: str = Field(min_length=1, max_length=256)


class TokenResponse(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"


class PasswordChangeRequest(BaseModel):
    current_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=12, max_length=128)
