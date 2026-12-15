from datetime import timedelta

from sqlalchemy import func, select

from app.data_timeline import (
    build_checkouts,
    duplicate_normal_ids,
    duplicate_victim_ids,
    expired_victim_ids,
    healed_late_delays,
    refunded_by_support_ids,
)
from app.db.models import Event, EventStatus
from app.db.seed_payments import build_payments
from app.db.session import SessionLocal

TOPIC = "payments.captured"
PARSE_ERROR = "missing required field cart_id"
PURGED_ERROR = "payload purged by retention policy"


def build_events() -> list[dict]:
    payments = {p["payment_id"]: p for p in build_payments()}
    refunded = refunded_by_support_ids()
    healed = healed_late_delays()
    expired = expired_victim_ids()
    dup_victims = duplicate_victim_ids()
    dup_normal = duplicate_normal_ids()
    rows: list[dict] = []

    def add(c, published_at, status, attempts, schema, error=None, processed_at=None, purged=False):
        amount = str(payments[c.payment_id]["amount"])
        cart_key = "cart_id" if schema == "1.0" else "cartId"
        payload = None if purged else {"payment_id": c.payment_id, cart_key: c.cart_id, "amount": amount, "currency": "INR"}
        rows.append(
            dict(
                topic=TOPIC,
                payment_id=c.payment_id,
                cart_id=c.cart_id,
                schema_version=schema,
                payload=payload,
                status=status,
                attempts=attempts,
                last_error=error,
                published_at=published_at,
                processed_at=processed_at,
            )
        )

    for c in build_checkouts():
        published = c.at + timedelta(seconds=1)
        if not c.affected:
            add(c, published, EventStatus.CONSUMED, 1, "1.0", processed_at=published + timedelta(seconds=2))
            if c.payment_id in dup_normal:
                twin = published + timedelta(seconds=5)
                add(c, twin, EventStatus.CONSUMED, 1, "1.0", processed_at=twin + timedelta(seconds=2))
        elif c.payment_id in healed:
            order_time = c.at + timedelta(minutes=healed[c.payment_id], seconds=40)
            add(c, published, EventStatus.CONSUMED, 4, "2.0", processed_at=order_time)
        elif c.payment_id in expired:
            add(c, published, EventStatus.EXPIRED, 3, "2.0", PURGED_ERROR, purged=True)
        else:
            add(c, published, EventStatus.DEAD_LETTERED, 3, "2.0", PARSE_ERROR)
            if c.payment_id in dup_victims:
                add(c, published + timedelta(seconds=5), EventStatus.DEAD_LETTERED, 3, "2.0", PARSE_ERROR)

    rows.sort(key=lambda r: (r["published_at"], r["payment_id"]))
    for i, r in enumerate(rows, start=1):
        r["event_id"] = f"EVT-{i:06d}"
    return rows


def seed_events() -> int:
    """Seeds once; does nothing if events already exist. Returns rows created."""
    with SessionLocal() as db:
        if db.scalar(select(func.count()).select_from(Event)):
            return 0
        rows = build_events()
        db.bulk_insert_mappings(Event, rows)
        db.commit()
        return len(rows)
