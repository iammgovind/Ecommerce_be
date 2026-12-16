from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.auth.deps import get_current_user
from app.auth.schemas import ErrorResponse
from app.db.models import IncidentReport, IncidentSeverity, IncidentStatus, User
from app.db.session import get_db
from app.schemas.incident import IncidentOut, IncidentPage

router = APIRouter(prefix="/incident-reports", tags=["Incident reports"])


@router.get(
    "",
    response_model=IncidentPage,
    responses={401: {"model": ErrorResponse}},
    summary="List incident tickets, newest first",
)
def list_incidents(
    status: IncidentStatus | None = Query(None, description="OPEN, MITIGATED or RESOLVED"),
    severity: IncidentSeverity | None = Query(None, description="SEV1, SEV2 or SEV3"),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    _: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    filters = []
    if status:
        filters.append(IncidentReport.status == status)
    if severity:
        filters.append(IncidentReport.severity == severity)
    total = db.scalar(select(func.count()).select_from(IncidentReport).where(*filters))
    items = db.scalars(
        select(IncidentReport).where(*filters)
        .order_by(IncidentReport.created_at.desc(), IncidentReport.incident_ref.desc()).limit(limit).offset(offset)
    ).all()
    return IncidentPage(total=total, limit=limit, offset=offset, items=items)


@router.get(
    "/{incident_ref}",
    response_model=IncidentOut,
    responses={401: {"model": ErrorResponse}, 404: {"model": ErrorResponse}},
    summary="One incident ticket with its full timeline",
)
def get_incident(incident_ref: str, _: User = Depends(get_current_user), db: Session = Depends(get_db)):
    report = db.get(IncidentReport, incident_ref)
    if not report:
        raise HTTPException(404, "Incident report not found")
    return report
