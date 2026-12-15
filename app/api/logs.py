from datetime import datetime

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.auth.deps import get_current_user
from app.auth.schemas import ErrorResponse
from app.db.models import AppLog, LogLevel, User
from app.db.session import get_db
from app.schemas.log import LogPage

router = APIRouter(prefix="/logs", tags=["Logs"])


@router.get(
    "",
    response_model=LogPage,
    responses={401: {"model": ErrorResponse}},
    summary="Search application logs, oldest first",
)
def search_logs(
    service: str | None = Query(None, description="Only this service"),
    level: LogLevel | None = Query(None, description="INFO, WARN or ERROR"),
    from_: datetime | None = Query(None, alias="from", description="At or after (UTC)"),
    to: datetime | None = Query(None, description="At or before (UTC)"),
    q: str | None = Query(None, description="Text contained in the message"),
    payment_id: str | None = Query(None, description="Lines about this payment"),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    _: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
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
