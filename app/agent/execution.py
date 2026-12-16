"""Executes an approved plan: canary first, batches, a dry run before each batch, a verification after each,
stop at the first unfixable problem. Only actions listed in the approved plan are ever allowed."""
from decimal import Decimal

from sqlalchemy.orm import Session

from app.agent import plan as plan_mod
from app.agent import reconciliation as recon
from app.agent.events import emit, save_state
from app.connectors.base import ToolExecutionError
from app.connectors.context import current_run, writes_allowed
from app.connectors.registry import ToolArgumentError, ToolNotFound, run_tool
from app.db.models import IncidentRun, RunStatus, User, utcnow
from app.db.session import SessionLocal

STEP = "execute"


class ExecutionStopped(Exception):
    """The run halts safely; a human can look and resume."""


class Guard:
    """Allows only the actions the approved plan lists. Reads are always fine."""

    def __init__(self, plan: dict):
        self.events, self.refunds, self.notified, self.ticket_key = set(), set(), set(), None
        for s in plan["steps"]:
            for b in s["batches"]:
                if s["tool"] == "replay_event":
                    self.events |= {a["event_id"] for a in b["arguments"]}
                elif s["tool"] == "refund_payment":
                    self.refunds |= {a["payment_id"] for a in b["arguments"]}
                elif s["tool"] == "notify_customers":
                    self.notified |= {(b["arguments"]["template"], p) for p in b["payment_ids"]}
                elif s["tool"] == "create_incident_report":
                    self.ticket_key = b["arguments"]["incident_key"]

    def check(self, tool: str, args: dict) -> None:
        allowed = True
        if tool == "replay_event":
            allowed = args.get("event_id") in self.events
        elif tool == "refund_payment":
            allowed = args.get("payment_id") in self.refunds
        elif tool == "notify_customers":
            allowed = all((args.get("template"), p) in self.notified for p in args.get("payment_ids", []))
        elif tool == "create_incident_report":
            allowed = args.get("incident_key") == self.ticket_key
        elif tool == "update_incident_report":
            allowed = self.ticket_key is not None
        if not allowed:
            raise ExecutionStopped(f"{tool} {args} is not part of the approved plan, so it was refused")


def execute_plan(run_id: str, user_id: int) -> None:
    """Background entry point. Any failure becomes a STOPPED run with a plain reason."""
    with SessionLocal() as db:
        run = db.get(IncidentRun, run_id)
        user = db.get(User, user_id)
        state = dict(run.state)
        try:
            _execute(db, run, user, state)
        except ExecutionStopped as exc:
            _stop(db, run, state, str(exc))
        except Exception as exc:  # unexpected: still stop safely rather than leave the run EXECUTING
            _stop(db, run, state, f"{type(exc).__name__}: {exc}")


def _stop(db: Session, run: IncidentRun, state: dict, reason: str) -> None:
    db.rollback()
    ex = state.get("execution", {})
    ex.update(status="STOPPED", stopped_reason=reason, finished_at=utcnow().isoformat(timespec="seconds"))
    state["execution"] = ex
    save_state(db, run, state, step=STEP, status=RunStatus.STOPPED, error=reason)
    emit(db, run.run_id, "execution_stopped", f"Execution stopped safely: {reason}", STEP, {"reason": reason})


