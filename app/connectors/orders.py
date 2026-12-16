from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.connectors.base import Tool
from app.db.models import Order, OrderSource
from app.schemas.order import OrderPage

MAX_PAYMENT_IDS = 200


def search_orders(
    db: Session,
    *,
    order_id: str | None = None,
    payment_id: str | None = None,
    payment_ids: list[str] | None = None,
    cart_id: str | None = None,
    source: OrderSource | None = None,
    from_: datetime | None = None,
    to: datetime | None = None,
    limit: int = 50,
    offset: int = 0,
) -> OrderPage:
    filters = []
    if order_id:
        filters.append(Order.order_id == order_id)
    if payment_id:
        filters.append(Order.payment_id == payment_id)
    if payment_ids is not None:
        filters.append(Order.payment_id.in_(payment_ids))
    if cart_id:
        filters.append(Order.cart_id == cart_id)
    if source:
        filters.append(Order.source == source)
    if from_:
        filters.append(Order.created_at >= from_)
    if to:
        filters.append(Order.created_at <= to)

    # total and total_amount cover every match, not just the requested page
    total, total_amount = db.execute(
        select(func.count(), func.coalesce(func.sum(Order.total_amount), 0)).where(*filters)
    ).one()
    items = db.scalars(
        select(Order).where(*filters).order_by(Order.created_at, Order.order_id).limit(limit).offset(offset)
    ).all()
    return OrderPage(total=total, total_amount=Decimal(total_amount), limit=limit, offset=offset, items=items)


class GetOrdersInput(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    order_id: str | None = Field(None, description="One order, e.g. ORD-700001")
    payment_id: str | None = Field(None, description="The order created for this payment")
    payment_ids: list[str] | None = Field(
        None,
        max_length=MAX_PAYMENT_IDS,
        description="Up to 200 payment ids at once; returns only those that have an order. "
        "Payments you asked about but that are missing from the result have NO order.",
    )
    cart_id: str | None = Field(None, description="The order for a cart")
    source: OrderSource | None = Field(None, description="EVENT, RETRY_JOB or AGENT_RECOVERY")
    from_: datetime | None = Field(None, alias="from", description="Created at or after (UTC, ISO format)")
    to: datetime | None = Field(None, description="Created at or before (UTC, ISO format)")
    limit: int = Field(50, ge=1, le=200)
    offset: int = Field(0, ge=0)


GET_ORDERS = Tool(
    name="get_orders",
    description="Search order service records by order id, payment id (or a batch of up to 200 payment ids), "
    "cart id, source or time window. Returns matching orders and their total value in INR. "
    "Use it to check which payments actually produced an order.",
    kind="read",
    input_model=GetOrdersInput,
    handler=lambda db, a: search_orders(db, **a.model_dump()),
    summarize=lambda r: f"{r['total']} orders, INR {float(r['total_amount']):,.2f}",
)
