from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.connectors.base import Tool, ToolExecutionError
from app.connectors.context import current_user
from app.db.models import (
    IdempotencyKey,
    IncidentReport,
    Notification,
    NotificationTemplate,
    Order,
    OrderSource,
    Payment,
    PaymentStatus,
    utcnow,
)

OUTCOMES = ["SENT", "WOULD_SEND", "ALREADY_SENT", "SKIPPED"]


class NotifyItem(BaseModel):
    payment_id: str
    outcome: Literal["WOULD_SEND", "SENT", "ALREADY_SENT", "SKIPPED"]
    customer_email: str | None = None
    subject: str | None = None
    body: str | None = None
    notification_id: str | None = None
    reason: str | None = None


class NotifyResult(BaseModel):
    dry_run: bool
    template: str
    incident_ref: str | None = None
    counts: dict[str, int]
    items: list[NotifyItem]


def _render(template: str, payment: Payment, reference: str) -> tuple[str, str]:
    amount = f"INR {payment.amount:,.2f}"
    if template == NotificationTemplate.ORDER_RECOVERED.value:
        return (
            f"Your order {reference} is confirmed",
            f"Hi, we're sorry for the delay. A technical problem stopped your order from being created after you "
            f"paid {amount}. It has now been fixed and your order {reference} is confirmed. "
            "No action is needed from you.",
        )
    return (
        f"Your refund {reference} is on its way",
        f"Hi, we're sorry. A technical problem stopped your order from being created after you paid {amount}, "
        f"so we have refunded the full amount (reference {reference}). It should reach your original payment "
        "method in 3 to 5 business days.",
    )


def _eligibility(db: Session, payment: Payment, template: str) -> tuple[str | None, str | None]:
    """Returns (reference to quote in the message, reason to skip)."""
    if template == NotificationTemplate.ORDER_RECOVERED.value:
        order = db.scalar(select(Order).where(Order.payment_id == payment.payment_id))
        if not order:
            return None, "no order exists for this payment"
        if order.source != OrderSource.AGENT_RECOVERY:
            return None, "order was not created by the recovery, so no message is needed"
        return order.order_id, None

    if payment.status != PaymentStatus.REFUNDED:
        return None, f"payment is {payment.status.value}, not refunded"
    refund = db.get(IdempotencyKey, f"refund:{payment.payment_id}")
    if not refund:
        return None, "payment was refunded by support, not by this agent; the customer was already told"
    return refund.result["refund"]["refund_id"], None


def notify_customers(
    db: Session, *, payment_ids: list[str], template: str, incident_ref: str | None, dry_run: bool
) -> NotifyResult:
    if incident_ref and not db.get(IncidentReport, incident_ref):
        raise ToolExecutionError(f"Incident report {incident_ref} not found", 404)

    last = db.scalar(select(func.max(Notification.notification_id)))
    next_number = int(last.split("-")[1]) + 1 if last else 1
    user = current_user.get()
    items: list[NotifyItem] = []

    for pid in dict.fromkeys(payment_ids):  # drops duplicates, keeps order
        payment = db.get(Payment, pid)
        if not payment:
            items.append(NotifyItem(payment_id=pid, outcome="SKIPPED", reason="payment not found"))
            continue

        key = f"notify:{template}:{pid}"
        stored = db.get(IdempotencyKey, key)
        if stored:
            items.append(NotifyItem(payment_id=pid, outcome="ALREADY_SENT", customer_email=payment.customer_email,
                                    notification_id=stored.result["notification_id"]))
            continue

        reference, reason = _eligibility(db, payment, template)
        if reason:
            items.append(NotifyItem(payment_id=pid, outcome="SKIPPED", reason=reason))
            continue

        subject, body = _render(template, payment, reference)
        item = NotifyItem(payment_id=pid, outcome="WOULD_SEND", customer_email=payment.customer_email,
                          subject=subject, body=body)
        if not dry_run:
            notification_id = f"NTF-{next_number:06d}"
            next_number += 1
            db.add(Notification(
                notification_id=notification_id, payment_id=pid, customer_email=payment.customer_email,
                channel="EMAIL", template=NotificationTemplate(template), subject=subject, body=body,
                incident_ref=incident_ref, created_by=user.email if user else None, created_at=utcnow(),
            ))
            db.add(IdempotencyKey(
                key=key, action="notify_customers", target=pid,
                request={"template": template, "incident_ref": incident_ref},
                result={"notification_id": notification_id}, caller_email=user.email if user else None,
            ))
            item.outcome, item.notification_id = "SENT", notification_id
        items.append(item)

    counts = {o: n for o in OUTCOMES if (n := sum(1 for i in items if i.outcome == o))}
    return NotifyResult(dry_run=dry_run, template=template, incident_ref=incident_ref, counts=counts, items=items)


class NotifyCustomersInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    payment_ids: list[str] = Field(min_length=1, max_length=200, description="1 to 200 payment ids")
    template: Literal["ORDER_RECOVERED", "REFUND_ISSUED"]
    incident_ref: str | None = Field(None, description="Optional ticket to link the messages to, e.g. INC-0001")
    dry_run: bool = Field(True, description="true (default) previews the messages; false queues them")


def _summary(r: dict) -> str:
    text = ", ".join(f"{k} {v}" for k, v in r["counts"].items()) or "nothing to do"
    return text + (" (dry run)" if r["dry_run"] else "")


NOTIFY_CUSTOMERS = Tool(
    name="notify_customers",
    description="Email affected customers about the outcome: ORDER_RECOVERED after a replay created their order, or "
    "REFUND_ISSUED after a refund. Works on a batch of up to 200 payments; each payment is checked, so only customers "
    "our own recovery handled are messaged and the rest come back as SKIPPED with a reason. Idempotent per payment "
    "and template: nobody is messaged twice. Safe by default: dry_run is true and previews the wording. "
    "Dummy connector: messages go to an outbox table and nothing is really sent.",
    kind="write",
    input_model=NotifyCustomersInput,
    handler=lambda db, a: notify_customers(
        db, payment_ids=a.payment_ids, template=a.template, incident_ref=a.incident_ref, dry_run=a.dry_run),
    summarize=_summary,
)
