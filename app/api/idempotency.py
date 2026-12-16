from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.auth.deps import get_current_user
from app.auth.schemas import ErrorResponse
from app.db.models import IdempotencyKey, User
from app.db.session import get_db

router = APIRouter(prefix="/idempotency-keys", tags=["Idempotency"])


class IdempotencyKeyOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    key: str
    action: str
    target: str
    request: dict[str, Any]
    result: dict[str, Any]
    caller_email: str | None
    created_at: datetime


class IdempotencyKeyPage(BaseModel):
    total: int
    limit: int
    offset: int
    items: list[IdempotencyKeyOut]


@router.get(
    "",
    response_model=IdempotencyKeyPage,
    responses={401: {"model": ErrorResponse}},
    summary="Completed write actions, newest first. A repeated action finds its key here and does nothing.",
)
def list_keys(
    action: str | None = Query(None, description="e.g. replay_event"),
    target: str | None = Query(None, description="e.g. a payment id"),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    _: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    filters = []
    if action:
        filters.append(IdempotencyKey.action == action)
    if target:
        filters.append(IdempotencyKey.target == target)
    total = db.scalar(select(func.count()).select_from(IdempotencyKey).where(*filters))
    items = db.scalars(
        select(IdempotencyKey).where(*filters).order_by(IdempotencyKey.created_at.desc(), IdempotencyKey.key)
        .limit(limit).offset(offset)
    ).all()
    return IdempotencyKeyPage(total=total, limit=limit, offset=offset, items=items)
