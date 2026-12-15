from datetime import datetime

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.auth.deps import get_current_user
from app.auth.schemas import ErrorResponse
from app.db.models import Payment, PaymentStatus, User
from app.db.session import get_db
from app.schemas.payment import PaymentPage

router = APIRouter(prefix="/payments", tags=["Payments"])


@router.get(
    "",
    response_model=PaymentPage,
    responses={401: {"model": ErrorResponse}},
    summary="Search payment gateway records, oldest first",
)
def search_payments(
    status: PaymentStatus | None = Query(None, description="CAPTURED, FAILED, PENDING or REFUNDED"),
    from_: datetime | None = Query(None, alias="from", description="Created at or after (UTC)"),
    to: datetime | None = Query(None, description="Created at or before (UTC)"),
    payment_id: str | None = Query(None),
    cart_id: str | None = Query(None),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    _: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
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

    total = db.scalar(select(func.count()).select_from(Payment).where(*filters))
    items = db.scalars(
        select(Payment).where(*filters).order_by(Payment.created_at, Payment.payment_id).limit(limit).offset(offset)
    ).all()
    return PaymentPage(total=total, limit=limit, offset=offset, items=items)
