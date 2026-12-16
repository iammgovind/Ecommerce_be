from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.auth.deps import get_current_user
from app.auth.schemas import ErrorResponse
from app.db.models import Notification, NotificationTemplate, User
from app.db.session import get_db
from app.schemas.notification import NotificationPage

router = APIRouter(prefix="/notifications", tags=["Notifications"])


@router.get(
    "",
    response_model=NotificationPage,
    responses={401: {"model": ErrorResponse}},
    summary="The customer message outbox, newest first (nothing is actually sent)",
)
def list_notifications(
    payment_id: str | None = Query(None),
    template: NotificationTemplate | None = Query(None, description="ORDER_RECOVERED or REFUND_ISSUED"),
    incident_ref: str | None = Query(None, description="e.g. INC-0001"),
    customer_email: str | None = Query(None),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    _: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    filters = []
    if payment_id:
        filters.append(Notification.payment_id == payment_id)
    if template:
        filters.append(Notification.template == template)
    if incident_ref:
        filters.append(Notification.incident_ref == incident_ref)
    if customer_email:
        filters.append(Notification.customer_email == customer_email)
    total = db.scalar(select(func.count()).select_from(Notification).where(*filters))
    items = db.scalars(
        select(Notification).where(*filters)
        .order_by(Notification.created_at.desc(), Notification.notification_id.desc()).limit(limit).offset(offset)
    ).all()
    return NotificationPage(total=total, limit=limit, offset=offset, items=items)
