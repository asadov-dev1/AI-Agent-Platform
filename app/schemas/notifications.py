from datetime import datetime

from pydantic import BaseModel


class NotificationResponse(BaseModel):
    id: int
    kind: str
    title: str
    body: str
    resource_type: str | None
    resource_id: int | None
    read_at: datetime | None
    created_at: datetime

    model_config = {"from_attributes": True}


class UnreadCountResponse(BaseModel):
    unread: int
