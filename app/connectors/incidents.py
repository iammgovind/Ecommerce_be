from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.connectors.base import Tool, ToolExecutionError
from app.connectors.context import current_user
from app.db.models import IdempotencyKey, IncidentReport, IncidentSeverity, IncidentStatus, utcnow
from app.schemas.incident import IncidentOut

STATUS_ORDER = {IncidentStatus.OPEN: 0, IncidentStatus.MITIGATED: 1, IncidentStatus.RESOLVED: 2}


class CreateIncidentResult(BaseModel):
    dry_run: bool
    outcome: Literal["WOULD_CREATE", "CREATED", "ALREADY_DONE"]
    incident_ref: str
    incident_key: str
    idempotency_key: str
    report: IncidentOut | None = None


class UpdateIncidentResult(BaseModel):
    dry_run: bool
    outcome: Literal["WOULD_UPDATE", "UPDATED", "ALREADY_DONE"]
    incident_ref: str
    idempotency_key: str
    changes: list[str] = []
    report: IncidentOut


class ImpactInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    affected_payments: int | None = Field(None, ge=0)
    amount_inr: str | None = Field(None, pattern=r"^\d+(\.\d{1,2})?$", description="Money involved, e.g. 621535.00")


def _iso() -> str:
    return utcnow().isoformat(timespec="seconds")


def _caller() -> str | None:
    user = current_user.get()
    return user.email if user else None


def _next_ref(db: Session) -> str:
    last = db.scalar(select(func.max(IncidentReport.incident_ref)))
    return f"INC-{(int(last.split('-')[1]) + 1) if last else 1:04d}"


def create_incident_report(
    db: Session, *, incident_key: str, title: str, severity: str, summary: str,
    root_cause: str | None, impact: ImpactInput | None, dry_run: bool,
) -> CreateIncidentResult:
    key = f"incident:{incident_key}"
    stored = db.get(IdempotencyKey, key)
    if stored:
        report = db.get(IncidentReport, stored.result["incident_ref"])
        return CreateIncidentResult(
            dry_run=dry_run, outcome="ALREADY_DONE", incident_ref=report.incident_ref,
            incident_key=incident_key, idempotency_key=key, report=IncidentOut.model_validate(report),
        )

    ref = _next_ref(db)
    if dry_run:
        return CreateIncidentResult(dry_run=True, outcome="WOULD_CREATE", incident_ref=ref,
                                    incident_key=incident_key, idempotency_key=key)

    now = utcnow()
    report = IncidentReport(
        incident_ref=ref, incident_key=incident_key, title=title, severity=IncidentSeverity(severity),
        status=IncidentStatus.OPEN, summary=summary, root_cause=root_cause,
        impact=impact.model_dump(exclude_none=True) if impact else {},
        actions_taken=[], recommendations=[],
        timeline=[{"at": _iso(), "by": _caller(), "note": "Ticket created", "changes": []}],
        created_by=_caller(), created_at=now, updated_at=now,
    )
    db.add(report)
    db.add(IdempotencyKey(
        key=key, action="create_incident_report", target=ref,
        request={"incident_key": incident_key, "severity": severity}, result={"incident_ref": ref},
        caller_email=_caller(),
    ))
    return CreateIncidentResult(dry_run=False, outcome="CREATED", incident_ref=ref, incident_key=incident_key,
                                idempotency_key=key, report=IncidentOut.model_validate(report))


