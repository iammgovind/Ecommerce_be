import random
from datetime import timedelta

from sqlalchemy import func, select

from app.data_timeline import AFFECTED_END, DAY_START, build_checkouts
from app.db.models import AppLog, LogLevel
from app.db.session import SessionLocal
from app.scenario import FIRST_FAILURE_TIME, INCIDENT_DATE, RELEASE_TIME

I, W, E = LogLevel.INFO, LogLevel.WARN, LogLevel.ERROR

BACKGROUND = [
    ("checkout", I, "Health check OK"),
    ("checkout", I, "Cart cache refreshed"),
    ("payment-gateway", I, "Health check OK"),
    ("payment-gateway", I, "Settlement batch heartbeat"),
    ("order-service", I, "Health check OK"),
    ("order-service", I, "Inventory cache refreshed"),
    ("event-bus", I, "Consumer group heartbeat"),
    ("event-bus", I, "Topic payments.captured lag 0"),
    ("email-service", I, "Queued order confirmation batch"),
]


def build_logs() -> list[dict]:
    rng = random.Random(7)
    rows: list[dict] = []

    def add(ts, service, level, message, trace=None, payment=None):
        rows.append(
            dict(timestamp=ts, service=service, level=level, message=message, trace_id=trace, payment_id=payment)
        )

    # Each checkout leaves a trail across services; the affected ones stop before an order is created.
    for c in build_checkouts():
        trace = f"tr-{rng.randrange(16**6):06x}"
        add(c.at, "checkout", I, f"Checkout started for {c.cart_id}", trace, c.payment_id)
        add(c.at + timedelta(seconds=2), "payment-gateway", I, f"Payment captured {c.payment_id}", trace, c.payment_id)
        if c.affected:
            add(c.at + timedelta(seconds=3), "event-bus", W,
                f"Delivery of payments.captured for {c.payment_id} rejected by order-service", trace, c.payment_id)
            add(c.at + timedelta(seconds=3), "order-service", E,
                "Event rejected: missing required field cart_id", trace, c.payment_id)
        else:
            add(c.at + timedelta(seconds=3), "order-service", I, f"Order created {c.order_id}", trace, c.payment_id)

    # The release itself.
    add(RELEASE_TIME + timedelta(seconds=5), "checkout", I, "Deploying v2.14.0")
    add(RELEASE_TIME + timedelta(seconds=48), "checkout", I, "Deployment of v2.14.0 complete")

    # Red herring: a short database slowdown that does not cause missing orders.
    for _ in range(14):
        ts = INCIDENT_DATE.replace(hour=9, minute=38) + timedelta(seconds=rng.randrange(7 * 60))
        add(ts, "order-service", W, f"Slow query on orders_db ({rng.randrange(1200, 2100)} ms)")

    # Unrelated earlier error.
    for minute in (18, 20, 23):
        add(INCIDENT_DATE.replace(hour=8, minute=minute), "email-service", E, "SMTP timeout while sending newsletter")

    # Background noise across the whole window.
    span = int((AFFECTED_END.replace(hour=11) - DAY_START).total_seconds())
    for _ in range(2300):
        service, level, message = rng.choice(BACKGROUND)
        add(DAY_START + timedelta(seconds=rng.randrange(span)), service, level, message)

    rows.sort(key=lambda r: r["timestamp"])
    return rows


def seed_logs() -> int:
    """Seeds once; does nothing if logs already exist. Returns rows created."""
    with SessionLocal() as db:
        if db.scalar(select(func.count()).select_from(AppLog)):
            return 0
        rows = build_logs()
        db.bulk_insert_mappings(AppLog, rows)
        db.commit()
        return len(rows)
