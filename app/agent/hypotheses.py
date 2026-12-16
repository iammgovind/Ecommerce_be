"""Hypothesis generation, validation and root-cause selection. Scoring is rules-based, so every number is explainable."""
from datetime import datetime
from typing import Callable

from app.rag.store import load_chunks

SUPPORTED_AT = 0.7
REJECTED_AT = 0.4
MIN_GAP = 0.2

HYPOTHESES = {
    "H1": "The release changed the event format and the order service rejects the new events",
    "H2": "A database slowdown stopped orders from being created",
    "H3": "The payment gateway is misbehaving",
    "H4": "Events were lost (event bus outage)",
    "H5": "A timeout or retry bug cut orders off",
}

# Called as call(tool, arguments) -> {"call_id": int, "result": dict}
Call = Callable[[str, dict], dict]


def verdict(confidence: float) -> str:
    return "SUPPORTED" if confidence >= SUPPORTED_AT else "REJECTED" if confidence <= REJECTED_AT else "INCONCLUSIVE"


def finish(hid: str, checks: list[dict]) -> dict:
    """Confidence is the share of checks that support the hypothesis."""
    confidence = round(sum(c["supports"] for c in checks) / len(checks), 2)
    return {"id": hid, "statement": HYPOTHESES[hid], "confidence": confidence, "verdict": verdict(confidence),
            "evidence_for": [c for c in checks if c["supports"]], "evidence_against": [c for c in checks if not c["supports"]]}


def select_root_cause(hypotheses: list[dict]) -> dict | None:
    """The leader must clear the threshold and be clearly ahead of the runner-up; otherwise there is no answer."""
    ranked = sorted(hypotheses, key=lambda h: h["confidence"], reverse=True)
    top, runner_up = ranked[0], (ranked[1]["confidence"] if len(ranked) > 1 else 0)
    if top["confidence"] >= SUPPORTED_AT and top["confidence"] - runner_up >= MIN_GAP:
        return {"hypothesis_id": top["id"], "statement": top["statement"], "confidence": top["confidence"],
                "runner_up_confidence": runner_up}
    return None


def _check(name: str, supports: bool, detail: str, call_id: int | None) -> dict:
    return {"name": name, "supports": bool(supports), "detail": detail, "call_id": call_id}


def _evidence(state: dict, tool: str) -> dict:
    return next(e for e in state["evidence"] if e["tool"] == tool)


