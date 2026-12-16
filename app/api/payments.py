from datetime import datetime

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.auth.deps import get_current_user
from app.auth.schemas import ErrorResponse
from app.connectors.payments import search_payments
from app.db.models import PaymentStatus, User
from app.db.session import get_db
from app.schemas.payment import PaymentPage

router = APIRouter(prefix="/payments", tags=["Payments"])


@router.get(
    "",
    response_model=PaymentPage,
    responses={401: {"model": ErrorResponse}},
    summary="Search payment gateway records, oldest first",
)
def search(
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
    return search_payments(
        db, status=status, from_=from_, to=to, payment_id=payment_id, cart_id=cart_id, limit=limit, offset=offset
    )
