from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.auth.deps import get_current_user, require_roles
from app.auth.schemas import ErrorResponse
from app.db.models import Role, User
from app.db.session import get_db
from app.evaluation import answer_key, evaluate

router = APIRouter(prefix="/evaluation", tags=["Evaluation"])


@router.get(
    "/answer-key",
    responses={401: {"model": ErrorResponse}},
    summary="What a correct investigation must find, from the data generator (synthetic data only)",
)
def get_answer_key(_: User = Depends(get_current_user)):
    return answer_key()


@router.get(
    "/run",
    responses={401: {"model": ErrorResponse}, 403: {"model": ErrorResponse}, 404: {"model": ErrorResponse}},
    summary="Check a run against the answer key and the safety rules (ADMIN). Read-only; steps not reached yet are SKIP.",
)
def run_evaluation(
    run_id: str | None = Query(None, description="Defaults to the latest run"),
    _: User = Depends(require_roles(Role.ADMIN)),
    db: Session = Depends(get_db),
):
    try:
        return evaluate(db, run_id)
    except LookupError as exc:
        raise HTTPException(404, str(exc))
