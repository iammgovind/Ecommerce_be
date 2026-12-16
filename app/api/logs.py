from datetime import datetime

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.auth.deps import get_current_user
from app.auth.schemas import ErrorResponse
from app.connectors.logs import search_logs
from app.db.models import LogLevel, User
from app.db.session import get_db
from app.schemas.log import LogPage

router = APIRouter(prefix="/logs", tags=["Logs"])


@router.get(
    "",
    response_model=LogPage,
    responses={401: {"model": ErrorResponse}},
    summary="Search application logs, oldest first",
)
def search(
    service: str | None = Query(None, description="Only this service"),
    level: LogLevel | None = Query(None, description="INFO, WARN or ERROR"),
    from_: datetime | None = Query(None, alias="from", description="At or after (UTC)"),
    to: datetime | None = Query(None, description="At or before (UTC)"),
    q: str | None = Query(None, description="Text contained in the message"),
    payment_id: str | None = Query(None, description="Lines about this payment"),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    _: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return search_logs(
        db, service=service, level=level, from_=from_, to=to, q=q, payment_id=payment_id, limit=limit, offset=offset
    )
