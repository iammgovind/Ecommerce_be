"""The remediation plan: built from the reconciliation numbers only, in code, with templated wording."""
import hashlib
import json
import re
from decimal import Decimal

from app.rag.store import load_chunks

MAX_PAYMENTS = 98
NEEDS_RECOVERY = ("REPLAY", "REFUND")
MAX_AMOUNT = Decimal("560000.00")
CANARY = 1
REPLAY_BATCH = 25
REFUND_BATCH = 4
REFUND_REASON = "order not recoverable: event payload expired"

NOT_TOUCHED_REASONS = {
    "ALREADY_HEALED": "the retry job already created their order",
    "ALREADY_REFUNDED": "customer support already refunded them",
    "NOT_AFFECTED": "failed or pending payments: the customer was never charged",
    "HEALTHY": "their order was created normally",
}


class PlanError(Exception):
    pass


def transform_from_hint(detail: str | None) -> str | None:
    """Reads the fix a failed dry run suggests, e.g. "Try transform 'cartId_to_cart_id'"."""
    match = re.search(r"transform '([A-Za-z_]+)'", detail or "")
    return match.group(1) if match else None


def _cite(doc_id: str, section: str) -> dict:
    for c in load_chunks():
        if c["doc_id"] == doc_id and c["section"] == section:
            return {"doc_id": doc_id, "section": section, "source": c["source"]}
    raise PlanError(f"citation {doc_id} / {section} does not exist in the knowledge base")


def _batches(items: list, size: int) -> list[list]:
    return [items[i:i + size] for i in range(0, len(items), size)]


def _money(items: list[dict]) -> str:
    return f"{sum((Decimal(i['amount']) for i in items), Decimal(0)):.2f}"


def content_hash(plan: dict) -> str:
    body = {k: v for k, v in plan.items() if k not in ("hash", "status")}
    return hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()


def select_actions(rec: dict, exclusions: dict | None) -> tuple[list[dict], list[dict], list[dict]]:
    """Returns (replay, refund, excluded) after removing anything the approver excluded."""
    ex = exclusions or {}
    ids, buckets = set(ex.get("payment_ids", [])), set(ex.get("buckets", []))
    replay, refund, excluded = [], [], []
    for i in rec["items"]:
        if i["bucket"] not in NEEDS_RECOVERY:
            continue
        if i["payment_id"] in ids or i["bucket"] in buckets:
            excluded.append(i)
        elif i["bucket"] == "REPLAY":
            replay.append(i)
        else:
            refund.append(i)
    return replay, refund, excluded


