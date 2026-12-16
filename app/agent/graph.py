"""The agent: a LangGraph workflow of named steps sharing one notebook (the state).

Step 17 covers triage, evidence gathering and knowledge retrieval. The agent only reads: write tools are blocked
until a human approves a plan (a later step).
"""
from datetime import datetime, timedelta
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph
from sqlalchemy.orm import Session

from app.agent.events import emit, save_state
from app.agent import hypotheses as hyp
from app.agent import plan as plan_mod
from app.agent import reasoning
from app.agent import reconciliation as recon
from app.api.summary import get_summary
from app.connectors.base import ToolExecutionError
from app.connectors.context import current_run
from app.connectors.registry import ToolArgumentError, ToolNotFound, run_tool
from app.db.models import IncidentRun, RunStatus, User
from app.db.session import SessionLocal

STEPS = ["triage", "gather_evidence", "retrieve_knowledge", "validate_hypotheses"]


class AgentState(TypedDict, total=False):
    alert: str
    symptom: dict
    evidence: list[dict]
    knowledge: list[dict]
    hypotheses: list[dict]
    root_cause: dict | None
    past_incidents: list[dict]
    recall: dict
    investigation: list
    second_opinion: dict
    reconciliation: dict
    plan: dict
    attempts: int


class StepFailed(Exception):
    pass


def _call(db: Session, user: User, run_id: str, step: str, tool: str, arguments: dict) -> dict:
    """Runs one tool for the agent and records it on the run's timeline."""
    emit(db, run_id, "tool_call", f"Calling {tool}", step, {"tool": tool, "arguments": arguments})
    try:
        out = run_tool(db, user, tool, arguments)
    except (ToolArgumentError, ToolNotFound, ToolExecutionError) as exc:
        detail = getattr(exc, "message", None) or "; ".join(getattr(exc, "errors", [])) or str(exc)
        emit(db, run_id, "tool_error", f"{tool} failed: {detail}", step, {"tool": tool})
        raise StepFailed(f"{tool} failed: {detail}")
    emit(db, run_id, "tool_result", f"{tool} returned", step, {"tool": tool}, tool_call_id=out["call_id"])
    return out


def _finding(state: AgentState, tool: str, call_id: int, text: str, data: dict) -> None:
    state["evidence"].append({"id": f"E{len(state['evidence']) + 1}", "tool": tool, "call_id": call_id,
                              "finding": text, "data": data})


