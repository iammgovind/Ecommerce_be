from datetime import datetime

from pydantic import BaseModel, ConfigDict

from app.db.models import NotificationTemplate


class NotificationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    notification_id: str
    payment_id: str
    customer_email: str
    channel: str
    template: NotificationTemplate
    subject: str
    body: str
    incident_ref: str | None
    created_by: str | None
    created_at: datetime


class NotificationPage(BaseModel):
    total: int
    limit: int
    offset: int
    items: list[NotificationOut]
