"""Reconciliation: puts every payment in the incident window in exactly one bucket, with a reason code.

Deliberately plain code. The money decisions never depend on a model's judgment.
"""
from collections import Counter
from decimal import Decimal
from typing import Callable

BUCKETS = ["REPLAY", "REFUND", "ALREADY_HEALED", "ALREADY_REFUNDED", "HEALTHY", "NOT_AFFECTED", "MANUAL_REVIEW"]
NEEDS_RECOVERY = ("REPLAY", "REFUND")
PAGE = 200

Call = Callable[[str, dict], dict]


class ReconciliationError(Exception):
    """The buckets do not add up; no plan may be built from these numbers."""


def classify(payment: dict, order: dict | None, events: list[dict]) -> dict:
    status = payment["status"]
    replayable = [e for e in events if e["status"] == "DEAD_LETTERED" and e["payload"] is not None]
    item = {"payment_id": payment["payment_id"], "amount": payment["amount"], "created_at": payment["created_at"],
            "status": status, "order_id": order["order_id"] if order else None,
            "event_ids": [e["event_id"] for e in events], "duplicate_events": max(len(replayable) - 1, 0),
            "replay_event_id": replayable[0]["event_id"] if replayable else None}

    def result(bucket: str, reason: str) -> dict:
        return {**item, "bucket": bucket, "reason_code": reason}

    if status in ("FAILED", "PENDING"):
        return result("NOT_AFFECTED", "PAYMENT_NOT_CAPTURED")
    if status == "REFUNDED":
        return result("MANUAL_REVIEW", "REFUNDED_BUT_ORDER_EXISTS") if order else result("ALREADY_REFUNDED", "REFUNDED_BY_SUPPORT")
    if order:
        if order["source"] == "EVENT":
            return result("HEALTHY", "ORDER_CREATED_NORMALLY")
        code = "ORDER_CREATED_BY_RETRY_JOB" if order["source"] == "RETRY_JOB" else "ORDER_CREATED_BY_RECOVERY"
        return result("ALREADY_HEALED", code)
    if replayable:
        return result("REPLAY", "NO_ORDER_PAYLOAD_PARKED")
    if any(e["status"] == "EXPIRED" for e in events):
        return result("REFUND", "NO_ORDER_PAYLOAD_EXPIRED")
    if any(e["status"] == "CONSUMED" for e in events):
        return result("MANUAL_REVIEW", "EVENT_CONSUMED_BUT_NO_ORDER")
    return result("MANUAL_REVIEW", "NO_ORDER_NO_USABLE_EVENT")


def summarize(items: list[dict], window_start: str) -> dict:
    ids = [i["payment_id"] for i in items]
    if len(ids) != len(set(ids)):
        raise ReconciliationError("a payment appears more than once in the reconciliation")
    counts = Counter(i["bucket"] for i in items)
    if sum(counts.values()) != len(items) or set(counts) - set(BUCKETS):
        raise ReconciliationError("the buckets do not add up to the payments examined")
    amounts = {b: Decimal(0) for b in BUCKETS}
    for i in items:
        amounts[i["bucket"]] += Decimal(i["amount"])
    return {
        "window_start": window_start,
        "examined": len(items),
        "counts": {b: counts.get(b, 0) for b in BUCKETS},
        "amounts_inr": {b: f"{amounts[b]:.2f}" for b in BUCKETS},
        "needs_recovery": sum(counts.get(b, 0) for b in NEEDS_RECOVERY),
        "duplicates_flagged": sum(1 for i in items if i["duplicate_events"]),
        "items": items,
    }


def _pages(call: Call, tool: str, arguments: dict) -> list[dict]:
    items, offset = [], 0
    while True:
        out = call(tool, {**arguments, "limit": PAGE, "offset": offset})["result"]
        items += out["items"]
        offset += PAGE
        if offset >= out["total"]:
            return items


def reconcile(window_start: str, call: Call) -> dict:
    payments = _pages(call, "get_payments", {"from": window_start})
    ids = [p["payment_id"] for p in payments]
    orders: dict[str, dict] = {}
    events: dict[str, list[dict]] = {}
    for start in range(0, len(ids), PAGE):
        batch = ids[start:start + PAGE]
        for o in _pages(call, "get_orders", {"payment_ids": batch}):
            orders[o["payment_id"]] = o
        for e in _pages(call, "get_events", {"payment_ids": batch}):
            events.setdefault(e["payment_id"], []).append(e)
    items = [classify(p, orders.get(p["payment_id"]), events.get(p["payment_id"], [])) for p in payments]
    return summarize(items, window_start)
