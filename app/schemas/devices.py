import json
import re
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator

Platform = Literal["web", "android", "ios", "windows", "macos", "linux"]
PushProvider = Literal["none", "webpush", "fcm", "apns"]


class DeviceIdentity(BaseModel):
    """Who a client installation is. Sent at login to bind the session to
    the device, and extended by registration with push credentials."""

    device_uid: str = Field(min_length=16, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    name: str = Field(min_length=1, max_length=120)
    platform: Platform
    app_version: str | None = Field(default=None, max_length=32)


_FCM_TOKEN = re.compile(r"^[A-Za-z0-9_:.\-]{20,4096}$")
_APNS_TOKEN = re.compile(r"^[A-Fa-f0-9]{64,200}$")


class DeviceRegisterRequest(DeviceIdentity):
    push_provider: PushProvider = "none"
    push_token: str | None = Field(default=None, max_length=4096)

    @field_validator("push_token")
    @classmethod
    def _shape(cls, value, info):
        if value is None:
            return value
        if info.data.get("push_provider") == "webpush":
            try:
                data = json.loads(value)
            except ValueError as exc:
                raise ValueError("webpush token must be a subscription JSON") from exc
            endpoint = data.get("endpoint") if isinstance(data, dict) else None
            if not (isinstance(endpoint, str) and endpoint.startswith("https://")):
                raise ValueError("webpush subscription needs an https endpoint")
        elif info.data.get("push_provider") == "fcm" and not _FCM_TOKEN.match(value):
            raise ValueError("malformed FCM registration token")
        elif info.data.get("push_provider") == "apns" and not _APNS_TOKEN.match(value):
            raise ValueError("malformed APNs device token (expected hex)")
        return value


class DeviceResponse(BaseModel):
    id: int
    device_uid: str
    name: str
    platform: str
    app_version: str | None
    push_provider: str
    last_seen_at: datetime
    created_at: datetime

    model_config = {"from_attributes": True}


class SyncItem(BaseModel):
    id: int
    title: str
    at: datetime


class SyncTombstoneItem(BaseModel):
    id: int
    at: datetime


class SyncResponse(BaseModel):
    server_time: datetime
    has_more: bool
    conversations: list[SyncItem]
    memories: list[SyncItem]
    files: list[SyncItem]
    workflows: list[SyncItem]
    goals: list[SyncItem]
    notifications: list[SyncItem]
    # Resources that were deleted (or stopped being visible) after ``since``.
    deleted: dict[str, list[SyncTombstoneItem]]
    # True when ``since`` is older than the tombstone retention window, so
    # deletions may have been purged: the client must reload from the list
    # endpoints instead of trusting the delta.
    resync_required: bool
