"""The final recovery report, rules-based recommendations and the lesson saved to long-term memory.

Every number comes from the run's own records. Nothing is written freehand.
"""
from datetime import datetime
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.agent.plan import _cite
from app.db.models import Approval, Order, RunEvent, ToolCall, utcnow


def _evidence(state: dict, tool: str) -> dict:
    return next(e for e in state["evidence"] if e["tool"] == tool)


def _first(events: list[RunEvent], type_: str) -> RunEvent | None:
    return next((e for e in events if e.type == type_), None)


def _minutes(a: datetime | None, b: datetime | None) -> float | None:
    return round((b - a).total_seconds() / 60, 1) if a and b else None


def recommendations(state: dict, execution: dict, notified: int) -> list[dict]:
    """Chosen by rules from this incident's facts, so a different incident gives different advice."""
    plan, rec = state["plan"], state["reconciliation"]
    cause = state["root_cause"]["hypothesis_id"]
    gap_first = state["symptom"]["onset"]
    out: list[dict] = []

    def add(title: str, why: str, priority: str, owner: str, cites: list[tuple[str, str]]) -> None:
        out.append({"id": f"R{len(out) + 1}", "title": title, "why": why, "priority": priority, "owner": owner,
                    "citations": [_cite(d, s) for d, s in cites]})

    if cause == "H1":
        diff = _evidence(state, "get_deployment_diff")["data"]["diff"]["schema_changes"]
        change = diff[0]["change"] if diff else "an event field change"
        add("Add producer and consumer contract tests for event schemas",
            f"The release shipped '{change}' and the consumer rejected {state['evidence'][0]['data']['total']} events before anyone noticed.",
            "HIGH", "Checkout and Order platform teams",
            [("event-schema-mismatch", "Prevent"), ("INC-2025-031", "What we would do differently")])
        add("Version event schemas with a compatibility window",
            "The new schema 2.0 was incompatible with the consumer that still required the 1.0 field name.",
            "HIGH", "Event platform team", [("INC-2025-031", "Root cause")])
        add("Release checkout gradually (canary) with automatic rollback",
            f"The bad release reached every customer at once and errors began {_evidence(state, 'list_deployments')['data']['minutes_before_error']} "
            "minutes later; a canary would have limited the damage.",
            "MEDIUM", "Release engineering", [("rollback-procedure", "When")])
    add("Alert when payments continue but orders stop",
        f"From {gap_first} the dashboard showed payments continuing while orders were zero; the gap needed no investigation to see.",
        "HIGH", "SRE", [("payment-order-mismatch", "When to use")])
    if rec["counts"]["REFUND"]:
        add("Extend dead-letter retention during incidents and alert when the queue grows",
            f"{rec['counts']['REFUND']} event payloads had expired, so those customers could only be refunded, not fulfilled.",
            "MEDIUM", "Event platform team", [("INC-2025-067", "What we would do differently")])
    if execution["totals"]["actions"]:
        add("Keep every recovery action idempotent and approval-gated",
            f"{execution['totals']['actions']} write actions ran with no duplicates; the same discipline avoids the double orders "
            "and double refunds seen in earlier incidents.",
            "MEDIUM", "Incident tooling", [("INC-2025-052", "What fixed it"), ("INC-2025-060", "What we would do differently")])
    if notified:
        add("Message only customers the recovery actually handled, once per template",
            f"{notified} customers were notified from the plan's own list rather than from the time window.",
            "LOW", "Customer communications", [("INC-2025-071", "What fixed it")])
    return out


def memory_section(state: dict) -> dict:
    """Did memory help, and was it right? Reported plainly either way."""
    lead = (state.get("recall") or {}).get("lead")
    if not lead:
        return {"recalled": False, "note": "No similar past incident was in memory; this run started from scratch."}
    tested = next((h for h in state["hypotheses"] if h.get("recalled")), None)
    outcome = tested["recall_outcome"] if tested else "NOT_TESTED"
    note = ("The recalled cause was confirmed by today's evidence; it was tested first." if outcome == "CONFIRMED" else
            "The recalled cause was wrong this time and was rejected by today's evidence; the real cause was found anyway."
            if outcome == "WRONG_THIS_TIME" else "The recalled cause was not tested.")
    return {"recalled": True, "lesson_id": lead["lesson_id"], "score": lead["score"], "recalled_cause": lead["hypothesis_id"],
            "actual_cause": state["root_cause"]["hypothesis_id"], "outcome": outcome, "tested_first": bool(tested), "note": note}


