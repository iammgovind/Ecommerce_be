from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict

from app.auth.deps import require_roles
from app.auth.schemas import ErrorResponse
from app.db.models import Role, User
from app.db.reset import ResetInProgress, reset_demo_data

router = APIRouter(prefix="/demo", tags=["Demo"])


class ResetRequest(BaseModel):
    confirm: Literal[True]

    model_config = ConfigDict(json_schema_extra={"example": {"confirm": True}})


class ResetResponse(BaseModel):
    status: str
    duration_ms: int
    kept: list[str]
    seeded: dict[str, int]


@router.post(
    "/reset",
    response_model=ResetResponse,
    responses={
        401: {"model": ErrorResponse},
        403: {"model": ErrorResponse},
        409: {"model": ErrorResponse, "description": "A reset is already running"},
    },
    summary="Wipe and rebuild the synthetic incident data (ADMIN only). Users are kept.",
)
def reset(_: ResetRequest, __: User = Depends(require_roles(Role.ADMIN))):
    try:
        return reset_demo_data()
    except ResetInProgress:
        raise HTTPException(status.HTTP_409_CONFLICT, "A reset is already running")
