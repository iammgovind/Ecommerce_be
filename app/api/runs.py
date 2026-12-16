from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.agent import plan as plan_mod
from app.agent import reasoning
from app.agent import report as report_mod
from app.agent.events import emit, next_run_id, save_state
from app.agent.execution import execute_plan
from app.agent.graph import StepFailed, execute_run, make_plan
from app.auth.deps import get_current_user, require_roles
from app.auth.schemas import ErrorResponse
from app.config import settings
from app.connectors.base import ToolExecutionError
from app.connectors.context import current_run, writes_allowed
from app.connectors.registry import ToolArgumentError, run_tool
from app.db.models import Approval, IncidentRun, Lesson, Role, RunEvent, RunStatus, User, utcnow
from app.db.session import get_db
from app.rag import lessons as lesson_index

router = APIRouter(prefix="/incidents", tags=["Agent runs"])


class StartRequest(BaseModel):
    alert: str = Field(min_length=10, max_length=1000)

    model_config = ConfigDict(json_schema_extra={
        "example": {"alert": "Customers report payment deducted but no order since 9:15"}})


class RunOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    run_id: str
    alert: str
    status: RunStatus
    current_step: str | None
    error: str | None
    started_by: str | None
    created_at: datetime
    updated_at: datetime


class RunDetail(RunOut):
    state: dict[str, Any]


class RunPage(BaseModel):
    total: int
    limit: int
    offset: int
    items: list[RunOut]


class EventOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    run_id: str
    type: str
    step: str | None
    message: str
    data: dict[str, Any]
    tool_call_id: int | None
    created_at: datetime


@router.post(
    "/start",
    response_model=RunOut,
    status_code=202,
    responses={401: {"model": ErrorResponse}, 403: {"model": ErrorResponse}},
    summary="Start an investigation. Returns at once; the agent works in the background (OPERATOR, ADMIN)",
)
def start(
    body: StartRequest,
    background: BackgroundTasks,
    user: User = Depends(require_roles(Role.OPERATOR, Role.ADMIN)),
    db: Session = Depends(get_db),
):
    run = IncidentRun(run_id=next_run_id(db), alert=body.alert.strip(), status=RunStatus.RUNNING,
                      state={"alert": body.alert.strip()}, started_by_id=user.id, started_by=user.email)
    db.add(run)
    db.commit()
    background.add_task(execute_run, run.run_id)
    return run


