from datetime import datetime

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.auth.deps import get_current_user
from app.auth.schemas import ErrorResponse
from app.db.models import Event, EventStatus, User
from app.db.session import get_db
from app.schemas.event import EventPage

router = APIRouter(prefix="/events", tags=["Events"])


@router.get(
    "",
    response_model=EventPage,
    responses={401: {"model": ErrorResponse}},
    summary="Search event bus messages, oldest first",
)
def search_events(
    event_id: str | None = Query(None),
    payment_id: str | None = Query(None, description="All events for this payment (shows duplicates)"),
    cart_id: str | None = Query(None),
    status: EventStatus | None = Query(None, description="CONSUMED, DEAD_LETTERED or EXPIRED"),
    from_: datetime | None = Query(None, alias="from", description="Published at or after (UTC)"),
    to: datetime | None = Query(None, description="Published at or before (UTC)"),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    _: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    filters = []
    if event_id:
        filters.append(Event.event_id == event_id)
    if payment_id:
        filters.append(Event.payment_id == payment_id)
    if cart_id:
        filters.append(Event.cart_id == cart_id)
    if status:
        filters.append(Event.status == status)
    if from_:
        filters.append(Event.published_at >= from_)
    if to:
        filters.append(Event.published_at <= to)

    total = db.scalar(select(func.count()).select_from(Event).where(*filters))
    items = db.scalars(
        select(Event).where(*filters).order_by(Event.published_at, Event.event_id).limit(limit).offset(offset)
    ).all()
    return EventPage(total=total, limit=limit, offset=offset, items=items)
