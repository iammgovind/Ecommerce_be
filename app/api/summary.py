from datetime import datetime, timedelta

from fastapi import APIRouter, Depends
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.auth.deps import get_current_user
from app.auth.schemas import ErrorResponse
from app.data_timeline import DAY_START
from app.db.models import (
    AppLog,
    Deployment,
    Event,
    EventStatus,
    LogLevel,
    Order,
    Payment,
    PaymentStatus,
    User,
)
from app.db.session import get_db
from app.scenario import INCIDENT_DATE
from app.schemas.summary import LatestDeployment, Summary

router = APIRouter(prefix="/summary", tags=["Summary"])

AS_OF = INCIDENT_DATE.replace(hour=12)
BUCKET = timedelta(minutes=15)


def _bucket_counts(times: list[datetime]) -> dict[datetime, int]:
    counts: dict[datetime, int] = {}
    for t in times:
        if DAY_START <= t < AS_OF:
            start = DAY_START + ((t - DAY_START) // BUCKET) * BUCKET
            counts[start] = counts.get(start, 0) + 1
    return counts


@router.get(
    "",
    response_model=Summary,
    responses={401: {"model": ErrorResponse}},
    summary="Dashboard view of the incident: symptoms only, no diagnosis",
)
def get_summary(_: User = Depends(get_current_user), db: Session = Depends(get_db)):
    def count(model):
        return db.scalar(select(func.count()).select_from(model))

    by_status = dict(db.execute(select(Payment.status, func.count()).group_by(Payment.status)).all())
    latest = db.scalar(select(Deployment).order_by(Deployment.deployed_at.desc(), Deployment.id.desc()).limit(1))

    errors = []
    if latest:
        rows = db.execute(
            select(AppLog.service, func.count())
            .where(AppLog.level == LogLevel.ERROR, AppLog.timestamp >= latest.deployed_at)
            .group_by(AppLog.service)
            .order_by(func.count().desc())
        ).all()
        errors = [{"service": s, "count": n} for s, n in rows]

    captured = _bucket_counts(list(db.scalars(
        select(Payment.created_at).where(Payment.status.in_([PaymentStatus.CAPTURED, PaymentStatus.REFUNDED])))))
    orders = _bucket_counts(list(db.scalars(select(Order.created_at))))
    parked = _bucket_counts(list(db.scalars(
        select(Event.published_at).where(Event.status.in_([EventStatus.DEAD_LETTERED, EventStatus.EXPIRED])))))

    series = []
    start = DAY_START
    while start < AS_OF:
        series.append(
            dict(
                bucket_start=start,
                payments_captured=captured.get(start, 0),
                orders_created=orders.get(start, 0),
                events_dead_lettered=parked.get(start, 0),
            )
        )
        start += BUCKET

    return Summary(
        as_of=AS_OF,
        totals=dict(
            deployments=count(Deployment), logs=count(AppLog), payments=count(Payment),
            orders=count(Order), events=count(Event),
        ),
        payments_by_status={s.value: by_status.get(s, 0) for s in PaymentStatus},
        latest_deployment=LatestDeployment.model_validate(latest, from_attributes=True) if latest else None,
        errors_since_latest_deployment=errors,
        series=series,
    )
