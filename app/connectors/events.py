from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.connectors.base import Tool
from app.db.models import Event, EventStatus
from app.schemas.event import EventPage

MAX_PAYMENT_IDS = 200


def search_events(
    db: Session,
    *,
    event_id: str | None = None,
    payment_id: str | None = None,
    payment_ids: list[str] | None = None,
    cart_id: str | None = None,
    status: EventStatus | None = None,
    from_: datetime | None = None,
    to: datetime | None = None,
    limit: int = 50,
    offset: int = 0,
) -> EventPage:
    filters = []
    if event_id:
        filters.append(Event.event_id == event_id)
    if payment_id:
        filters.append(Event.payment_id == payment_id)
    if payment_ids is not None:
        filters.append(Event.payment_id.in_(payment_ids))
    if cart_id:
        filters.append(Event.cart_id == cart_id)
    if status:
        filters.append(Event.status == status)
    if from_:
        filters.append(Event.published_at >= from_)
    if to:
        filters.append(Event.published_at <= to)

    # total and status_counts cover every match, not just the requested page
    grouped = dict(db.execute(select(Event.status, func.count()).where(*filters).group_by(Event.status)).all())
    counts = {s.value: grouped.get(s, 0) for s in EventStatus}
    items = db.scalars(
        select(Event).where(*filters).order_by(Event.published_at, Event.event_id).limit(limit).offset(offset)
    ).all()
    return EventPage(total=sum(counts.values()), status_counts=counts, limit=limit, offset=offset, items=items)


class GetEventsInput(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    event_id: str | None = Field(None, description="One event, e.g. EVT-000705")
    payment_id: str | None = Field(None, description="All events for this payment (duplicates show up here)")
    payment_ids: list[str] | None = Field(
        None, max_length=MAX_PAYMENT_IDS, description="Up to 200 payment ids at once"
    )
    cart_id: str | None = Field(None, description="Events for a cart")
    status: EventStatus | None = Field(None, description="CONSUMED, DEAD_LETTERED or EXPIRED")
    from_: datetime | None = Field(None, alias="from", description="Published at or after (UTC, ISO format)")
    to: datetime | None = Field(None, description="Published at or before (UTC, ISO format)")
    limit: int = Field(50, ge=1, le=200)
    offset: int = Field(0, ge=0)


def _summary(r: dict) -> str:
    parts = ", ".join(f"{n} {s}" for s, n in r["status_counts"].items() if n)
    return f"{r['total']} events: {parts}" if parts else "0 events"


GET_EVENTS = Tool(
    name="get_events",
    description="Search event bus messages (payments.captured) by event id, payment id (or a batch of up to 200), "
    "cart id, status or time window. Also returns how many matches are in each status over ALL matches. "
    "DEAD_LETTERED events keep their payload and can be replayed; EXPIRED events have no payload, "
    "so replay is impossible. Use it to decide, per payment, whether to replay or refund.",
    kind="read",
    input_model=GetEventsInput,
    handler=lambda db, a: search_events(db, **a.model_dump()),
    summarize=_summary,
)
