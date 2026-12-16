"""Where the model meets the agent. Every answer is a proposal that is validated here; a bad or failed answer falls back
to the scripted behaviour, so a model problem never stops a run and never changes money."""
import json
import re
from typing import Callable

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.agent.events import emit
from app.config import settings
from app.connectors.registry import TOOLS
from app.db.models import RunEvent
from app.llm.gateway import LLMError, MockLLM, get_llm

READ_TOOLS = {n: t for n, t in TOOLS.items() if t.kind == "read"}
TOKEN = re.compile(r"[A-Z]{2,4}-\d+|\bH[1-5]\b|\d[\d,]*\.?\d*")


def _calls_used(db: Session, run_id: str) -> int:
    return db.scalar(select(func.count()).select_from(RunEvent).where(RunEvent.run_id == run_id, RunEvent.type == "llm_call")) or 0


def guarded(db: Session, run_id: str, step: str, label: str, ask: Callable, fallback: Callable):
    """Runs one model task. Returns (answer, used_model). Any failure or budget limit yields the fallback instead."""
    llm = get_llm()
    if not llm.is_real:
        return ask(llm), False
    if _calls_used(db, run_id) >= settings.llm_call_budget:
        emit(db, run_id, "llm_fallback", f"{label}: model call budget ({settings.llm_call_budget}) used up; using the scripted answer", step)
        return fallback(), False
    try:
        answer = ask(llm)
    except LLMError as exc:
        emit(db, run_id, "llm_fallback", f"{label}: the model could not be used ({exc}); using the scripted answer", step,
             {"reason": str(exc)})
        return fallback(), False
    meta = answer.get("_meta", {})
    emit(db, run_id, "llm_call", f"{label}: {meta.get('model')} answered in {meta.get('ms')} ms", step,
         {"provider": llm.name, "task": label, **meta})
    return answer, True


def tokens_in(text: str) -> set[str]:
    out = set()
    for t in TOKEN.findall(text.replace(",", "")):
        out.add(t.rstrip("."))
    return out


def ungrounded(text: str, facts: dict) -> list[str]:
    """Ids and numbers (two or more digits) in the model's text that the facts do not contain."""
    known = tokens_in(json.dumps(facts, default=str))
    return sorted(t for t in tokens_in(text) if t not in known and (not t[0].isdigit() or len(t.replace(".", "")) >= 2))


def narrate(db: Session, run_id: str, step: str, kind: str, facts: dict, template: str) -> str:
    """A model-written paragraph, kept only if every figure in it is grounded; otherwise the template."""
    answer, used = guarded(db, run_id, step, f"narrate {kind}", lambda llm: llm.narrate(kind, facts), lambda: {"text": None})
    text = answer.get("text")
    if not used or not isinstance(text, str) or not text.strip():
        return template
    bad = ungrounded(text, facts)
    if bad:
        emit(db, run_id, "llm_rejected", f"The model's {kind} summary was discarded: {', '.join(bad[:4])} are not in the facts; "
             "using the templated wording", step, {"kind": kind, "ungrounded": bad})
        return template
    return text.strip()


def second_opinion(db: Session, run_id: str, step: str, hypotheses: list[dict], evidence: list[dict], rule_choice: str | None) -> dict:
    ctx = {"hypotheses": [{"id": h["id"], "statement": h["statement"], "confidence": h["confidence"], "verdict": h["verdict"],
                           "for": [c["detail"] for c in h["evidence_for"]], "against": [c["detail"] for c in h["evidence_against"]]}
                          for h in hypotheses],
           "evidence": [e["finding"] for e in evidence]}
    answer, used = guarded(db, run_id, step, "second opinion", lambda llm: llm.second_opinion(ctx),
                           lambda: MockLLM().second_opinion(ctx))
    choice = answer.get("root_cause_id")
    valid = {h["id"] for h in hypotheses}
    if choice not in valid:
        emit(db, run_id, "llm_rejected", f"The model's second opinion named '{choice}', which is not one of the hypotheses; ignored", step)
        return {"source": "rejected", "agrees": None}
    reasoning = str(answer.get("reasoning", ""))[:600]
    bad = ungrounded(reasoning, ctx)
    if bad:
        reasoning = f"(reasoning withheld: {', '.join(bad[:3])} are not in the evidence)"
        emit(db, run_id, "llm_rejected", f"Part of the second opinion cited figures not in the evidence: {', '.join(bad[:4])}", step)
    concerns = [str(c)[:240] for c in (answer.get("concerns") or []) if isinstance(c, str)][:4]
    agrees = rule_choice is not None and choice == rule_choice
    return {"source": "gemini" if used else "mock", "root_cause_id": choice, "reasoning": reasoning, "concerns": concerns,
            "agrees": agrees, "rule_choice": rule_choice}


def investigate(db: Session, run_id: str, step: str, state: dict, call: Callable[[str, dict], dict]) -> list[dict]:
    """The model explores with read tools. It proposes a tool and arguments; code validates, runs and logs each one.
    `call(tool, args)` returns {"call_id", "result"} or raises on a failed tool call."""
    steps: list[dict] = []
    budget = settings.llm_max_investigation_steps
    catalogue = [{"name": n, "description": t.description, "arguments": t.input_model.model_json_schema().get("properties", {})}
                 for n, t in READ_TOOLS.items()]
    errors_in_a_row = 0
    while len(steps) < budget:
        ctx = {"alert": state["alert"], "symptom": state["symptom"]["summary"],
               "evidence": [e["finding"] for e in state["evidence"]], "steps": [
                   {k: s[k] for k in ("tool", "arguments", "result", "error") if s.get(k)} for s in steps],
               "tools": catalogue, "steps_left": budget - len(steps)}
        answer, used = guarded(db, run_id, step, "choose next tool", lambda llm: llm.next_action(ctx),
                               lambda: {"action": "done", "thought": "Falling back to the scripted evidence.", "summary": ""})
        if not used or answer.get("action") != "tool":
            if used:
                said = str(answer.get("summary") or answer.get("thought") or "enough evidence")[:300]
                emit(db, run_id, "llm_thought", f"Done exploring: {said}", step,
                     {"action": "done", "thought": str(answer.get("thought", ""))[:300]})
            return steps
        thought, name, args = str(answer.get("thought", ""))[:300], answer.get("tool"), answer.get("arguments") or {}
        if name not in READ_TOOLS or not isinstance(args, dict):
            kind = "a write tool" if name in TOOLS else "not a tool"
            emit(db, run_id, "llm_rejected", f"The model asked for '{name}' ({kind}); only read tools are allowed", step,
                 {"tool": name, "reason": kind})
            steps.append({"tool": str(name), "arguments": {}, "error": f"'{name}' is not an allowed read tool"})
            errors_in_a_row += 1
            if errors_in_a_row >= 2:
                return steps
            continue
        emit(db, run_id, "llm_thought", thought or f"Checking {name}", step, {"action": "tool", "tool": name, "arguments": args})
        try:
            out = call(name, args)
            errors_in_a_row = 0
            result = json.dumps(out["result"], default=str)
            steps.append({"tool": name, "arguments": args, "call_id": out["call_id"], "result": result[:700],
                          "summary": result[:200]})
        except Exception as exc:                               # the model sees the plain error and may correct itself
            steps.append({"tool": name, "arguments": args, "error": str(exc)[:300]})
            errors_in_a_row += 1
            if errors_in_a_row >= 2:
                return steps
    return steps
