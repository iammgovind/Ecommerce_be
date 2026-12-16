from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.auth.deps import get_current_user, require_roles
from app.auth.schemas import ErrorResponse
from app.connectors.base import ToolExecutionError
from app.connectors.registry import TOOLS, ToolArgumentError, ToolNotFound, run_tool
from app.db.models import Role, ToolCall, ToolCallStatus, User
from app.db.session import get_db
from app.schemas.tool import ToolCallPage, ToolCallRequest, ToolCallResult, ToolInfo

router = APIRouter(tags=["Tools"])


@router.get(
    "/tools",
    response_model=list[ToolInfo],
    responses={401: {"model": ErrorResponse}},
    summary="List the tools the agent can call",
)
def list_tools(_: User = Depends(get_current_user)):
    return [
        ToolInfo(
            name=t.name,
            kind=t.kind,
            description=t.description,
            input_schema=t.input_model.model_json_schema(),
        )
        for t in TOOLS.values()
    ]


@router.post(
    "/tools/call",
    response_model=ToolCallResult,
    responses={
        401: {"model": ErrorResponse},
        403: {"model": ErrorResponse},
        404: {"model": ErrorResponse, "description": "Unknown tool"},
        422: {"description": "Invalid arguments; the message says what to fix. The call is still logged."},
    },
    summary="Run a tool (OPERATOR and ADMIN). Every call is logged.",
)
def call_tool(
    body: ToolCallRequest,
    user: User = Depends(require_roles(Role.OPERATOR, Role.ADMIN)),
    db: Session = Depends(get_db),
):
    try:
        return run_tool(db, user, body.tool, body.arguments)
    except ToolNotFound:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"Unknown tool '{body.tool}'. Available: {', '.join(TOOLS)}")
    except ToolExecutionError as exc:
        raise HTTPException(exc.status_code, exc.message)
    except ToolArgumentError as exc:
        raise HTTPException(
            422,
            detail={
                "message": f"Invalid arguments for tool '{body.tool}'",
                "errors": exc.errors,
                "call_id": exc.call_id,
            },
        )


@router.get(
    "/tool-calls",
    response_model=ToolCallPage,
    responses={401: {"model": ErrorResponse}},
    summary="History of tool calls, newest first",
)
def list_tool_calls(
    tool: str | None = Query(None),
    run_id: str | None = Query(None, description="Only calls made during this agent run"),
    status_: ToolCallStatus | None = Query(None, alias="status", description="OK or ERROR"),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    _: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    filters = []
    if tool:
        filters.append(ToolCall.tool == tool)
    if run_id:
        filters.append(ToolCall.run_id == run_id)
    if status_:
        filters.append(ToolCall.status == status_)
    total = db.scalar(select(func.count()).select_from(ToolCall).where(*filters))
    items = db.scalars(
        select(ToolCall).where(*filters).order_by(ToolCall.id.desc()).limit(limit).offset(offset)
    ).all()
    return ToolCallPage(total=total, limit=limit, offset=offset, items=items)
