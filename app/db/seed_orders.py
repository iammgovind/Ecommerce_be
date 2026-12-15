from datetime import timedelta

from sqlalchemy import func, select

from app.data_timeline import build_checkouts, healed_late_delays
from app.db.models import Order, OrderSource, OrderStatus
from app.db.seed_payments import build_payments
from app.db.session import SessionLocal


def build_orders() -> list[dict]:
    payments = {p["payment_id"]: p for p in build_payments()}
    delays = healed_late_delays()
    rows: list[dict] = []

    def row(order_id, checkout, created_at, source):
        p = payments[checkout.payment_id]
        rows.append(
            dict(
                order_id=order_id,
                payment_id=checkout.payment_id,
                cart_id=checkout.cart_id,
                customer_email=p["customer_email"],
                total_amount=p["amount"],
                currency=p["currency"],
                status=OrderStatus.CONFIRMED,
                source=source,
                created_at=created_at,
            )
        )

    late = []
    for c in build_checkouts():
        if not c.affected:
            row(c.order_id, c, c.at + timedelta(seconds=3), OrderSource.EVENT)
        elif c.payment_id in delays:
            late.append((c.at + timedelta(minutes=delays[c.payment_id], seconds=40), c))

    # Late orders are numbered after the 820 timeline numbers, in the order they were created.
    for n, (at, c) in enumerate(sorted(late, key=lambda x: x[0])):
        row(f"ORD-{700821 + n}", c, at, OrderSource.RETRY_JOB)
    return rows


def seed_orders() -> int:
    """Seeds once; does nothing if orders already exist. Returns rows created."""
    with SessionLocal() as db:
        if db.scalar(select(func.count()).select_from(Order)):
            return 0
        rows = build_orders()
        db.bulk_insert_mappings(Order, rows)
        db.commit()
        return len(rows)