@router.get("", response_model=RunPage, responses={401: {"model": ErrorResponse}}, summary="All runs, newest first")
def list_runs(
    status: RunStatus | None = Query(None),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    _: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    filters = [IncidentRun.status == status] if status else []
    total = db.scalar(select(func.count()).select_from(IncidentRun).where(*filters))
    items = db.scalars(select(IncidentRun).where(*filters).order_by(IncidentRun.run_id.desc()).limit(limit).offset(offset)).all()
    return RunPage(total=total, limit=limit, offset=offset, items=items)


@router.get(
    "/{run_id}",
    response_model=RunDetail,
    responses={401: {"model": ErrorResponse}, 404: {"model": ErrorResponse}},
    summary="Status, current step and the notebook so far",
)
def get_run(run_id: str, _: User = Depends(get_current_user), db: Session = Depends(get_db)):
    run = db.get(IncidentRun, run_id)
    if not run:
        raise HTTPException(404, "Run not found")
    return run


@router.get(
    "/{run_id}/plan",
    responses={401: {"model": ErrorResponse}, 404: {"model": ErrorResponse}},
    summary="The remediation plan awaiting approval: actions, money, batches, risks with citations and canary dry runs",
)
def run_plan(run_id: str, _: User = Depends(get_current_user), db: Session = Depends(get_db)):
    run = db.get(IncidentRun, run_id)
    if not run:
        raise HTTPException(404, "Run not found")
    plan = run.state.get("plan")
    if not plan:
        raise HTTPException(404, "This run has no plan yet")
    return plan


@router.get(
    "/{run_id}/reconciliation",
    responses={401: {"model": ErrorResponse}, 404: {"model": ErrorResponse}},
    summary="Every payment in the window in exactly one bucket with a reason code; summary plus a paged list",
)
def run_reconciliation(
    run_id: str,
    bucket: str | None = Query(None, description="REPLAY, REFUND, ALREADY_HEALED, ALREADY_REFUNDED, HEALTHY, NOT_AFFECTED or MANUAL_REVIEW"),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    _: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    run = db.get(IncidentRun, run_id)
    if not run:
        raise HTTPException(404, "Run not found")
    rec = run.state.get("reconciliation")
    if not rec:
        raise HTTPException(404, "This run has no reconciliation yet")
    if bucket and bucket not in rec["counts"]:
        raise HTTPException(422, f"Unknown bucket '{bucket}'. Valid: {', '.join(rec['counts'])}")
    items = [i for i in rec["items"] if not bucket or i["bucket"] == bucket]
    summary = {k: v for k, v in rec.items() if k != "items"}
    return {"run_id": run_id, **summary, "filtered_total": len(items), "limit": limit, "offset": offset,
            "items": items[offset:offset + limit]}


@router.get(
    "/{run_id}/hypotheses",
    responses={401: {"model": ErrorResponse}, 404: {"model": ErrorResponse}},
    summary="Hypotheses with evidence for and against, the chosen root cause and the past-incident assessment",
)
def run_hypotheses(run_id: str, _: User = Depends(get_current_user), db: Session = Depends(get_db)):
    run = db.get(IncidentRun, run_id)
    if not run:
        raise HTTPException(404, "Run not found")
    s = run.state
    return {"run_id": run_id, "hypotheses": s.get("hypotheses", []), "root_cause": s.get("root_cause"),
            "past_incidents": s.get("past_incidents", [])}


@router.get(
    "/{run_id}/events",
    response_model=list[EventOut],
    responses={401: {"model": ErrorResponse}, 404: {"model": ErrorResponse}},
    summary="The run's timeline, oldest first. Poll with ?after=<last event id>",
)
def run_events(
    run_id: str,
    after: int = Query(0, ge=0),
    _: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if not db.get(IncidentRun, run_id):
        raise HTTPException(404, "Run not found")
    return db.scalars(select(RunEvent).where(RunEvent.run_id == run_id, RunEvent.id > after).order_by(RunEvent.id)).all()


# ---- Approval: approve, reject or edit the pending plan -------------------------------------------------------------

class ApproveRequest(BaseModel):
    plan_hash: str = Field(min_length=64, max_length=64, description="The hash of the plan the approver read")
    comment: str | None = Field(None, max_length=1000)


class RejectRequest(BaseModel):
    plan_hash: str = Field(min_length=64, max_length=64)
    reason: str = Field(min_length=5, max_length=1000)


class EditRequest(BaseModel):
    plan_hash: str = Field(min_length=64, max_length=64)
    exclude_payment_ids: list[str] = Field(default_factory=list, max_length=200)
    exclude_buckets: list[Literal["REPLAY", "REFUND"]] = Field(default_factory=list)
    replay_batch_size: int | None = Field(None, ge=1, le=plan_mod.REPLAY_BATCH, description="Smaller batches only")
    refund_batch_size: int | None = Field(None, ge=1, le=plan_mod.REFUND_BATCH, description="Smaller batches only")
    note: str | None = Field(None, max_length=1000)


class ApprovalOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    run_id: str
    decision: str
    plan_version: int
    plan_hash: str
    actor_email: str
    comment: str | None
    details: dict[str, Any]
    created_at: datetime


DECISION_ERRORS = {401: {"model": ErrorResponse}, 403: {"model": ErrorResponse}, 404: {"model": ErrorResponse},
                   409: {"model": ErrorResponse, "description": "Plan not awaiting a decision, or the hash is stale"}}


def _pending(db: Session, run_id: str, plan_hash: str) -> tuple[IncidentRun, dict]:
    run = db.get(IncidentRun, run_id)
    if not run:
        raise HTTPException(404, "Run not found")
    plan = run.state.get("plan")
    if not plan or plan["status"] != "PENDING" or run.status != RunStatus.WAITING_APPROVAL:
        raise HTTPException(409, f"The plan is not awaiting a decision (run is {run.status.value}, "
                                 f"plan is {plan['status'] if plan else 'missing'})")
    if plan["hash"] != plan_hash:
        raise HTTPException(409, f"plan_hash does not match the current plan (version {plan['version']}); reload the plan")
    return run, plan


def _record(db: Session, run_id: str, decision: str, plan: dict, user: User, comment: str | None, details: dict | None = None):
    db.add(Approval(run_id=run_id, decision=decision, plan_version=plan["version"], plan_hash=plan["hash"],
                    actor_id=user.id, actor_email=user.email, comment=comment, details=details or {}))


@router.post("/{run_id}/approve", responses=DECISION_ERRORS, summary="Approve the pending plan (OPERATOR, ADMIN)")
def approve(run_id: str, body: ApproveRequest, user: User = Depends(require_roles(Role.OPERATOR, Role.ADMIN)),
            db: Session = Depends(get_db)):
    run, plan = _pending(db, run_id, body.plan_hash)
    if run.started_by_id == user.id and user.role != Role.ADMIN and not settings.allow_self_approval:
        raise HTTPException(403, "Four eyes: the person who started the run cannot approve its plan")
    plan = {**plan, "status": "APPROVED", "approved_by": user.email, "approved_at": utcnow().isoformat(timespec="seconds"),
            "approval_comment": body.comment}
    _record(db, run_id, "APPROVED", plan, user, body.comment)
    save_state(db, run, {**run.state, "plan": plan}, status=RunStatus.APPROVED)
    emit(db, run_id, "plan_approved", f"Plan version {plan['version']} approved by {user.email}", "approval",
         {"plan_hash": plan["hash"], "comment": body.comment})
    return plan


@router.post("/{run_id}/reject", responses=DECISION_ERRORS, summary="Reject the pending plan; nothing is changed (OPERATOR, ADMIN)")
def reject(run_id: str, body: RejectRequest, user: User = Depends(require_roles(Role.OPERATOR, Role.ADMIN)),
           db: Session = Depends(get_db)):
    run, plan = _pending(db, run_id, body.plan_hash)
    plan = {**plan, "status": "REJECTED", "rejected_by": user.email, "rejection_reason": body.reason}
    _record(db, run_id, "REJECTED", plan, user, body.reason)
    save_state(db, run, {**run.state, "plan": plan, "outcome": "rejected, no changes made"}, status=RunStatus.COMPLETED)
    emit(db, run_id, "plan_rejected", f"Plan version {plan['version']} rejected by {user.email}: {body.reason}", "approval",
         {"plan_hash": plan["hash"]})
    emit(db, run_id, "run_completed", "Run finished: plan rejected, no changes were made", "approval")
    return plan


@router.post("/{run_id}/edit", responses=DECISION_ERRORS, summary="Edit the plan: the agent re-plans a safer, smaller version that needs a fresh approval")
def edit(run_id: str, body: EditRequest, user: User = Depends(require_roles(Role.OPERATOR, Role.ADMIN)),
         db: Session = Depends(get_db)):
    run, old = _pending(db, run_id, body.plan_hash)
    if not (body.exclude_payment_ids or body.exclude_buckets or body.replay_batch_size or body.refund_batch_size):
        raise HTTPException(422, "Nothing to edit: give exclude_payment_ids, exclude_buckets or a smaller batch size")
    rec = run.state["reconciliation"]
    actionable = {i["payment_id"] for i in rec["items"] if i["bucket"] in plan_mod.NEEDS_RECOVERY}
    unknown = sorted(set(body.exclude_payment_ids) - actionable)
    if unknown:
        raise HTTPException(422, f"These payments are not in the plan, so they cannot be excluded: {', '.join(unknown[:10])}")

    prev = old.get("edits", {})
    sizes = {k: min(v for v in (prev.get(k), getattr(body, k)) if v) for k in ("replay_batch_size", "refund_batch_size")
             if prev.get(k) or getattr(body, k)}
    exclusions = {"by": user.email, "note": body.note,
                  "payment_ids": sorted(set(prev.get("payment_ids", [])) | set(body.exclude_payment_ids)),
                  "buckets": sorted(set(prev.get("buckets", [])) | set(body.exclude_buckets)), **sizes}

    state = dict(run.state)
    token = current_run.set(run_id)
    try:
        new = make_plan(db, user, run_id, state, version=old["version"] + 1, exclusions=exclusions)
    except StepFailed as exc:
        db.rollback()
        raise HTTPException(422, str(exc))
    finally:
        current_run.reset(token)
    state["plan_history"] = [*state.get("plan_history", []), {**old, "status": "SUPERSEDED"}]
    _record(db, run_id, "EDITED", old, user, body.note, {"new_version": new["version"], "new_hash": new["hash"],
                                                          "edits": new["edits"]})
    save_state(db, run, state)
    emit(db, run_id, "plan_edited", f"{user.email} edited the plan; version {new['version']} needs a fresh approval",
         "approval", {"old_hash": old["hash"], "new_hash": new["hash"], "edits": new["edits"]})
    emit(db, run_id, "awaiting_approval", "The edited plan is ready. Nothing will change until a human approves it",
         "approval", {"plan_hash": new["hash"], "version": new["version"]})
    return new


@router.post(
    "/{run_id}/finalize",
    responses=DECISION_ERRORS,
    summary="Build the final report, resolve the ticket and save the lesson to memory (OPERATOR, ADMIN). Idempotent.",
)
def finalize(run_id: str, user: User = Depends(require_roles(Role.OPERATOR, Role.ADMIN)), db: Session = Depends(get_db)):
    run = db.get(IncidentRun, run_id)
    if not run:
        raise HTTPException(404, "Run not found")
    if run.state.get("report"):
        return run.state["report"]                       # a second press returns the same report and changes nothing
    ex = run.state.get("execution")
    if run.status != RunStatus.EXECUTED or not ex or not ex.get("verification", {}).get("matches"):
        raise HTTPException(409, f"Only an executed run whose final reconciliation matched can be finalized "
                                 f"(run is {run.status.value})")

    events = list(db.scalars(select(RunEvent).where(RunEvent.run_id == run_id).order_by(RunEvent.id)))
    approvals = list(db.scalars(select(Approval).where(Approval.run_id == run_id)))
    report = report_mod.build_report(db, run, events, approvals)
    facts = {"headline": report["headline"], "recovery": report["recovery"], "safety": report["safety"],
             "root_cause": report["root_cause"], "recommendations": [r["title"] for r in report["recommendations"]]}
    report["executive_summary"] = reasoning.narrate(db, run_id, "finalize", "report", facts, report["headline"])

    t_run, t_write = current_run.set(run_id), writes_allowed.set(True)
    try:
        run_tool(db, user, "update_incident_report", {
            "incident_ref": ex["incident_ref"], "update_key": f"{run_id}-resolved", "status": "RESOLVED",
            "note": "Recovery verified; the report and recommendations are attached",
            "add_recommendations": [r["title"] for r in report["recommendations"]], "dry_run": False})
    except (ToolExecutionError, ToolArgumentError) as exc:
        raise HTTPException(409, f"The ticket could not be resolved: {getattr(exc, 'message', None) or exc}")
    finally:
        writes_allowed.reset(t_write)
        current_run.reset(t_run)
    report["recovery"]["ticket"]["status"] = "RESOLVED"

    number = (db.scalar(select(func.count()).select_from(Lesson)) or 0) + 1
    lesson = report_mod.build_lesson(run, report, number)
    db.add(Lesson(**lesson))
    save_state(db, run, {**run.state, "report": report, "lesson_id": lesson["lesson_id"]}, step="finalize",
               status=RunStatus.COMPLETED)
    lesson_index.sync_lessons()
    emit(db, run_id, "report_ready", report["headline"], "finalize", {"recommendations": len(report["recommendations"])})
    emit(db, run_id, "lesson_saved", f"Saved {lesson['lesson_id']} to memory: {lesson['title']}", "finalize")
    emit(db, run_id, "run_completed", "Incident resolved and closed", "finalize")
    return report


@router.get(
    "/{run_id}/report",
    responses={401: {"model": ErrorResponse}, 404: {"model": ErrorResponse}},
    summary="The final recovery report with before and after, safety record and cited recommendations",
)
def report(run_id: str, _: User = Depends(get_current_user), db: Session = Depends(get_db)):
    run = db.get(IncidentRun, run_id)
    if not run:
        raise HTTPException(404, "Run not found")
    if not run.state.get("report"):
        raise HTTPException(404, "This run has no report yet")
    return run.state["report"]


@router.post(
    "/{run_id}/execute",
    status_code=202,
    responses=DECISION_ERRORS,
    summary="Execute the approved plan in the background; also resumes a stopped execution (OPERATOR, ADMIN)",
)
def execute(run_id: str, background: BackgroundTasks, user: User = Depends(require_roles(Role.OPERATOR, Role.ADMIN)),
            db: Session = Depends(get_db)):
    run = db.get(IncidentRun, run_id)
    if not run:
        raise HTTPException(404, "Run not found")
    plan = run.state.get("plan")
    if run.status not in (RunStatus.APPROVED, RunStatus.STOPPED) or not plan or plan["status"] != "APPROVED":
        raise HTTPException(409, f"Only an approved plan can be executed (run is {run.status.value}, "
                                 f"plan is {plan['status'] if plan else 'missing'})")
    save_state(db, run, run.state, step="execute", status=RunStatus.EXECUTING)
    background.add_task(execute_plan, run_id, user.id)
    return {"run_id": run_id, "status": "EXECUTING", "plan_version": plan["version"], "plan_hash": plan["hash"]}


@router.get(
    "/{run_id}/execution",
    responses={401: {"model": ErrorResponse}, 404: {"model": ErrorResponse}},
    summary="Execution progress per step and batch, outcomes, and the final verification",
)
def execution(run_id: str, _: User = Depends(get_current_user), db: Session = Depends(get_db)):
    run = db.get(IncidentRun, run_id)
    if not run:
        raise HTTPException(404, "Run not found")
    ex = run.state.get("execution")
    if not ex:
        raise HTTPException(404, "This run has not been executed")
    return {"run_id": run_id, "run_status": run.status.value, **ex}


@router.get("/{run_id}/approvals", response_model=list[ApprovalOut], responses={401: {"model": ErrorResponse}, 404: {"model": ErrorResponse}},
            summary="Every decision on the run's plans, newest first")
def approvals(run_id: str, _: User = Depends(get_current_user), db: Session = Depends(get_db)):
    if not db.get(IncidentRun, run_id):
        raise HTTPException(404, "Run not found")
    return db.scalars(select(Approval).where(Approval.run_id == run_id).order_by(Approval.id.desc())).all()