def update_incident_report(
    db: Session, *, incident_ref: str | None, incident_key: str | None, update_key: str, note: str | None,
    status: str | None, root_cause: str | None, add_actions: list[str], add_recommendations: list[str], dry_run: bool,
) -> UpdateIncidentResult:
    if incident_ref:
        report = db.get(IncidentReport, incident_ref)
    else:
        report = db.scalar(select(IncidentReport).where(IncidentReport.incident_key == incident_key))
    if not report:
        raise ToolExecutionError(f"Incident report {incident_ref or incident_key} not found", 404)

    key = f"incident_update:{report.incident_ref}:{update_key}"
    base = dict(dry_run=dry_run, incident_ref=report.incident_ref, idempotency_key=key)
    if db.get(IdempotencyKey, key):
        return UpdateIncidentResult(**base, outcome="ALREADY_DONE", report=IncidentOut.model_validate(report))

    new_status = IncidentStatus(status) if status else None
    if new_status and STATUS_ORDER[new_status] < STATUS_ORDER[report.status]:
        raise ToolExecutionError(
            f"Status can only move forward: {report.incident_ref} is {report.status.value}, cannot go back to {new_status.value}", 409)

    changes = []
    if new_status and new_status != report.status:
        changes.append(f"status {report.status.value} -> {new_status.value}")
    if root_cause is not None:
        changes.append("root cause set")
    if add_actions:
        changes.append(f"{len(add_actions)} action(s) added")
    if add_recommendations:
        changes.append(f"{len(add_recommendations)} recommendation(s) added")

    if dry_run:
        return UpdateIncidentResult(**base, outcome="WOULD_UPDATE", changes=changes,
                                    report=IncidentOut.model_validate(report))

    now = utcnow()
    if new_status and new_status != report.status:
        report.status = new_status
        if new_status == IncidentStatus.RESOLVED:
            report.resolved_at = now
    if root_cause is not None:
        report.root_cause = root_cause
    report.actions_taken = [*report.actions_taken, *add_actions]
    report.recommendations = [*report.recommendations, *add_recommendations]
    report.timeline = [*report.timeline, {
        "at": _iso(), "by": _caller(), "note": note or "; ".join(changes) or "Update", "changes": changes}]
    report.updated_at = now
    db.add(IdempotencyKey(
        key=key, action="update_incident_report", target=report.incident_ref,
        request={"update_key": update_key, "changes": changes}, result={"changes": changes},
        caller_email=_caller(),
    ))
    return UpdateIncidentResult(**base, outcome="UPDATED", changes=changes, report=IncidentOut.model_validate(report))


class CreateIncidentInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    incident_key: str = Field(min_length=3, max_length=120, description="Unique key; the same key never creates a second ticket")
    title: str = Field(min_length=5, max_length=200)
    severity: Literal["SEV1", "SEV2", "SEV3"]
    summary: str = Field(min_length=5, max_length=2000)
    root_cause: str | None = Field(None, max_length=1000)
    impact: ImpactInput | None = None
    dry_run: bool = Field(True, description="true (default) only reports; false really files the ticket")


class UpdateIncidentInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    incident_ref: str | None = Field(None, description="e.g. INC-0001")
    incident_key: str | None = Field(None, description="Alternative to incident_ref")
    update_key: str = Field(min_length=3, max_length=80, description="Unique per update; repeating it adds nothing")
    note: str | None = Field(None, max_length=1000)
    status: Literal["OPEN", "MITIGATED", "RESOLVED"] | None = Field(None, description="Can only move forward")
    root_cause: str | None = Field(None, max_length=1000)
    add_actions: list[str] = Field(default_factory=list, max_length=50)
    add_recommendations: list[str] = Field(default_factory=list, max_length=50)
    dry_run: bool = Field(True, description="true (default) only reports; false really updates")

    @model_validator(mode="after")
    def valid_request(self):
        if not self.incident_ref and not self.incident_key:
            raise ValueError("provide incident_ref or incident_key")
        if not any([self.note, self.status, self.root_cause is not None, self.add_actions, self.add_recommendations]):
            raise ValueError("nothing to update: provide a note, status, root_cause, add_actions or add_recommendations")
        return self


CREATE_INCIDENT_REPORT = Tool(
    name="create_incident_report",
    description="File the incident ticket: title, severity, summary and impact. Idempotent by incident_key, so retrying "
    "never creates a second ticket. Safe by default: dry_run is true and files nothing.",
    kind="write",
    input_model=CreateIncidentInput,
    handler=lambda db, a: create_incident_report(
        db, incident_key=a.incident_key, title=a.title, severity=a.severity, summary=a.summary,
        root_cause=a.root_cause, impact=a.impact, dry_run=a.dry_run),
    summarize=lambda r: f"{r['outcome']} {r['incident_ref']}" + (" (dry run)" if r["dry_run"] else ""),
)

UPDATE_INCIDENT_REPORT = Tool(
    name="update_incident_report",
    description="Update an existing incident ticket: add a timeline note, move the status forward "
    "(OPEN, MITIGATED, RESOLVED), set the root cause, or add actions taken and recommendations. "
    "Idempotent by update_key, so a retry never adds the same update twice. Safe by default: dry_run is true.",
    kind="write",
    input_model=UpdateIncidentInput,
    handler=lambda db, a: update_incident_report(
        db, incident_ref=a.incident_ref, incident_key=a.incident_key, update_key=a.update_key, note=a.note,
        status=a.status, root_cause=a.root_cause, add_actions=a.add_actions,
        add_recommendations=a.add_recommendations, dry_run=a.dry_run),
    summarize=lambda r: f"{r['outcome']} {r['incident_ref']}" + (" (dry run)" if r["dry_run"] else ""),
)
