from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.auth.deps import get_current_user
from app.auth.schemas import ErrorResponse
from app.connectors.orders import MAX_PAYMENT_IDS, search_orders
from app.db.models import OrderSource, User
from app.db.session import get_db
from app.schemas.order import OrderPage

router = APIRouter(prefix="/orders", tags=["Orders"])


@router.get(
    "",
    response_model=OrderPage,
    responses={401: {"model": ErrorResponse}},
    summary="Search order service records, oldest first",
)
def search(
    order_id: str | None = Query(None),
    payment_id: str | None = Query(None, description="The order created for this payment"),
    payment_ids: str | None = Query(None, description="Comma-separated payment ids (max 200)"),
    cart_id: str | None = Query(None),
    source: OrderSource | None = Query(None, description="EVENT, RETRY_JOB or AGENT_RECOVERY"),
    from_: datetime | None = Query(None, alias="from", description="Created at or after (UTC)"),
    to: datetime | None = Query(None, description="Created at or before (UTC)"),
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
    return search_orders(
        db, order_id=order_id, payment_id=payment_id, payment_ids=ids, cart_id=cart_id,
        source=source, from_=from_, to=to, limit=limit, offset=offset,
    )
