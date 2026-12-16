from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.auth.deps import get_current_user
from app.auth.schemas import ErrorResponse
from app.connectors.events import MAX_PAYMENT_IDS, search_events
from app.db.models import EventStatus, User
from app.db.session import get_db
from app.schemas.event import EventPage

router = APIRouter(prefix="/events", tags=["Events"])


@router.get(
    "",
    response_model=EventPage,
    responses={401: {"model": ErrorResponse}},
    summary="Search event bus messages, oldest first",
)
def search(
    event_id: str | None = Query(None),
    payment_id: str | None = Query(None, description="All events for this payment (shows duplicates)"),
    payment_ids: str | None = Query(None, description="Comma-separated payment ids (max 200)"),
    cart_id: str | None = Query(None),
    status: EventStatus | None = Query(None, description="CONSUMED, DEAD_LETTERED or EXPIRED"),
    from_: datetime | None = Query(None, alias="from", description="Published at or after (UTC)"),
    to: datetime | None = Query(None, description="Published at or before (UTC)"),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    _: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    ids = None
    if payment_ids is not None:
        ids = [p.strip() for p in payment_ids.split(",") if p.strip()]
        if len(ids) > MAX_PAYMENT_IDS:
            raise HTTPException(422, f"payment_ids accepts at most {MAX_PAYMENT_IDS} ids")
    return search_events(
        db, event_id=event_id, payment_id=payment_id, payment_ids=ids, cart_id=cart_id,
        status=status, from_=from_, to=to, limit=limit, offset=offset,
    )
