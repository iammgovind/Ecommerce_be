from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.db.models import ToolCallStatus


class ToolInfo(BaseModel):
    name: str
    kind: Literal["read", "write"]
    description: str
    input_schema: dict[str, Any]


class ToolCallRequest(BaseModel):
    tool: str
    arguments: dict[str, Any] = Field(default_factory=dict)

    model_config = ConfigDict(
        json_schema_extra={
            "example": {"tool": "search_logs", "arguments": {"service": "order-service", "level": "ERROR", "limit": 2}}
        }
    )


class ToolCallResult(BaseModel):
    call_id: int
    tool: str
    status: Literal["OK"]
    duration_ms: int
    result: dict[str, Any]


class ToolCallOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    tool: str
    kind: str
    arguments: dict[str, Any]
    status: ToolCallStatus
    result_summary: str | None
    error: str | None
    duration_ms: int
    caller_email: str | None
    run_id: str | None
    created_at: datetime


class ToolCallPage(BaseModel):
    total: int
    limit: int
    offset: int
    items: list[ToolCallOut]
