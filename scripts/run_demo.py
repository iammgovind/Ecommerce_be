"""Plays the whole incident through the public API, the way the React app would, and prints each moment.

    python -m scripts.run_demo                      # the full story against http://localhost:8000
    python -m scripts.run_demo --inject-failure     # also show self-correction during execution
    python -m scripts.run_demo --scenario edit      # the approver holds back the refunds
    python -m scripts.run_demo --scenario reject    # the approver says no; nothing changes
    python -m scripts.run_demo --pause              # wait for Enter between moments, so you can talk
"""
import argparse
import json
import sys

import httpx

ALERT = "Customers report payment deducted but no order since 9:15"
SHOWN = {"finding", "memory_recalled", "memory_empty", "hypothesis_tested", "root_cause_selected", "reconciliation_completed",
         "self_correction", "plan_ready", "plan_approved", "plan_edited", "plan_rejected", "batch_verified", "action_failed",
         "execution_completed", "execution_stopped", "report_ready", "lesson_saved", "llm_thought", "llm_fallback", "llm_rejected",
         "llm_disagreement", "second_opinion"}


class DemoError(Exception):
    pass


def run_demo(client: httpx.Client, say=print, scenario: str = "full", inject_failure: bool = False,
             fresh_memory: bool = False, live: bool = True, pause=None, admin=("admin@example.com", "Admin12345"),
             operator=("operator@example.com", "Operator12345")) -> dict:
    result: dict = {"scenario": scenario}

    def moment(title: str) -> None:
        say("")
        say(f"== {title}")
        if pause:
            pause()

    def login(email_password) -> dict:
        r = client.post("/auth/login", json={"email": email_password[0], "password": email_password[1]})
        if r.status_code != 200:
            raise DemoError(f"Could not log in as {email_password[0]}: {r.status_code} {r.text}")
        return {"Authorization": f"Bearer {r.json()['access_token']}"}

    def call(method: str, path: str, headers: dict, expect: int | tuple = 200, **kw):
        r = client.request(method, path, headers=headers, **kw)
        ok = r.status_code in (expect if isinstance(expect, tuple) else (expect,))
        if not ok:
            raise DemoError(f"{method} {path} returned {r.status_code}, expected {expect}: {r.text[:300]}")
        return r

    def show(event: dict) -> None:
        if event["type"] in SHOWN:
            say(f"   [{event['type']}] {event['message'][:170]}")

    cursor = {"after": 0}

    def watch(run_id: str, until: set[str], headers: dict) -> None:
        """Follows the run's live stream (or replays it) and prints the important events, resuming after the last one seen."""
        params = {"follow": "true" if live else "false", "after": cursor["after"]}
        with client.stream("GET", f"/incidents/{run_id}/stream", params=params, headers=headers, timeout=None) as r:
            if r.status_code != 200:
                raise DemoError(f"The stream returned {r.status_code}")
            block: list[str] = []
            for line in r.iter_lines():
                if line:
                    block.append(line)
                    continue
                msg = dict(l.split(": ", 1) for l in block if ": " in l and not l.startswith(":"))
                block = []
                if "data" in msg and msg.get("event") != "run_state":
                    event = json.loads(msg["data"])
                    cursor["after"] = max(cursor["after"], event["id"])
                    show(event)
                    if event["type"] in until:
                        return

    admin_h, operator_h = login(admin), login(operator)

    moment("1. Reset the demo data")
    body = {"confirm": True, "clear_memory": fresh_memory}
    reset = call("POST", "/demo/reset", admin_h, json=body).json()
    say(f"   Data reset: {reset['seeded']['payments']} payments, {reset['seeded']['orders']} orders, "
        f"{reset['seeded']['events']} events. Memory {'cleared' if fresh_memory else 'kept'}.")
    if inject_failure:
        armed = call("POST", "/demo/inject-failure", admin_h, json={"fault": "replay_rejected", "at_call": 13}).json()["armed"]
        say(f"   Fault armed: replay number {armed['at_call']} will be rejected, as if the schema changed again.")

    moment("2. The symptom on the dashboard")
    s = call("GET", "/summary", operator_h).json()
    gap = [p for p in s["series"] if p["payments_captured"] > 0 and p["orders_created"] == 0][:1]
    say(f"   Latest release: {s['latest_deployment']['service']} {s['latest_deployment']['version']} at {s['latest_deployment']['deployed_at']}")
    if gap:
        say(f"   From {gap[0]['bucket_start']}: {gap[0]['payments_captured']} payments captured, {gap[0]['orders_created']} orders created.")

    moment("3. The agent investigates (live)")
    run = call("POST", "/incidents/start", operator_h, expect=202, json={"alert": ALERT}).json()
    run_id = run["run_id"]
    say(f"   Started {run_id}: \"{ALERT}\"")
    watch(run_id, {"awaiting_approval", "run_failed"}, operator_h)
    state = call("GET", f"/incidents/{run_id}", operator_h).json()
    if state["status"] != "WAITING_APPROVAL":
        raise DemoError(f"The run is {state['status']}: {state['error']}")
    result["run_id"] = run_id

    moment("4. The remediation plan")
    plan = call("GET", f"/incidents/{run_id}/plan", operator_h).json()
    say(f"   {plan['summary']}")
    for step in plan["steps"]:
        say(f"   Step {step['step']}: {step['title']}")
    canary = plan["canary_dry_run"]["replay"]
    say(f"   Canary dry run: first attempt {canary['first_attempt']}, so the agent chose transform '{canary['transform']}'; now {canary['outcome']}.")
    say(f"   Nothing has changed yet: the run is {state['status']}.")

    moment("5. The human decision")
    refused = call("POST", f"/incidents/{run_id}/approve", operator_h, expect=403, json={"plan_hash": plan["hash"]})
    say(f"   The operator who started the run tries to approve it: refused ({refused.json()['detail']}).")
    if scenario == "reject":
        call("POST", f"/incidents/{run_id}/reject", admin_h, json={"plan_hash": plan["hash"], "reason": "Refund amounts need finance review"})
        say("   The admin rejects the plan with a reason. The run ends, nothing was changed.")
        result["outcome"] = "rejected"
        result["evaluation"] = _scoreboard(call, admin_h, say, run_id)
        return result
    if scenario == "edit":
        plan = call("POST", f"/incidents/{run_id}/edit", admin_h, json={
            "plan_hash": plan["hash"], "exclude_buckets": ["REFUND"], "replay_batch_size": 10, "note": "Hold the refunds for finance"}).json()
        say(f"   The admin edits the plan: refunds held, batches of 10. Version {plan['version']}: {plan['summary']}")
        say("   An edit is not an approval: the new version needs a fresh decision.")
    approved = call("POST", f"/incidents/{run_id}/approve", admin_h, json={"plan_hash": plan["hash"], "comment": "Reviewed the canary dry runs"}).json()
    say(f"   The admin approves plan version {approved['version']} (hash {approved['hash'][:12]}...).")

    moment("6. Execution, batch by batch (live)")
    call("POST", f"/incidents/{run_id}/execute", operator_h, expect=202)
    watch(run_id, {"execution_completed", "execution_stopped"}, operator_h)
    ex = call("GET", f"/incidents/{run_id}/execution", operator_h).json()
    say(f"   Execution {ex['status']}: {ex['totals']['actions']} actions. Final check matched: {ex.get('verification', {}).get('matches')}.")
    if ex["status"] != "EXECUTED":
        raise DemoError(f"Execution ended as {ex['status']}: {ex.get('stopped_reason')}")

    moment("7. Prove idempotency")
    before = call("GET", "/orders", operator_h, params={"limit": 1}).json()["total"]
    again = call("POST", f"/incidents/{run_id}/execute", operator_h, expect=409)
    say(f"   Pressing execute again: refused ({again.json()['detail'][:100]}).")
    first_event = next((a["event_id"] for s_ in plan["steps"] if s_["tool"] == "replay_event" for b in s_["batches"] for a in b["arguments"]), None)
    if first_event:
        r = call("POST", "/tools/call", operator_h, json={"tool": "replay_event", "arguments": {
            "event_id": first_event, "transform": plan["transform"], "dry_run": False}}).json()["result"]
        say(f"   Replaying {first_event} a second time: {r['outcome']}.")
    after = call("GET", "/orders", operator_h, params={"limit": 1}).json()["total"]
    say(f"   Orders before {before}, after {after}: {'nothing changed' if before == after else 'CHANGED!'}")
    if before != after:
        raise DemoError("A repeated action changed the data")

    moment("8. Close the incident")
    report = call("POST", f"/incidents/{run_id}/finalize", operator_h).json()
    say(f"   {report['headline']}")
    say(f"   Ticket {report['recovery']['ticket']['incident_ref']} is {report['recovery']['ticket']['status']}.")
    say(f"   Memory: {report['memory']['note']}")
    for rec in report["recommendations"]:
        say(f"   [{rec['priority']}] {rec['title']}  (cites {', '.join(c['doc_id'] for c in rec['citations'])})")
    result.update(outcome="recovered", headline=report["headline"])

    result["evaluation"] = _scoreboard(call, admin_h, say, run_id)
    return result