def make_plan(db: Session, user: User, run_id: str, state: dict, version: int = 1,
              exclusions: dict | None = None) -> dict:
    """Dry-runs a canary of each action, then builds the plan. Used for the first plan and for every edit."""
    def call(tool: str, arguments: dict) -> dict:
        return _call(db, user, run_id, "plan", tool, arguments)

    replay_items, refund_items, _ = plan_mod.select_actions(state["reconciliation"], exclusions)
    replay = replay_items[0] if replay_items else None
    refund = refund_items[0] if refund_items else None
    canary: dict = {}
    transform = "none"

    if replay:
        first = call("replay_event", {"event_id": replay["replay_event_id"]})["result"]
        if first["outcome"] == "WOULD_BE_REJECTED":
            failing = next(c for c in first["checks"] if not c["passed"])
            fix = plan_mod.transform_from_hint(failing["detail"])
            if not fix:
                raise StepFailed(f"Canary dry run failed and offered no fix: {failing['detail']}")
            emit(db, run_id, "self_correction", f"The dry run was rejected ({failing['detail']}); retrying with "
                 f"transform '{fix}'", "plan", {"problem": failing["detail"], "fix": fix})
            transform = fix
            retry = call("replay_event", {"event_id": replay["replay_event_id"], "transform": transform})["result"]
        else:
            retry = first
        if retry["outcome"] != "WOULD_CREATE_ORDER":
            raise StepFailed(f"Canary replay dry run failed: {retry['outcome']}")
        canary["replay"] = {"payment_id": replay["payment_id"], "event_id": replay["replay_event_id"],
                            "first_attempt": first["outcome"], "transform": transform, "outcome": retry["outcome"],
                            "checks": retry["checks"]}
    if refund:
        dry = call("refund_payment", {"payment_id": refund["payment_id"], "reason": plan_mod.REFUND_REASON})["result"]
        if dry["outcome"] != "WOULD_REFUND":
            raise StepFailed(f"Canary refund dry run failed: {dry['outcome']}")
        canary["refund"] = {"payment_id": refund["payment_id"], "outcome": dry["outcome"], "checks": dry["checks"]}

    try:
        plan = plan_mod.build_plan(run_id, state, transform, canary, version=version, exclusions=exclusions)
    except plan_mod.PlanError as exc:
        raise StepFailed(f"Plan refused: {exc}")
    state["plan"] = plan
    opinion = state.get("second_opinion") or {}
    if opinion.get("agrees") is False:
        plan["warnings"] = [f"The model's second opinion differs from the rules: it names {opinion['root_cause_id']} "
                            f"({opinion['reasoning']}). Check the evidence before approving."]
    plan["concerns"] = opinion.get("concerns", [])
    facts = {"summary": plan["summary"], "totals": plan["totals"], "root_cause": plan["root_cause"], "transform": plan["transform"],
             "steps": [s["title"] for s in plan["steps"]], "left_alone": plan["not_touched"],
             "canary": {k: v["outcome"] for k, v in canary.items()}}
    plan["narrative"] = reasoning.narrate(db, run_id, "plan", "plan", facts, plan["summary"])
    plan["hash"] = plan_mod.content_hash(plan)
    emit(db, run_id, "plan_ready", plan["summary"], "plan",
         {"version": plan["version"], "hash": plan["hash"], "totals": plan["totals"], "steps": len(plan["steps"])})
    return plan


