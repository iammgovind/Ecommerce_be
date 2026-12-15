from datetime import datetime

from pydantic import BaseModel, ConfigDict

from app.db.models import LogLevel


class LogOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    timestamp: datetime
    service: str
    level: LogLevel
    message: str
    trace_id: str | None
    payment_id: str | None


class LogPage(BaseModel):
    total: int
    limit: int
    offset: int
    items: list[LogOut]
