from datetime import datetime

from pydantic import BaseModel, ConfigDict

from app.db.models import EventStatus


class EventOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    event_id: str
    topic: str
    payment_id: str
    cart_id: str
    schema_version: str
    payload: dict | None
    status: EventStatus
    attempts: int
    last_error: str | None
    published_at: datetime
    processed_at: datetime | None


class EventPage(BaseModel):
    total: int
    status_counts: dict[str, int]
    limit: int
    offset: int
    items: list[EventOut]
