from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field

from app.auth.deps import require_roles
from app.auth.schemas import ErrorResponse
from app.connectors import faults
from app.db.models import Role, User
from app.db.reset import ResetInProgress, reset_demo_data

router = APIRouter(prefix="/demo", tags=["Demo"])


class FaultRequest(BaseModel):
    fault: Literal["replay_rejected"] = Field(description="The consumer rejects one replay as if the schema changed again")
    at_call: int = Field(13, ge=1, le=500, description="Which real replay call fails (counted from now)")

    model_config = ConfigDict(json_schema_extra={"example": {"fault": "replay_rejected", "at_call": 13}})


@router.post(
    "/inject-failure",
    responses={401: {"model": ErrorResponse}, 403: {"model": ErrorResponse}},
    summary="Arm a one-time fault for the self-correction demo (ADMIN only). A reset disarms it.",
)
def inject_failure(body: FaultRequest, _: User = Depends(require_roles(Role.ADMIN))):
    return {"armed": faults.arm(body.fault, body.at_call)}


@router.delete(
    "/inject-failure",
    responses={401: {"model": ErrorResponse}, 403: {"model": ErrorResponse}},
    summary="Disarm any armed fault (ADMIN only)",
)
def clear_failure(_: User = Depends(require_roles(Role.ADMIN))):
    faults.disarm()
    return {"armed": None}


class ResetRequest(BaseModel):
    confirm: Literal[True]
    clear_memory: bool = Field(False, description="Also forget the agent's lessons (kept by default)")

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
def reset(body: ResetRequest, __: User = Depends(require_roles(Role.ADMIN))):
    try:
        return reset_demo_data(clear_memory=body.clear_memory)
    except ResetInProgress:
        raise HTTPException(status.HTTP_409_CONFLICT, "A reset is already running")
