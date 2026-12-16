from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.connectors.base import Tool
from app.db.models import Payment, PaymentStatus
from app.schemas.payment import PaymentPage


def search_payments(
    db: Session,
    *,
    status: PaymentStatus | None = None,
    from_: datetime | None = None,
    to: datetime | None = None,
    payment_id: str | None = None,
    cart_id: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> PaymentPage:
    filters = []
    if status:
        filters.append(Payment.status == status)
    if from_:
        filters.append(Payment.created_at >= from_)
    if to:
        filters.append(Payment.created_at <= to)
    if payment_id:
        filters.append(Payment.payment_id == payment_id)
    if cart_id:
        filters.append(Payment.cart_id == cart_id)

    # total and total_amount cover every match, not just the requested page
    total, total_amount = db.execute(
        select(func.count(), func.coalesce(func.sum(Payment.amount), 0)).where(*filters)
    ).one()
    items = db.scalars(
        select(Payment).where(*filters).order_by(Payment.created_at, Payment.payment_id).limit(limit).offset(offset)
    ).all()
    return PaymentPage(total=total, total_amount=Decimal(total_amount), limit=limit, offset=offset, items=items)


class GetPaymentsInput(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    status: PaymentStatus | None = Field(None, description="CAPTURED, FAILED, PENDING or REFUNDED")
    from_: datetime | None = Field(None, alias="from", description="Created at or after (UTC, ISO format)")
    to: datetime | None = Field(None, description="Created at or before (UTC, ISO format)")
    payment_id: str | None = Field(None, description="One payment, e.g. PAY-100701")
    cart_id: str | None = Field(None, description="The payment for a cart, e.g. CART-500701")
    limit: int = Field(50, ge=1, le=200)
    offset: int = Field(0, ge=0)


GET_PAYMENTS = Tool(
    name="get_payments",
    description="Search payment gateway records (amounts in INR) by status, time window, payment id or cart id. "
    "Returns the matching payments plus the total money across ALL matches. "
    "Use it to find who was charged and how much money is involved.",
    kind="read",
    input_model=GetPaymentsInput,
    handler=lambda db, a: search_payments(db, **a.model_dump()),
    summarize=lambda r: f"{r['total']} payments, INR {float(r['total_amount']):,.2f}",
)
