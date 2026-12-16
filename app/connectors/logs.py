from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.connectors.base import Tool
from app.db.models import AppLog, LogLevel
from app.schemas.log import LogPage


def search_logs(
    db: Session,
    *,
    service: str | None = None,
    level: LogLevel | None = None,
    from_: datetime | None = None,
    to: datetime | None = None,
    q: str | None = None,
    payment_id: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> LogPage:
    filters = []
    if service:
        filters.append(AppLog.service == service)
    if level:
        filters.append(AppLog.level == level)
    if from_:
        filters.append(AppLog.timestamp >= from_)
    if to:
        filters.append(AppLog.timestamp <= to)
    if q:
        filters.append(AppLog.message.contains(q, autoescape=True))
    if payment_id:
        filters.append(AppLog.payment_id == payment_id)

    total = db.scalar(select(func.count()).select_from(AppLog).where(*filters))
    items = db.scalars(
        select(AppLog).where(*filters).order_by(AppLog.timestamp, AppLog.id).limit(limit).offset(offset)
    ).all()
    return LogPage(total=total, limit=limit, offset=offset, items=items)


class SearchLogsInput(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    service: str | None = Field(None, description="Only this service, e.g. order-service")
    level: LogLevel | None = Field(None, description="INFO, WARN or ERROR")
    from_: datetime | None = Field(None, alias="from", description="At or after (UTC, ISO format)")
    to: datetime | None = Field(None, description="At or before (UTC, ISO format)")
    q: str | None = Field(None, description="Text contained in the message")
    payment_id: str | None = Field(None, description="Lines about this payment, e.g. PAY-100701")
    limit: int = Field(50, ge=1, le=200)
    offset: int = Field(0, ge=0)


def _handle(db: Session, args: SearchLogsInput) -> LogPage:
    return search_logs(db, **args.model_dump())


SEARCH_LOGS = Tool(
    name="search_logs",
    description="Search application logs by service, level, time window, message text or payment id. "
    "Use it to find when errors started and which payments they relate to.",
    kind="read",
    input_model=SearchLogsInput,
    handler=_handle,
    summarize=lambda r: f"{r['total']} matching lines, returned {len(r['items'])}",
)