def _execute(db: Session, run: IncidentRun, user: User, state: dict) -> None:
    run_id, plan = run.run_id, state["plan"]
    guard = Guard(plan)
    amounts = {i["payment_id"]: i["amount"] for i in state["reconciliation"]["items"]}
    baseline_refunded = state["reconciliation"]["counts"]["ALREADY_REFUNDED"]

    previous = state.get("execution")
    resumed = bool(previous and previous.get("plan_hash") == plan["hash"])
    ex = previous if resumed else {"plan_hash": plan["hash"], "steps": [], "totals": {"actions": 0, "already_done": 0}}
    ex.update(status="EXECUTING", started_at=ex.get("started_at") or utcnow().isoformat(timespec="seconds"), stopped_reason=None)
    ex.pop("finished_at", None)
    state["execution"] = ex
    done_batches = {(s["step"], b["index"]) for s in ex["steps"] for b in s["batches"] if b["status"] == "VERIFIED"}
    emit(db, run_id, "execution_started", f"{'Resuming' if resumed else 'Starting'} execution of plan version {plan['version']}",
         STEP, {"plan_hash": plan["hash"], "already_verified_batches": len(done_batches)})
    save_state(db, run, state, step=STEP, status=RunStatus.EXECUTING)

    def call(tool: str, args: dict) -> dict:
        guard.check(tool, args)
        t_run, t_write = current_run.set(run_id), writes_allowed.set(True)
        try:
            return run_tool(db, user, tool, args)["result"]
        finally:
            writes_allowed.reset(t_write)
            current_run.reset(t_run)

    def read(tool: str, args: dict) -> dict:
        return call(tool, args)

    def correct(tool: str, args: dict, exc: Exception) -> dict:
        """One bounded retry, and only with a fix the approved plan already contains."""
        message = getattr(exc, "message", None) or "; ".join(getattr(exc, "errors", [])) or str(exc)
        emit(db, run_id, "action_failed", f"{tool} failed: {message}", STEP, {"tool": tool, "arguments": args})
        hits = call("search_knowledge", {"query": message[:480], "top_k": 2})["items"]
        cited = ", ".join(f"{h['doc_id']} ({h['section']})" for h in hits) or "nothing relevant"
        emit(db, run_id, "knowledge", f"Looked up the failure in the runbooks: {cited}", STEP,
             {"hits": [{k: h[k] for k in ("doc_id", "section", "source", "score")} for h in hits]})
        fix = plan_mod.transform_from_hint(message)
        if tool != "replay_event" or not fix or fix != plan["transform"]:
            raise ExecutionStopped(f"{tool} failed and no fix within the approved plan applies: {message}")
        emit(db, run_id, "self_correction", f"The error names transform '{fix}', which the approved plan already uses; "
             "re-checking this one action and retrying it once", STEP, {"fix": fix, "tool": tool})
        preview = call(tool, {**args, "dry_run": True})
        if preview["outcome"] not in ("WOULD_CREATE_ORDER", "ALREADY_DONE"):
            raise ExecutionStopped(f"the retry's dry run for {args} says {preview['outcome']}")
        try:
            return call(tool, args)
        except (ToolExecutionError, ToolArgumentError) as again:
            raise ExecutionStopped(f"{tool} failed again after one corrected retry: "
                                   f"{getattr(again, 'message', None) or '; '.join(getattr(again, 'errors', [])) or again}")

    def act(tool: str, args: dict) -> dict:
        try:
            return call(tool, args)
        except (ToolExecutionError, ToolArgumentError, ToolNotFound) as exc:
            return correct(tool, args, exc)

    totals = ex["totals"]
    counters = {"replayed": 0, "refunded": 0}

    for s in plan["steps"]:
        record = next((r for r in ex["steps"] if r["step"] == s["step"]), None)
        if not record:
            record = {"step": s["step"], "title": s["title"], "tool": s["tool"], "batches": []}
            ex["steps"].append(record)

        for index, batch in enumerate(s["batches"]):
            previous_batch = next((b for b in record["batches"] if b["index"] == index), None)
            size = max(len(batch["payment_ids"]), 1)
            if previous_batch and previous_batch["status"] == "VERIFIED":
                counters["replayed" if s["tool"] == "replay_event" else "refunded"] += (
                    len(batch["payment_ids"]) if s["tool"] in ("replay_event", "refund_payment") else 0)
                continue
            entry = {"index": index, "size": size, "status": "RUNNING", "outcomes": {}, "verified": False,
                     "started_at": utcnow().isoformat(timespec="seconds")}
            record["batches"] = [b for b in record["batches"] if b["index"] != index] + [entry]
            emit(db, run_id, "batch_started", f"Step {s['step']} batch {index + 1}/{len(s['batches'])}: {s['title']}", STEP,
                 {"step": s["step"], "batch": index, "size": size})

            def tally(outcome: str) -> None:
                entry["outcomes"][outcome] = entry["outcomes"].get(outcome, 0) + 1
                totals["actions"] += 1
                totals["already_done"] += outcome in ("ALREADY_DONE", "ALREADY_SENT")

            if s["tool"] == "replay_event":
                for a in batch["arguments"]:
                    pre = call("replay_event", {**a, "dry_run": True})
                    if pre["outcome"] not in ("WOULD_CREATE_ORDER", "ALREADY_DONE"):
                        raise ExecutionStopped(f"dry run for {a['event_id']} says {pre['outcome']}; nothing in this batch was changed")
                for a in batch["arguments"]:
                    tally(act("replay_event", a)["outcome"])
                counters["replayed"] += len(batch["payment_ids"])
                orders = read("get_orders", {"payment_ids": batch["payment_ids"], "limit": 200})["items"]
                by_payment = {o["payment_id"]: o for o in orders}
                bad = [p for p in batch["payment_ids"] if p not in by_payment or by_payment[p]["source"] != "AGENT_RECOVERY"
                       or Decimal(by_payment[p]["total_amount"]) != Decimal(amounts[p])]
                total_recovered = read("get_orders", {"source": "AGENT_RECOVERY", "limit": 1})["total"]
                if bad or total_recovered != counters["replayed"]:
                    raise ExecutionStopped(f"verification failed: {len(bad)} missing or wrong orders; {total_recovered} recovery "
                                           f"orders exist but {counters['replayed']} were expected")
            elif s["tool"] == "refund_payment":
                for a in batch["arguments"]:
                    pre = call("refund_payment", {**a, "dry_run": True})
                    if pre["outcome"] not in ("WOULD_REFUND", "ALREADY_DONE"):
                        raise ExecutionStopped(f"dry run for {a['payment_id']} says {pre['outcome']}; nothing in this batch was changed")
                for a in batch["arguments"]:
                    tally(act("refund_payment", a)["outcome"])
                counters["refunded"] += len(batch["payment_ids"])
                bad = [p for p in batch["payment_ids"]
                       if read("get_payments", {"payment_id": p})["items"][0]["status"] != "REFUNDED"]
                total_refunded = read("get_payments", {"status": "REFUNDED", "limit": 1})["total"]
                if bad or total_refunded != baseline_refunded + counters["refunded"]:
                    raise ExecutionStopped(f"verification failed: {len(bad)} payments not refunded; {total_refunded} refunded "
                                           f"in total but {baseline_refunded + counters['refunded']} were expected")
            elif s["tool"] == "notify_customers":
                args = {"payment_ids": batch["payment_ids"], "template": batch["arguments"]["template"]}
                pre = call("notify_customers", {**args, "dry_run": True})
                if pre["counts"].get("SKIPPED"):
                    raise ExecutionStopped(f"{pre['counts']['SKIPPED']} customers would be skipped; nothing was sent")
                result = call("notify_customers", {**args, "dry_run": False})
                for item in result["items"]:
                    tally(item["outcome"])
                if sum(result["counts"].get(o, 0) for o in ("SENT", "ALREADY_SENT")) != len(batch["payment_ids"]):
                    raise ExecutionStopped(f"verification failed: {result['counts']}")
            else:  # the incident ticket
                key = batch["arguments"]["incident_key"]
                plan_totals = plan["totals"]
                create = {
                    "incident_key": key, "severity": batch["arguments"]["severity"],
                    "title": "Payments captured but orders missing after the checkout release",
                    "summary": plan["summary"], "root_cause": plan["root_cause"],
                    "impact": {"affected_payments": plan_totals["payments"], "amount_inr": plan_totals["amount_inr"]},
                }
                call("create_incident_report", {**create, "dry_run": True})
                created = call("create_incident_report", {**create, "dry_run": False})
                tally(created["outcome"])
                actions = [f"Replayed {plan_totals['replay']['payments']} events with transform {plan['transform']}",
                           f"Refunded {plan_totals['refund']['payments']} payments whose event payload expired",
                           "Notified the affected customers"]
                upd = {"incident_ref": created["incident_ref"], "update_key": f"{run_id}-executed", "status": "MITIGATED",
                       "note": "Recovery executed from the approved plan", "add_actions": actions}
                call("update_incident_report", {**upd, "dry_run": True})
                tally(call("update_incident_report", {**upd, "dry_run": False})["outcome"])
                ex["incident_ref"] = created["incident_ref"]

            entry.update(status="VERIFIED", verified=True, finished_at=utcnow().isoformat(timespec="seconds"))
            save_state(db, run, state, step=STEP)
            emit(db, run_id, "batch_verified", f"Step {s['step']} batch {index + 1}/{len(s['batches'])} verified: {entry['outcomes']}",
                 STEP, {"step": s["step"], "batch": index, "outcomes": entry["outcomes"]})

    # Final check: reconcile again and compare with the start.
    before = state["reconciliation"]["counts"]
    after = recon.reconcile(state["symptom"]["onset"], lambda tool, args: {"result": read(tool, args)})["counts"]
    expected = {"REPLAY": before["REPLAY"] - plan["totals"]["replay"]["payments"],
                "REFUND": before["REFUND"] - plan["totals"]["refund"]["payments"],
                "ALREADY_HEALED": before["ALREADY_HEALED"] + plan["totals"]["replay"]["payments"],
                "ALREADY_REFUNDED": before["ALREADY_REFUNDED"] + plan["totals"]["refund"]["payments"]}
    ex["verification"] = {"before": before, "after": after, "expected": expected,
                          "matches": all(after[k] == v for k, v in expected.items())}
    if not ex["verification"]["matches"]:
        raise ExecutionStopped(f"the final reconciliation does not match the plan: expected {expected}, found "
                               f"{ {k: after[k] for k in expected} }")

    ex.update(status="EXECUTED", finished_at=utcnow().isoformat(timespec="seconds"))
    save_state(db, run, state, step=STEP, status=RunStatus.EXECUTED)
    emit(db, run_id, "execution_completed",
         f"Execution completed and verified: {plan['totals']['replay']['payments']} orders created, "
         f"{plan['totals']['refund']['payments']} refunds issued", STEP, ex["verification"])