def validate_all(state: dict, call: Call, lead: str | None = None) -> list[dict]:
    """Tests all five hypotheses. A recalled lead is tested first, but gets exactly the same checks and scoring."""
    import json
    memo: dict[str, dict] = {}
    original_call = call

    def call_once(tool: str, args: dict) -> dict:
        key = tool + json.dumps(args, sort_keys=True)
        if key not in memo:
            memo[key] = original_call(tool, args)
        return memo[key]

    call = call_once
    onset = state["symptom"]["onset"]
    log = _evidence(state, "search_logs")
    first_error, total_errors = log["data"]["first_error"], log["data"]["total"]
    first_time = first_error["timestamp"]
    release = _evidence(state, "list_deployments")["data"]
    release_time, minutes_before = release["release"]["deployed_at"], release["minutes_before_error"]
    diff_ev = _evidence(state, "get_deployment_diff")
    diff = diff_ev["data"]["diff"]
    payments_total = _evidence(state, "get_payments")["data"]["total"]

    # H1: the release changed the event format
    def test_h1():
        rejects = call("search_logs", {"service": "order-service", "level": "ERROR", "q": "cart_id", "from": onset, "limit": 1})
        before = call("search_logs", {"service": "order-service", "level": "ERROR", "to": release_time, "limit": 1})
        schema_hit = any("cart_id" in s["change"] for s in diff["schema_changes"])
        return finish("H1", [
            _check("rejections_mention_the_field", rejects["result"]["total"] > 0,
                   f"{rejects['result']['total']} order-service errors mention cart_id", rejects["call_id"]),
            _check("no_such_errors_before_the_release", before["result"]["total"] == 0,
                   f"{before['result']['total']} order-service errors before {release_time}", before["call_id"]),
            _check("release_diff_explains_the_error", schema_hit and "cart_id" in first_error["message"],
                   "the diff renames cart_id" if schema_hit else "the diff has no matching schema change", diff_ev["call_id"]),
            _check("errors_began_soon_after_the_release", 0 <= minutes_before <= 30,
                   f"first error {minutes_before} minutes after the release", _evidence(state, "list_deployments")["call_id"]),
        ])

    # H2: database slowdown
    def test_h2():
        slow = call("search_logs", {"q": "Slow query", "level": "WARN", "limit": 1})
        timeouts = call("search_logs", {"q": "timeout", "level": "ERROR", "from": onset, "limit": 1})
        slow_total, slow_first = slow["result"]["total"], (slow["result"]["items"] or [{}])[0].get("timestamp")
        started_first = bool(slow_first) and datetime.fromisoformat(slow_first) <= datetime.fromisoformat(first_time)
        return finish("H2", [
            _check("slow_query_warnings_exist", slow_total > 0, f"{slow_total} slow-query warnings", slow["call_id"]),
            _check("slowdown_began_before_the_first_failure", started_first,
                   f"first slow query {slow_first}; first order failure {first_time}", slow["call_id"]),
            _check("failures_look_like_timeouts", timeouts["result"]["total"] > 0,
                   f"{timeouts['result']['total']} timeout errors since {onset}", timeouts["call_id"]),
        ])

    # H3: payment gateway
    def test_h3():
        gateway = call("search_logs", {"service": "payment-gateway", "level": "ERROR", "from": onset, "limit": 1})
        return finish("H3", [
            _check("gateway_logged_errors", gateway["result"]["total"] > 0,
                   f"{gateway['result']['total']} payment-gateway errors since {onset}", gateway["call_id"]),
            _check("charges_stopped_succeeding", payments_total == 0,
                   f"{payments_total} payments still captured since the first error", _evidence(state, "get_payments")["call_id"]),
        ])

    # H4: events lost
    def test_h4():
        events = call("get_events", {"from": first_time, "limit": 1})
        bus = call("search_logs", {"service": "event-bus", "level": "ERROR", "from": onset, "limit": 1})
        return finish("H4", [
            _check("events_are_missing", events["result"]["total"] < payments_total,
                   f"{events['result']['total']} events for {payments_total} captured payments", events["call_id"]),
            _check("event_bus_logged_errors", bus["result"]["total"] > 0,
                   f"{bus['result']['total']} event-bus errors since {onset}", bus["call_id"]),
        ])

    # H5: timeout or retry bug (the release did cut a timeout, so this one looks plausible at first)
    def test_h5():
        rejects = call("search_logs", {"service": "order-service", "level": "ERROR", "q": "cart_id", "from": onset, "limit": 1})
        timeouts = call("search_logs", {"q": "timeout", "level": "ERROR", "from": onset, "limit": 1})
        cut = next((c for c in diff["config_changes"] if "TIMEOUT" in c["key"]), None)
        reduced = bool(cut) and int(cut["new"].rstrip("s")) < int(cut["old"].rstrip("s"))
        all_rejections = rejects["result"]["total"] == total_errors
        return finish("H5", [
            _check("a_timeout_was_reduced", reduced,
                   f"{cut['key']} {cut['old']} -> {cut['new']}" if cut else "no timeout setting changed", diff_ev["call_id"]),
            _check("timeout_errors_in_the_logs", timeouts["result"]["total"] > 0,
                   f"{timeouts['result']['total']} timeout errors since {onset}", timeouts["call_id"]),
            _check("failures_are_not_all_format_rejections", not all_rejections,
                   f"{rejects['result']['total']} of {total_errors} errors are cart_id rejections", rejects["call_id"]),
        ])

    tests = {"H1": test_h1, "H2": test_h2, "H3": test_h3, "H4": test_h4, "H5": test_h5}
    order = ([lead] if lead in tests else []) + [h for h in tests if h != lead]
    results = []
    for hid in order:
        result = tests[hid]()
        if hid == lead:
            result["recalled"] = True
        results.append(result)
    return results


def assess_past_incidents(state: dict, root_cause: dict, hypotheses: list[dict]) -> list[dict]:
    """Checks each retrieved past incident against the conclusion instead of copying it."""
    texts: dict[str, str] = {}
    for c in load_chunks():
        texts[c["doc_id"]] = texts.get(c["doc_id"], "") + " " + c["text"].lower()
    verdicts = {h["id"]: h["verdict"] for h in hypotheses}
    seen, out = set(), []
    for query in state.get("knowledge", []):
        for hit in query["hits"]:
            doc = hit["doc_id"]
            if hit["doc_type"] != "incident" or doc in seen:
                continue
            seen.add(doc)
            text = texts.get(doc, "")
            if "database" in text or "connection pool" in text:
                cause, applies = "H2", root_cause["hypothesis_id"] == "H2"
            elif "schema" in text or "renamed" in text:
                cause, applies = "H1", root_cause["hypothesis_id"] == "H1"
            else:
                out.append({"doc_id": doc, "relevance": "RELATED_PRACTICE", "reason": "a different cause, but its lesson "
                            "applies to how recovery is done (idempotency, approvals, careful messaging)"})
                continue
            reason = (f"same cause as this run ({HYPOTHESES[cause].lower()})" if applies else
                      f"its cause was different ({HYPOTHESES[cause].lower()}); this run {verdicts[cause].lower()} that hypothesis")
            out.append({"doc_id": doc, "relevance": "MATCH" if applies else "NOT_APPLICABLE", "reason": reason})
    return out
