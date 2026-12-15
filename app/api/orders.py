from datetime import datetime

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.auth.deps import get_current_user
from app.auth.schemas import ErrorResponse
from app.db.models import Order, OrderSource, User
from app.db.session import get_db
from app.schemas.order import OrderPage

router = APIRouter(prefix="/orders", tags=["Orders"])


@router.get(
    "",
    response_model=OrderPage,
    responses={401: {"model": ErrorResponse}},
    summary="Search order service records, oldest first",
)
def search_orders(
    order_id: str | None = Query(None),
    payment_id: str | None = Query(None, description="The order created for this payment"),
    cart_id: str | None = Query(None),
    source: OrderSource | None = Query(None, description="EVENT, RETRY_JOB or AGENT_RECOVERY"),
    from_: datetime | None = Query(None, alias="from", description="Created at or after (UTC)"),
    to: datetime | None = Query(None, description="Created at or before (UTC)"),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    _: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    filters = []
    if order_id:
        filters.append(Order.order_id == order_id)
    if payment_id:
        filters.append(Order.payment_id == payment_id)
    if cart_id:
        filters.append(Order.cart_id == cart_id)
    if source:
        filters.append(Order.source == source)
    if from_:
        filters.append(Order.created_at >= from_)
    if to:
        filters.append(Order.created_at <= to)

    total = db.scalar(select(func.count()).select_from(Order).where(*filters))
    items = db.scalars(
        select(Order).where(*filters).order_by(Order.created_at, Order.order_id).limit(limit).offset(offset)
    ).all()
    return OrderPage(total=total, limit=limit, offset=offset, items=items)