def _scoreboard(call, admin_h, say, run_id: str) -> dict:
    say("")
    say("== 9. Scoreboard")
    ev = call("GET", "/evaluation/run", admin_h, params={"run_id": run_id}).json()
    for c in ev["checks"]:
        mark = {"PASS": "PASS", "FAIL": "FAIL", "SKIP": "skip"}[c["status"]]
        say(f"   [{mark}] {c['name']}" + (f"  ({c['detail']})" if c["status"] == "SKIP" and c["detail"] else ""))
    say(f"   {ev['passed']} passed, {ev['failed']} failed, {ev['skipped']} skipped.")
    return ev


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--base-url", default="http://localhost:8000")
    p.add_argument("--scenario", choices=["full", "edit", "reject"], default="full")
    p.add_argument("--inject-failure", action="store_true")
    p.add_argument("--fresh-memory", action="store_true", help="forget earlier lessons first")
    p.add_argument("--pause", action="store_true", help="wait for Enter between moments")
    p.add_argument("--no-live", action="store_true", help="replay events instead of following the live stream")
    args = p.parse_args(argv)
    try:
        with httpx.Client(base_url=args.base_url, timeout=120) as client:
            outcome = run_demo(client, scenario=args.scenario, inject_failure=args.inject_failure, fresh_memory=args.fresh_memory,
                               live=not args.no_live, pause=(lambda: input("   (press Enter) ")) if args.pause else None)
    except (DemoError, httpx.HTTPError) as exc:
        print(f"\nThe demo stopped: {exc}", file=sys.stderr)
        return 2
    return 0 if outcome["evaluation"]["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