def build_graph(run_id: str, user_id: int):
    def with_session(step: str, work):
        def node(state: AgentState) -> AgentState:
            with SessionLocal() as db:
                run = db.get(IncidentRun, run_id)
                user = db.get(User, user_id)
                token = current_run.set(run_id)
                try:
                    save_state(db, run, dict(state), step=step)
                    emit(db, run_id, "step_started", f"Step started: {step}", step)
                    new_state = work(db, user, state)
                    save_state(db, run, dict(new_state), step=step)
                    emit(db, run_id, "step_completed", f"Step completed: {step}", step)
                    return new_state
                finally:
                    current_run.reset(token)
        return node

    def triage(db: Session, user: User, state: AgentState) -> AgentState:
        summary = get_summary(user, db)
        series = [p.model_dump(mode="json") for p in summary.series]
        seen_orders, onset = False, None
        for p in series:
            if p["orders_created"] > 0:
                seen_orders = True
            elif seen_orders and p["payments_captured"] > 0:
                onset = p
                break
        if not onset:
            raise StepFailed("The dashboard shows no gap between payments and orders; nothing to investigate")
        latest = summary.latest_deployment
        state["symptom"] = {
            "summary": f"From {onset['bucket_start']} payments continue ({onset['payments_captured']} in that 15 minutes) "
                       "but no orders are created",
            "onset": onset["bucket_start"],
            "description": "Payments keep being captured while no orders are created",
            "payments_in_first_bucket": onset["payments_captured"],
            "orders_in_first_bucket": onset["orders_created"],
            "latest_deployment": latest.model_dump(mode="json") if latest else None,
            "errors_since_latest_deployment": [e.model_dump() for e in summary.errors_since_latest_deployment],
        }
        emit(db, run_id, "finding", state["symptom"]["summary"], "triage", state["symptom"])
        return state

    def gather_evidence(db: Session, user: User, state: AgentState) -> AgentState:
        state["evidence"] = []
        onset = state["symptom"]["onset"]

        found = _call(db, user, run_id, "gather_evidence", "search_logs",
                      {"level": "ERROR", "from": onset, "limit": 5})
        logs, out = found["result"], found["call_id"]
        if not logs["items"]:
            raise StepFailed("No error logs found after the symptom began")
        first = logs["items"][0]
        _finding(state, "search_logs", out, f"First error at {first['timestamp']} in {first['service']}: "
                 f"\"{first['message']}\" ({logs['total']} errors since {onset})", {"first_error": first, "total": logs["total"]})
        emit(db, run_id, "finding", state["evidence"][-1]["finding"], "gather_evidence", tool_call_id=out)

        first_time = datetime.fromisoformat(first["timestamp"])
        releases = _call(db, user, run_id, "gather_evidence", "list_deployments",
                         {"to": first["timestamp"]})
        out = releases["call_id"]
        items = releases["result"]["items"]
        if not items:
            raise StepFailed("No release found before the first error")
        suspect = items[0]
        gap = int((first_time - datetime.fromisoformat(suspect["deployed_at"])) / timedelta(minutes=1))
        _finding(state, "list_deployments", out, f"Closest release before the first error: {suspect['service']} "
                 f"{suspect['version']} at {suspect['deployed_at']}, {gap} minutes earlier", {"release": suspect, "minutes_before_error": gap})
        emit(db, run_id, "finding", state["evidence"][-1]["finding"], "gather_evidence", tool_call_id=out)

        diff = _call(db, user, run_id, "gather_evidence", "get_deployment_diff",
                     {"service": suspect["service"], "version": suspect["version"]})
        d = diff["result"]
        parts = [f"{s['event']}: {s['change']}" for s in d["schema_changes"]] + \
                [f"config {c['key']} {c['old']} -> {c['new']}" for c in d["config_changes"]]
        _finding(state, "get_deployment_diff", diff["call_id"],
                 f"{suspect['version']} changed: " + "; ".join(parts), {"diff": d})
        emit(db, run_id, "finding", state["evidence"][-1]["finding"], "gather_evidence", tool_call_id=diff["call_id"])

        pays = _call(db, user, run_id, "gather_evidence", "get_payments",
                     {"status": "CAPTURED", "from": first["timestamp"], "limit": 1})
        r = pays["result"]
        _finding(state, "get_payments", pays["call_id"],
                 f"{r['total']} payments captured since the first error, worth INR {r['total_amount']} "
                 "(not yet checked against orders)", {"total": r["total"], "total_amount": r["total_amount"]})
        emit(db, run_id, "finding", state["evidence"][-1]["finding"], "gather_evidence", tool_call_id=pays["call_id"])

        def explore(tool: str, arguments: dict) -> dict:
            try:
                return _call(db, user, run_id, "gather_evidence", tool, arguments)
            except StepFailed as exc:
                raise RuntimeError(str(exc))               # the model gets the plain error back and may correct itself

        state["investigation"] = reasoning.investigate(db, run_id, "gather_evidence", state, explore)
        for s in state["investigation"]:
            if s.get("call_id"):
                _finding(state, s["tool"], s["call_id"], f"The model checked {s['tool']} {s['arguments']}: {s['summary']}",
                         {"model_chosen": True})
        return state

    def retrieve_knowledge(db: Session, user: User, state: AgentState) -> AgentState:
        first_error = next(e for e in state["evidence"] if e["tool"] == "search_logs")["data"]["first_error"]["message"]
        diff_text = next(e for e in state["evidence"] if e["tool"] == "get_deployment_diff")["finding"]
        queries = [
            f"{first_error}. {diff_text}",
            "payments captured but orders missing, how to find affected customers",
            "decide between replay and refund for parked events",
        ]
        state["knowledge"] = []
        for q in queries:
            out = _call(db, user, run_id, "retrieve_knowledge", "search_knowledge", {"query": q[:500], "top_k": 3})
            hits = out["result"]["items"]
            state["knowledge"].append({"query": q, "call_id": out["call_id"], "hits": hits})
            cited = ", ".join(f"{h['doc_id']} ({h['section']}, {h['score']})" for h in hits) or "nothing relevant"
            emit(db, run_id, "knowledge", f"Retrieved for \"{q[:80]}\": {cited}", "retrieve_knowledge",
                 {"query": q, "hits": [{k: h[k] for k in ("doc_id", "section", "source", "score")} for h in hits]},
                 tool_call_id=out["call_id"])
        return state

    def recall(db: Session, user: User, state: AgentState) -> AgentState:
        """Memory only points: a recalled cause becomes a lead to test first, never a conclusion."""
        query = f"{state['alert']}. {state['symptom']['description']}"
        out = _call(db, user, run_id, "recall", "search_memory", {"query": query[:500], "top_k": 3})
        matches = out["result"]["items"]
        top = matches[0] if matches else None
        state["recall"] = {"query": query, "call_id": out["call_id"], "matches": matches,
                           "lead": {"hypothesis_id": top["root_cause_id"], "lesson_id": top["lesson_id"], "score": top["score"]}
                           if top else None}
        if top:
            tricky = f" Tricky last time: {top['tricky'][0]}." if top["tricky"] else ""
            emit(db, run_id, "memory_recalled",
                 f"I have seen something like this before: {top['lesson_id']} (score {top['score']}), cause "
                 f"{top['root_cause_id']}: {top['root_cause']}. Fixed by: {top['what_fixed']}.{tricky} "
                 "I will test that cause first, but every hypothesis is still checked against today's evidence.",
                 "recall", state["recall"]["lead"], tool_call_id=out["call_id"])
        else:
            emit(db, run_id, "memory_empty", "No similar past incident in memory; investigating from scratch", "recall",
                 tool_call_id=out["call_id"])
        return state

    def validate_hypotheses(db: Session, user: User, state: AgentState) -> AgentState:
        def call(tool: str, arguments: dict) -> dict:
            return _call(db, user, run_id, "validate_hypotheses", tool, arguments)

        lead = (state.get("recall") or {}).get("lead")
        hypotheses = hyp.validate_all(state, call, lead["hypothesis_id"] if lead else None)
        state["hypotheses"] = hypotheses
        for h in hypotheses:
            note = ""
            if h.get("recalled"):
                h["recalled_from"] = lead["lesson_id"]
                h["recall_outcome"] = "CONFIRMED" if h["verdict"] == "SUPPORTED" else "WRONG_THIS_TIME"
                note = f" [recalled from {lead['lesson_id']}, tested first: {h['recall_outcome']}]"
            emit(db, run_id, "hypothesis_tested",
                 f"{h['id']} {h['verdict']} ({h['confidence']}): {h['statement']}{note}", "validate_hypotheses",
                 {"id": h["id"], "verdict": h["verdict"], "confidence": h["confidence"],
                  "for": [c["detail"] for c in h["evidence_for"]], "against": [c["detail"] for c in h["evidence_against"]]})
        root = hyp.select_root_cause(hypotheses)
        state["root_cause"] = root
        if not root:
            state["attempts"] = state.get("attempts", 0) + 1
            if state["attempts"] > 1:
                raise StepFailed("Root cause inconclusive after gathering more evidence: needs a human")
            emit(db, run_id, "self_correction", "No hypothesis is clearly ahead; gathering evidence once more",
                 "validate_hypotheses")
            return state
        state["past_incidents"] = hyp.assess_past_incidents(state, root, hypotheses)
        opinion = reasoning.second_opinion(db, run_id, "validate_hypotheses", hypotheses, state["evidence"], root["hypothesis_id"])
        state["second_opinion"] = opinion
        if opinion.get("agrees") is False:
            emit(db, run_id, "llm_disagreement",
                 f"The model's second opinion names {opinion['root_cause_id']}, but the rules chose {root['hypothesis_id']}. "
                 f"The rules decide; the approver is warned. Model's reasoning: {opinion['reasoning']}", "validate_hypotheses", opinion)
        elif opinion.get("agrees"):
            emit(db, run_id, "second_opinion", f"Second opinion ({opinion['source']}) agrees with {root['hypothesis_id']}: "
                 f"{opinion['reasoning']}", "validate_hypotheses", opinion)
        emit(db, run_id, "root_cause_selected",
             f"Root cause: {root['hypothesis_id']} {root['statement']} (confidence {root['confidence']})",
             "validate_hypotheses", root)
        for p in state["past_incidents"]:
            emit(db, run_id, "past_incident", f"{p['doc_id']} {p['relevance']}: {p['reason']}", "validate_hypotheses", p)
        return state

        return state

    def reconcile_step(db: Session, user: User, state: AgentState) -> AgentState:
        def call(tool: str, arguments: dict) -> dict:
            return _call(db, user, run_id, "reconcile", tool, arguments)

        try:
            rec = recon.reconcile(state["symptom"]["onset"], call)
        except recon.ReconciliationError as exc:
            raise StepFailed(f"Reconciliation failed its own check: {exc}")
        state["reconciliation"] = rec
        c, a = rec["counts"], rec["amounts_inr"]
        emit(db, run_id, "reconciliation_completed",
             f"{rec['examined']} payments examined: {c['REPLAY']} to replay, {c['REFUND']} to refund "
             f"(INR {a['REFUND']}), {c['ALREADY_HEALED']} already healed, {c['ALREADY_REFUNDED']} already refunded, "
             f"{c['NOT_AFFECTED']} not affected, {c['MANUAL_REVIEW']} for manual review",
             "reconcile", {k: rec[k] for k in ("examined", "counts", "amounts_inr", "needs_recovery", "duplicates_flagged")})
        return state

    def plan_step(db: Session, user: User, state: AgentState) -> AgentState:
        make_plan(db, user, run_id, state)
        return state

    graph = StateGraph(AgentState)
    graph.add_node("triage", with_session("triage", triage))
    graph.add_node("recall", with_session("recall", recall))
    graph.add_node("gather_evidence", with_session("gather_evidence", gather_evidence))
    graph.add_node("retrieve_knowledge", with_session("retrieve_knowledge", retrieve_knowledge))
    graph.add_node("validate_hypotheses", with_session("validate_hypotheses", validate_hypotheses))
    graph.add_node("reconcile", with_session("reconcile", reconcile_step))
    graph.add_node("plan", with_session("plan", plan_step))
    graph.add_edge(START, "triage")
    graph.add_edge("triage", "recall")
    graph.add_edge("recall", "gather_evidence")
    graph.add_edge("gather_evidence", "retrieve_knowledge")
    graph.add_edge("retrieve_knowledge", "validate_hypotheses")
    # With no clear answer the agent goes back to gather evidence once; a second miss stops the run.
    graph.add_conditional_edges("validate_hypotheses", lambda s: "reconcile" if s.get("root_cause") else "gather_evidence")
    graph.add_edge("reconcile", "plan")
    graph.add_edge("plan", END)
    return graph.compile()


