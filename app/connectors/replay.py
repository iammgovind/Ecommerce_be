from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.connectors import faults
from app.connectors.base import Tool, ToolExecutionError
from app.connectors.context import current_user
from app.db.models import (
    Event,
    EventStatus,
    IdempotencyKey,
    Order,
    OrderSource,
    OrderStatus,
    Payment,
    PaymentStatus,
    utcnow,
)

PAYLOAD_CHECK = "payload_valid_for_order_service"
REQUIRED_FIELDS = ("payment_id", "cart_id", "amount", "currency")


class Check(BaseModel):
    name: str
    passed: bool
    detail: str | None = None


class OrderRef(BaseModel):
    order_id: str
    amount: str
    currency: str
    source: str


class ReplayResult(BaseModel):
    dry_run: bool
    outcome: Literal["WOULD_CREATE_ORDER", "WOULD_BE_REJECTED", "WOULD_BE_REFUSED", "ORDER_CREATED", "ALREADY_DONE"]
    event_id: str
    payment_id: str
    idempotency_key: str
    checks: list[Check] = []
    order: OrderRef | None = None
    acknowledged_duplicates: list[str] = []


def _transformed(payload: dict | None, transform: str) -> dict | None:
    if payload is None:
        return None
    result = dict(payload)
    if transform == "cartId_to_cart_id" and "cartId" in result:
        result["cart_id"] = result.pop("cartId")
    return result


def _checks(db: Session, event: Event, payment: Payment, transform: str) -> list[Check]:
    checks = []

    if event.status == EventStatus.DEAD_LETTERED:
        checks.append(Check(name="event_is_dead_lettered", passed=True))
    elif event.status == EventStatus.EXPIRED:
        checks.append(Check(
            name="event_is_dead_lettered", passed=False,
            detail=f"event {event.event_id} is EXPIRED: its payload was purged, replay is impossible. "
                   "Use refund_payment instead",
        ))
    else:
        checks.append(Check(name="event_is_dead_lettered", passed=False,
                            detail=f"event {event.event_id} is {event.status.value}: already processed"))

    checks.append(Check(
        name="payment_is_captured", passed=payment.status == PaymentStatus.CAPTURED,
        detail=None if payment.status == PaymentStatus.CAPTURED else f"payment is {payment.status.value}",
    ))

    existing = db.scalar(select(Order).where(Order.payment_id == payment.payment_id))
    checks.append(Check(
        name="no_existing_order", passed=existing is None,
        detail=None if not existing else f"order {existing.order_id} already exists (source {existing.source.value})",
    ))

    payload = _transformed(event.payload, transform)
    if payload is None:
        checks.append(Check(name=PAYLOAD_CHECK, passed=False, detail="event has no payload"))
    else:
        missing = [f for f in REQUIRED_FIELDS if f not in payload]
        detail = None
        if missing:
            detail = f"missing required field {', '.join(missing)}"
            if "cart_id" in missing and "cartId" in payload:
                detail += "; payload uses cartId (schema 2.0). Try transform 'cartId_to_cart_id'"
        checks.append(Check(name=PAYLOAD_CHECK, passed=not missing, detail=detail))
    return checks


def _next_order_id(db: Session) -> str:
    last = db.scalar(select(func.max(Order.order_id)))
    return f"ORD-{int(last.split('-')[1]) + 1}"


def replay_event(db: Session, *, event_id: str, transform: str, dry_run: bool) -> ReplayResult:
    event = db.get(Event, event_id)
    if not event:
        raise ToolExecutionError(f"Event {event_id} not found", 404)
    payment = db.get(Payment, event.payment_id)
    key = f"replay:{event.payment_id}"
    base = dict(dry_run=dry_run, event_id=event_id, payment_id=event.payment_id, idempotency_key=key)

    stored = db.get(IdempotencyKey, key)
    if stored:
        return ReplayResult(**base, outcome="ALREADY_DONE", order=OrderRef(**stored.result["order"]))

    checks = _checks(db, event, payment, transform)
    failed = [c for c in checks if not c.passed]
    blocking = [c for c in failed if c.name != PAYLOAD_CHECK]

    if dry_run:
        outcome = "WOULD_BE_REFUSED" if blocking else "WOULD_BE_REJECTED" if failed else "WOULD_CREATE_ORDER"
        return ReplayResult(**base, outcome=outcome, checks=checks)

    if failed:
        reasons = "; ".join(c.detail for c in (blocking or failed) if c.detail)
        raise ToolExecutionError(f"Replay of {event_id} refused: {reasons}", 409 if blocking else 422)

    payload = _transformed(event.payload, transform)
    faults.check_replay(event_id)
    now = utcnow()
    order = Order(
        order_id=_next_order_id(db),
        payment_id=payment.payment_id,
        cart_id=payload["cart_id"],
        customer_email=payment.customer_email,
        total_amount=payment.amount,
        currency=payment.currency,
        status=OrderStatus.CONFIRMED,
        source=OrderSource.AGENT_RECOVERY,
        created_at=now,
    )
    db.add(order)

    event.status, event.processed_at, event.last_error = EventStatus.CONSUMED, now, None
    event.attempts += 1
    duplicates = list(db.scalars(select(Event).where(
        Event.payment_id == payment.payment_id, Event.event_id != event_id, Event.status == EventStatus.DEAD_LETTERED)))
    for twin in duplicates:
        twin.status, twin.processed_at, twin.last_error = EventStatus.CONSUMED, now, "duplicate acknowledged"
        twin.attempts += 1

    ref = OrderRef(order_id=order.order_id, amount=str(payment.amount), currency=payment.currency,
                   source=OrderSource.AGENT_RECOVERY.value)
    user = current_user.get()
    db.add(IdempotencyKey(
        key=key, action="replay_event", target=payment.payment_id,
        request={"event_id": event_id, "transform": transform},
        result={"order": ref.model_dump(), "event_id": event_id, "acknowledged_duplicates": [t.event_id for t in duplicates]},
        caller_email=user.email if user else None,
    ))
    return ReplayResult(**base, outcome="ORDER_CREATED", checks=checks, order=ref,
                        acknowledged_duplicates=[t.event_id for t in duplicates])


class ReplayEventInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    event_id: str = Field(description="The parked event to replay, e.g. EVT-000705")
    transform: Literal["none", "cartId_to_cart_id"] = Field(
        "none", description="Fix applied to the payload before delivery. Use cartId_to_cart_id for schema 2.0 events"
    )
    dry_run: bool = Field(True, description="true (default) only checks and reports; false really replays")


REPLAY_EVENT = Tool(
    name="replay_event",
    description="Replay one parked (DEAD_LETTERED) payments.captured event so the order service creates the missing "
    "order. Safe by default: dry_run is true and changes nothing, and reports which checks would fail. "
    "Idempotent per payment: replaying again, or replaying a duplicate event of the same payment, creates no second "
    "order. Schema 2.0 events need transform 'cartId_to_cart_id', otherwise the order service rejects them. "
    "EXPIRED events cannot be replayed; use refund_payment.",
    kind="write",
    input_model=ReplayEventInput,
    handler=lambda db, a: replay_event(db, event_id=a.event_id, transform=a.transform, dry_run=a.dry_run),
    summarize=lambda r: f"{r['outcome']} {r['payment_id']}" + (" (dry run)" if r["dry_run"] else ""),
)
