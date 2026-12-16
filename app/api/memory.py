from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.auth.deps import get_current_user
from app.auth.schemas import ErrorResponse
from app.connectors.memory import MemoryResult, search_memory
from app.db.models import Lesson, User
from app.db.session import get_db

router = APIRouter(prefix="/memory", tags=["Memory"])


class LessonOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    lesson_id: str
    run_id: str
    title: str
    root_cause_id: str
    root_cause: str
    signals: list[str]
    what_fixed: str
    tricky: list[str]
    approved_by: str | None
    outcome: dict[str, Any]
    created_at: datetime


class LessonPage(BaseModel):
    total: int
    limit: int
    offset: int
    items: list[LessonOut]


@router.get(
    "/recall",
    response_model=MemoryResult,
    responses={401: {"model": ErrorResponse}},
    summary="What the agent would recall for a description of the situation (read-only)",
)
def recall(
    query: str = Query(min_length=3, max_length=500),
    top_k: int = Query(3, ge=1, le=5),
    _: User = Depends(get_current_user),
):
    return search_memory(query, top_k)


@router.get(
    "/lessons",
    response_model=LessonPage,
    responses={401: {"model": ErrorResponse}},
    summary="What the agent has learned from finished incidents, newest first (kept across data resets)",
)
def lessons(
    root_cause_id: str | None = Query(None, description="e.g. H1"),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    _: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    filters = [Lesson.root_cause_id == root_cause_id] if root_cause_id else []
    total = db.scalar(select(func.count()).select_from(Lesson).where(*filters))
    items = db.scalars(select(Lesson).where(*filters).order_by(Lesson.created_at.desc(), Lesson.lesson_id.desc())
                       .limit(limit).offset(offset)).all()
    return LessonPage(total=total, limit=limit, offset=offset, items=items)