def build_plan(run_id: str, state: dict, transform: str, canary: dict, version: int = 1,
               exclusions: dict | None = None) -> dict:
    rec = state["reconciliation"]
    ex = exclusions or {}
    replay_batch = ex.get("replay_batch_size") or REPLAY_BATCH
    refund_batch = ex.get("refund_batch_size") or REFUND_BATCH
    by_bucket = {b: [i for i in rec["items"] if i["bucket"] == b] for b in rec["counts"]}
    replay, refund, excluded = select_actions(rec, ex)
    if not replay and not refund:
        raise PlanError("nothing is left to do after the exclusions")
    total_amount = Decimal(_money(replay)) + Decimal(_money(refund))
    within = len(replay) + len(refund) <= MAX_PAYMENTS and total_amount <= MAX_AMOUNT
    if not within:
        raise PlanError(f"the plan would touch {len(replay) + len(refund)} payments and INR {total_amount:.2f}, above the "
                        f"limits of {MAX_PAYMENTS} payments and INR {MAX_AMOUNT:.2f}")
    duplicates = sum(i["duplicate_events"] for i in replay)

    steps, n = [], 0

    def step(title: str, tool: str, batches: list[dict]) -> None:
        nonlocal n
        n += 1
        steps.append({"step": n, "title": title, "tool": tool, "dry_run_first": True, "batches": batches})

    if replay:
        canary_item, rest = replay[:CANARY], replay[CANARY:]
        step(f"Canary: replay {len(canary_item)} event and verify the order exists", "replay_event",
             [{"payment_ids": [i["payment_id"] for i in canary_item], "arguments": [
                 {"event_id": i["replay_event_id"], "transform": transform, "dry_run": False} for i in canary_item]}])
        step(f"Replay the remaining {len(rest)} events in batches of {replay_batch}", "replay_event",
             [{"payment_ids": [i["payment_id"] for i in b], "arguments": [
                 {"event_id": i["replay_event_id"], "transform": transform, "dry_run": False} for i in b]}
              for b in _batches(rest, replay_batch)])
    if refund:
        step(f"Refund {len(refund)} customers whose event payload expired, in batches of {refund_batch}", "refund_payment",
             [{"payment_ids": [i["payment_id"] for i in b], "arguments": [
                 {"payment_id": i["payment_id"], "reason": REFUND_REASON, "dry_run": False} for i in b]}
              for b in _batches(refund, refund_batch)])
    if replay:
        step(f"Tell {len(replay)} customers their order is confirmed", "notify_customers",
             [{"payment_ids": [i["payment_id"] for i in b], "arguments": {"template": "ORDER_RECOVERED", "dry_run": False}}
              for b in _batches(replay, 200)])
    if refund:
        step(f"Tell {len(refund)} customers their refund is on its way", "notify_customers",
             [{"payment_ids": [i["payment_id"] for i in refund], "arguments": {"template": "REFUND_ISSUED", "dry_run": False}}])
    step("File and update the incident ticket", "create_incident_report",
         [{"payment_ids": [], "arguments": {"incident_key": f"{run_id}-{state['symptom']['onset'][:10]}", "severity": "SEV1"}}])

    risks = [
        {"risk": "A plain replay is rejected because the payload uses the new field name",
         "mitigation": f"every replay uses transform '{transform}', proven by the canary dry run",
         "citation": _cite("event-schema-mismatch", "Recover")},
        {"risk": "A customer could receive both an order and a refund",
         "mitigation": "payments are split by whether a replayable payload exists; the replay and refund tools refuse each other's payments",
         "citation": _cite("replay-vs-refund", "Decision rule")},
        {"risk": "Repeating a step could create duplicate orders",
         "mitigation": "each action is keyed per payment, so a repeat does nothing; duplicate events are acknowledged, not replayed",
         "citation": _cite("INC-2025-052", "What fixed it")},
        {"risk": "A retried refund could pay a customer twice",
         "mitigation": "refunds are keyed per payment and refuse payments already refunded or with an order",
         "citation": _cite("INC-2025-060", "What fixed it")},
        {"risk": "The wrong customers could be messaged",
         "mitigation": "messages go only to the payments listed here, checked individually, once per template",
         "citation": _cite("customer-communication", "Who does not")},
    ]

    plan = {
        "run_id": run_id, "version": version, "status": "PENDING",
        "root_cause": state["root_cause"]["statement"],
        "summary": f"Recover {len(replay) + len(refund)} customers who were charged but have no order "
                   f"(INR {total_amount:.2f}): replay {len(replay)} orders and refund {len(refund)} payments.",
        "totals": {"payments": len(replay) + len(refund), "amount_inr": f"{total_amount:.2f}",
                   "replay": {"payments": len(replay), "amount_inr": _money(replay)},
                   "refund": {"payments": len(refund), "amount_inr": _money(refund)},
                   "duplicate_events_acknowledged": duplicates},
        "limits": {"max_payments": MAX_PAYMENTS, "max_amount_inr": f"{MAX_AMOUNT:.2f}", "within_limits": within},
        "transform": transform,
        "steps": steps,
        "safeguards": ["every batch is dry-run first", "actions are idempotent per payment", "stop on the first failure",
                       "verify after each batch", "every action is written to the audit log"],
        "not_touched": [{"bucket": b, "payments": len(by_bucket[b]), "amount_inr": _money(by_bucket[b]), "reason": r}
                        for b, r in NOT_TOUCHED_REASONS.items() if by_bucket[b]]
                       + ([{"bucket": "EXCLUDED", "payments": len(excluded), "amount_inr": _money(excluded),
                            "reason": f"excluded by {ex.get('by', 'the approver')}",
                            "payment_ids": [i["payment_id"] for i in excluded]}] if excluded else []),
        "edits": {k: ex[k] for k in ("by", "note", "payment_ids", "buckets", "replay_batch_size", "refund_batch_size") if ex.get(k)},
        "manual_review": [i["payment_id"] for i in by_bucket["MANUAL_REVIEW"]],
        "risks": risks,
        "canary_dry_run": canary,
    }
    plan["hash"] = content_hash(plan)
    return plan