def execute_run(run_id: str) -> None:
    """Runs the whole graph. Any failure is recorded on the run instead of crashing silently."""
    with SessionLocal() as db:
        run = db.get(IncidentRun, run_id)
        user_id, alert = run.started_by_id, run.alert
        emit(db, run_id, "run_started", f"Investigation started: {alert}")
    try:
        final: Any = build_graph(run_id, user_id).invoke({"alert": alert})
    except Exception as exc:
        with SessionLocal() as db:
            run = db.get(IncidentRun, run_id)
            message = exc.args[0] if isinstance(exc, StepFailed) else f"{type(exc).__name__}: {exc}"
            save_state(db, run, run.state, status=RunStatus.FAILED, error=message)
            emit(db, run_id, "run_failed", f"Investigation failed at step {run.current_step}: {message}", run.current_step)
        return
    with SessionLocal() as db:
        run = db.get(IncidentRun, run_id)
        plan = final.get("plan")
        if plan and plan["status"] == "PENDING":
            save_state(db, run, dict(final), status=RunStatus.WAITING_APPROVAL)
            emit(db, run_id, "awaiting_approval", "The plan is ready. Nothing will change until a human approves it",
                 "plan", {"plan_hash": plan["hash"], "version": plan["version"]})
            return
        save_state(db, run, dict(final), status=RunStatus.COMPLETED)
        emit(db, run_id, "run_completed", "Run finished")
