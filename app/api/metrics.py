from collections import Counter, defaultdict
from datetime import datetime
from decimal import Decimal

from fastapi import APIRouter, Depends
from fastapi.responses import PlainTextResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.auth.deps import get_current_user
from app.auth.schemas import ErrorResponse
from app.db.models import (
    Approval,
    IdempotencyKey,
    IncidentRun,
    Lesson,
    Notification,
    RunEvent,
    ToolCall,
    User,
)
from app.db.session import get_db

router = APIRouter(tags=["Metrics"])


def _avg(values: list[float]) -> float | None:
    return round(sum(values) / len(values), 2) if values else None


def _seconds(a: datetime | None, b: datetime | None) -> float | None:
    return (b - a).total_seconds() if a and b else None


def compute_metrics(db: Session) -> dict:
    runs = list(db.scalars(select(IncidentRun)))
    events_by_run: dict[str, dict[str, datetime]] = defaultdict(dict)
    event_counts: Counter = Counter()
    llm_tokens, llm_ms = 0, []
    for e in db.scalars(select(RunEvent)):
        events_by_run[e.run_id].setdefault(e.type, e.created_at)
        event_counts[e.type] += 1
        if e.type == "llm_call":
            llm_tokens += int(e.data.get("tokens") or 0)
            llm_ms.append(float(e.data.get("ms") or 0))

    def durations(start: str, end: str) -> list[float]:
        return [s for ev in events_by_run.values() if (s := _seconds(ev.get(start), ev.get(end))) is not None]

    recovered, money = 0, Decimal(0)
    for r in runs:
        report = r.state.get("report")
        if report:
            recovered += report["recovery"]["customers_recovered"]
            money += Decimal(report["recovery"]["orders_created"]["amount_inr"]) + Decimal(report["recovery"]["refunds_issued"]["amount_inr"])

    tools: dict[str, dict] = {}
    for t, status, n, avg_ms in db.execute(select(ToolCall.tool, ToolCall.status, func.count(), func.avg(ToolCall.duration_ms))
                                           .group_by(ToolCall.tool, ToolCall.status)):
        row = tools.setdefault(t, {"calls": 0, "errors": 0, "_ms": 0.0})
        row["calls"] += n
        row["errors"] += n if status.value == "ERROR" else 0
        row["_ms"] += float(avg_ms or 0) * n
    for row in tools.values():
        row["avg_ms"] = round(row.pop("_ms") / row["calls"], 1)

    return {
        "runs": {"total": len(runs), "by_status": dict(Counter(r.status.value for r in runs)),
                 "stopped": sum(1 for r in runs if r.status.value == "STOPPED"),
                 "failed": sum(1 for r in runs if r.status.value == "FAILED")},
        "timing_seconds": {"investigation_avg": _avg(durations("run_started", "plan_ready")),
                           "approval_wait_avg": _avg(durations("plan_ready", "plan_approved")),
                           "execution_avg": _avg(durations("execution_started", "execution_completed"))},
        "tool_calls": {"total": sum(t["calls"] for t in tools.values()), "errors": sum(t["errors"] for t in tools.values()),
                       "by_tool": dict(sorted(tools.items()))},
        "agent": {"self_corrections": event_counts["self_correction"], "action_failures": event_counts["action_failed"],
                  "memory_recalls": event_counts["memory_recalled"], "hypotheses_tested": event_counts["hypothesis_tested"],
                  "batches_verified": event_counts["batch_verified"]},
        "approvals": dict(Counter(a for (a,) in db.execute(select(Approval.decision)))),
        "recovery": {"customers_recovered": recovered, "amount_inr": f"{money:.2f}"},
        "idempotency": {"keys_by_action": dict(db.execute(select(IdempotencyKey.action, func.count()).group_by(IdempotencyKey.action)).all())},
        "memory": {"lessons": db.scalar(select(func.count()).select_from(Lesson))},
        "llm": {"calls": event_counts["llm_call"], "fallbacks": event_counts["llm_fallback"], "rejected": event_counts["llm_rejected"],
                "disagreements": event_counts["llm_disagreement"], "tokens": llm_tokens, "avg_ms": _avg(llm_ms)},
        "notifications": db.scalar(select(func.count()).select_from(Notification)),
    }


@router.get("/metrics", responses={401: {"model": ErrorResponse}}, summary="Numbers about the agent, computed from the stored records")
def metrics(_: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return compute_metrics(db)


@router.get(
    "/metrics/prometheus",
    response_class=PlainTextResponse,
    responses={401: {"model": ErrorResponse}},
    summary="The same numbers in the Prometheus text format, for a monitoring tool to scrape",
)
def metrics_prometheus(_: User = Depends(get_current_user), db: Session = Depends(get_db)):
    m = compute_metrics(db)
    lines = ["# HELP incident_runs Agent runs by status", "# TYPE incident_runs gauge"]
    lines += [f'incident_runs{{status="{s}"}} {n}' for s, n in sorted(m["runs"]["by_status"].items())]
    lines += ["# HELP agent_tool_calls_total Tool calls by tool", "# TYPE agent_tool_calls_total counter"]
    lines += [f'agent_tool_calls_total{{tool="{t}"}} {v["calls"]}' for t, v in m["tool_calls"]["by_tool"].items()]
    lines += ["# HELP agent_tool_errors_total Failed tool calls by tool", "# TYPE agent_tool_errors_total counter"]
    lines += [f'agent_tool_errors_total{{tool="{t}"}} {v["errors"]}' for t, v in m["tool_calls"]["by_tool"].items()]
    scalars = {
        "agent_self_corrections_total": m["agent"]["self_corrections"],
        "agent_action_failures_total": m["agent"]["action_failures"],
        "agent_memory_recalls_total": m["agent"]["memory_recalls"],
        "recovery_customers_total": m["recovery"]["customers_recovered"],
        "recovery_amount_inr": m["recovery"]["amount_inr"],
        "memory_lessons": m["memory"]["lessons"],
        "llm_calls_total": m["llm"]["calls"],
        "llm_fallbacks_total": m["llm"]["fallbacks"],
        "llm_rejected_total": m["llm"]["rejected"],
        "llm_tokens_total": m["llm"]["tokens"],
        "customer_notifications_total": m["notifications"],
    }
    for name, value in scalars.items():
        lines += [f"# TYPE {name} gauge", f"{name} {value}"]
    return "\n".join(lines) + "\n"