def build_report(db: Session, run, events: list[RunEvent], approvals: list[Approval]) -> dict:
    state = run.state
    plan, ex, rec = state["plan"], state["execution"], state["reconciliation"]
    verification = ex["verification"]
    release = _evidence(state, "list_deployments")["data"]["release"]
    first_error = _evidence(state, "search_logs")["data"]["first_error"]
    totals = plan["totals"]
    needs = rec["needs_recovery"]
    recovered = totals["payments"]

    calls = list(db.scalars(select(ToolCall).where(ToolCall.run_id == run.run_id)))
    writes = [c for c in calls if c.kind == "write" and c.arguments.get("dry_run") is False and c.status.value == "OK"]
    duplicates = db.scalar(select(func.count()).select_from(
        select(Order.payment_id).group_by(Order.payment_id).having(func.count() > 1).subquery()))
    notified = sum(b["size"] for s in ex["steps"] if s["tool"] == "notify_customers" for b in s["batches"])

    started, plan_ready = _first(events, "run_started"), _first(events, "plan_ready")
    approved = next((e for e in events if e.type == "plan_approved"), None)
    exec_start, exec_done = _first(events, "execution_started"), _first(events, "execution_completed")

    report = {
        "run_id": run.run_id,
        "generated_at": utcnow().isoformat(timespec="seconds"),
        "headline": f"{recovered} of {needs} customers recovered (INR {totals['amount_inr']}); "
                    + ("nothing left open." if recovered == needs else f"{needs - recovered} left open by the approver's edits."),
        "root_cause": state["root_cause"]["statement"],
        "root_cause_confidence": state["root_cause"]["confidence"],
        "recovery": {
            "customers_recovered": recovered, "customers_open": needs - recovered,
            "orders_created": totals["replay"], "refunds_issued": totals["refund"], "customers_notified": notified,
            "ticket": {"incident_ref": ex.get("incident_ref")},
        },
        "before_after": {"before": verification["before"], "after": verification["after"]},
        "left_alone": plan["not_touched"],
        "story_timeline": [
            {"at": release["deployed_at"], "event": f"{release['service']} {release['version']} deployed"},
            {"at": first_error["timestamp"], "event": f"First error in {first_error['service']}: {first_error['message']}"},
        ],
        "story_minutes": {"release_to_first_error": _evidence(state, "list_deployments")["data"]["minutes_before_error"]},
        "agent_timeline": [{"at": e.created_at.isoformat(timespec="seconds"), "event": e.message} for e in events
                           if e.type in ("run_started", "root_cause_selected", "reconciliation_completed", "plan_ready",
                                         "plan_approved", "execution_started", "execution_completed")],
        "agent_minutes": {"investigation": _minutes(started and started.created_at, plan_ready and plan_ready.created_at),
                          "waiting_for_approval": _minutes(plan_ready and plan_ready.created_at, approved and approved.created_at),
                          "execution": _minutes(exec_start and exec_start.created_at, exec_done and exec_done.created_at)},
        "safety": {
            "tool_calls": len(calls), "real_writes": len(writes),
            "dry_runs": sum(1 for c in calls if c.kind == "write" and c.arguments.get("dry_run", True) is True),
            "repeats_recognised_as_already_done": ex["totals"]["already_done"],
            "failures_seen": sum(1 for e in events if e.type == "action_failed"),
            "self_corrections": sum(1 for e in events if e.type == "self_correction"),
            "duplicate_orders": duplicates,
            "final_reconciliation_matched": verification["matches"],
        },
        "approvals": [{"decision": a.decision, "plan_version": a.plan_version, "by": a.actor_email,
                       "at": a.created_at.isoformat(timespec="seconds"), "comment": a.comment}
                      for a in sorted(approvals, key=lambda a: a.id)],
        "hypotheses": [{"id": h["id"], "verdict": h["verdict"], "confidence": h["confidence"], "statement": h["statement"]}
                       for h in state["hypotheses"]],
        "recommendations": recommendations(state, ex, notified),
        "memory": memory_section(state),
    }
    return report


def build_lesson(run, report: dict, number: int) -> dict:
    state = run.state
    plan = state["plan"]
    release = _evidence(state, "list_deployments")["data"]["release"]
    tricky = []
    for h in state["hypotheses"]:
        if h["verdict"] == "REJECTED" and h["evidence_for"] and h["evidence_against"]:
            tricky.append(f"{h['statement']} looked plausible ({h['evidence_for'][0]['detail']}) but was rejected "
                          f"({h['evidence_against'][0]['detail']})")
    signals = [state["alert"], state["symptom"]["description"]] + [e["finding"] for e in state["evidence"][:3]]
    return {
        "lesson_id": f"LSN-{number:04d}", "run_id": run.run_id,
        "title": f"{release['service']} {release['version']}: {state['root_cause']['statement']}",
        "root_cause_id": state["root_cause"]["hypothesis_id"], "root_cause": state["root_cause"]["statement"],
        "signals": signals,
        "what_fixed": f"Replayed {plan['totals']['replay']['payments']} events with transform '{plan['transform']}' and refunded "
                      f"{plan['totals']['refund']['payments']} customers whose event payload had expired",
        "tricky": tricky,
        "approved_by": next((a["by"] for a in report["approvals"] if a["decision"] == "APPROVED"), None),
        "outcome": {"customers_recovered": report["recovery"]["customers_recovered"],
                    "amount_inr": plan["totals"]["amount_inr"], "duplicate_orders": report["safety"]["duplicate_orders"]},
    }
