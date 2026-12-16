from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict

from app.db.models import IncidentSeverity, IncidentStatus


class IncidentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    incident_ref: str
    incident_key: str
    title: str
    severity: IncidentSeverity
    status: IncidentStatus
    summary: str
    root_cause: str | None
    impact: dict[str, Any]
    actions_taken: list[str]
    recommendations: list[str]
    timeline: list[dict[str, Any]]
    created_by: str | None
    created_at: datetime
    updated_at: datetime
    resolved_at: datetime | None


class IncidentPage(BaseModel):
    total: int
    limit: int
    offset: int
    items: list[IncidentOut]
