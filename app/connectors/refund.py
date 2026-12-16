from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.connectors.base import Tool, ToolExecutionError
from app.connectors.context import current_user
from app.connectors.replay import Check
from app.db.models import Event, EventStatus, IdempotencyKey, Order, Payment, PaymentStatus, utcnow


class RefundRef(BaseModel):
    refund_id: str
    amount: str
    currency: str
    reason: str


class RefundResult(BaseModel):
    dry_run: bool
    outcome: Literal["WOULD_REFUND", "WOULD_BE_REFUSED", "REFUNDED", "ALREADY_DONE"]
    payment_id: str
    idempotency_key: str
    amount: str
    currency: str
    checks: list[Check] = []
    refund: RefundRef | None = None


def _checks(db: Session, payment: Payment) -> list[Check]:
    checks = []

    if payment.status == PaymentStatus.CAPTURED:
        checks.append(Check(name="payment_is_captured", passed=True))
    elif payment.status == PaymentStatus.REFUNDED:
        checks.append(Check(name="payment_is_captured", passed=False,
                            detail=f"payment already REFUNDED at {payment.refunded_at} (not by this agent)"))
    else:
        checks.append(Check(name="payment_is_captured", passed=False,
                            detail=f"payment is {payment.status.value}: the customer was never charged"))

    order = db.scalar(select(Order).where(Order.payment_id == payment.payment_id))
    checks.append(Check(
        name="no_existing_order", passed=order is None,
        detail=None if not order else f"order {order.order_id} already exists for this payment; "
                                      "refunding would give the customer both goods and money",
    ))

    events = list(db.scalars(select(Event).where(Event.payment_id == payment.payment_id).order_by(Event.event_id)))
    replayable = next((e for e in events if e.status == EventStatus.DEAD_LETTERED and e.payload is not None), None)
    if replayable and payment.status == PaymentStatus.CAPTURED:
        checks.append(Check(name="replay_not_possible", passed=False,
                            detail=f"event {replayable.event_id} is replayable; use replay_event instead of refunding"))
    else:
        note = f"event {events[0].event_id} is {events[0].status.value}: no payload to replay" if events else "no event found"
        checks.append(Check(name="replay_not_possible", passed=True, detail=note))
    return checks


def refund_payment(db: Session, *, payment_id: str, reason: str, dry_run: bool) -> RefundResult:
    payment = db.get(Payment, payment_id)
    if not payment:
        raise ToolExecutionError(f"Payment {payment_id} not found", 404)
    key = f"refund:{payment_id}"
    base = dict(dry_run=dry_run, payment_id=payment_id, idempotency_key=key,
                amount=str(payment.amount), currency=payment.currency)

    stored = db.get(IdempotencyKey, key)
    if stored:
        return RefundResult(**base, outcome="ALREADY_DONE", refund=RefundRef(**stored.result["refund"]))

    checks = _checks(db, payment)
    failed = [c for c in checks if not c.passed]

    if dry_run:
        return RefundResult(**base, outcome="WOULD_BE_REFUSED" if failed else "WOULD_REFUND", checks=checks)
    if failed:
        raise ToolExecutionError(f"Refund of {payment_id} refused: " + "; ".join(c.detail for c in failed if c.detail), 409)

    payment.status, payment.refunded_at = PaymentStatus.REFUNDED, utcnow()
    ref = RefundRef(refund_id=f"RFD-{payment_id.split('-')[1]}", amount=str(payment.amount),
                    currency=payment.currency, reason=reason)
    user = current_user.get()
    db.add(IdempotencyKey(
        key=key, action="refund_payment", target=payment_id,
        request={"payment_id": payment_id, "reason": reason},
        result={"refund": ref.model_dump()},
        caller_email=user.email if user else None,
    ))
    return RefundResult(**base, outcome="REFUNDED", checks=checks, refund=ref)


class RefundPaymentInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    payment_id: str = Field(description="The payment to refund, e.g. PAY-100710")
    reason: str = Field(min_length=3, max_length=200, description="Short reason for the audit trail")
    dry_run: bool = Field(True, description="true (default) only checks and reports; false really refunds")


REFUND_PAYMENT = Tool(
    name="refund_payment",
    description="Refund the full captured amount of one payment back to the customer. Irreversible, so it is safe by "
    "default: dry_run is true and changes nothing. Idempotent per payment: repeating it never refunds twice. "
    "Refused if the payment already has an order, is not captured, or can still be fixed with replay_event "
    "(replay is preferred). Use it for payments whose event payload expired.",
    kind="write",
    input_model=RefundPaymentInput,
    handler=lambda db, a: refund_payment(db, payment_id=a.payment_id, reason=a.reason, dry_run=a.dry_run),
    summarize=lambda r: f"{r['outcome']} {r['payment_id']}" + (" (dry run)" if r["dry_run"] else ""),
)
