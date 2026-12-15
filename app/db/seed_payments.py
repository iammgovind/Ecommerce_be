import random
from datetime import timedelta
from decimal import Decimal

from sqlalchemy import func, select

from app.data_timeline import AFFECTED_END, DAY_START, build_checkouts, refunded_by_support_ids
from app.db.models import Payment, PaymentStatus
from app.db.session import SessionLocal
from app.scenario import FIRST_FAILURE_TIME

FAILED_ATTEMPTS = 45
PENDING_ATTEMPTS = 15
METHODS = ["UPI", "UPI", "CARD", "CARD", "NETBANKING", "WALLET"]


def _amount(rng: random.Random) -> Decimal:
    # Many small baskets and a few big ones, between 300 and 15,000 INR.
    value = 300 + int(14700 * rng.random() ** 2.2)
    return Decimal(value) + Decimal(rng.choice(["0.00", "0.00", "49.00", "99.00"]))


def build_payments() -> list[dict]:
    rng = random.Random(11)
    refunded = refunded_by_support_ids()
    rows: list[dict] = []

    def row(payment_id, cart_id, at, status, refunded_at=None):
        number = int(payment_id.split("-")[1])
        rows.append(
            dict(
                payment_id=payment_id,
                cart_id=cart_id,
                customer_email=f"customer{number}@example.com",
                amount=_amount(rng),
                currency="INR",
                method=rng.choice(METHODS),
                status=status,
                created_at=at,
                refunded_at=refunded_at,
            )
        )

    for c in build_checkouts():
        if c.payment_id in refunded:
            row(c.payment_id, c.cart_id, c.at, PaymentStatus.REFUNDED, c.at + timedelta(minutes=rng.randrange(20, 55)))
        else:
            row(c.payment_id, c.cart_id, c.at, PaymentStatus.CAPTURED)

    # Not affected: the customer was never charged, or the bank has not answered yet.
    day_span = int((AFFECTED_END - DAY_START).total_seconds())
    for i in range(FAILED_ATTEMPTS):
        at = DAY_START + timedelta(seconds=rng.randrange(day_span))
        row(f"PAY-{200001 + i}", f"CART-{600001 + i}", at, PaymentStatus.FAILED)
    late_span = int((AFFECTED_END - FIRST_FAILURE_TIME).total_seconds())
    for i in range(PENDING_ATTEMPTS):
        at = FIRST_FAILURE_TIME + timedelta(seconds=rng.randrange(late_span))
        row(f"PAY-{300001 + i}", f"CART-{700001 + i}", at, PaymentStatus.PENDING)

    return rows


def seed_payments() -> int:
    """Seeds once; does nothing if payments already exist. Returns rows created."""
    with SessionLocal() as db:
        if db.scalar(select(func.count()).select_from(Payment)):
            return 0
        rows = build_payments()
        db.bulk_insert_mappings(Payment, rows)
        db.commit()
        return len(rows)
