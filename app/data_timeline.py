"""Deterministic synthetic timeline shared by every synthetic data set (logs now; payments, orders, events later)."""
import random
from dataclasses import dataclass
from datetime import datetime, timedelta

from app.scenario import FIRST_FAILURE_TIME, INCIDENT_DATE

SEED = 42
NORMAL_CHECKOUTS = 700
AFFECTED_CHECKOUTS = 120
REFUNDED_BY_SUPPORT = 10
HEALED_LATE = 12
EXPIRED_VICTIMS = 8
DUPLICATE_VICTIMS = 6
DUPLICATE_NORMAL = 4

DAY_START = INCIDENT_DATE.replace(hour=7)
AFFECTED_END = INCIDENT_DATE.replace(hour=10)


@dataclass(frozen=True)
class Checkout:
    payment_id: str
    cart_id: str
    order_id: str
    at: datetime
    affected: bool


def refunded_by_support_ids() -> set[str]:
    """Affected payments that customer support already refunded before the agent runs."""
    affected = [c.payment_id for c in build_checkouts() if c.affected]
    return set(random.Random(SEED + 1).sample(affected, REFUNDED_BY_SUPPORT))


def healed_late_delays() -> dict[str, int]:
    """Affected, not-refunded payments that a retry job later turned into orders, mapped to the delay in minutes."""
    rng = random.Random(SEED + 2)
    refunded = refunded_by_support_ids()
    candidates = [c.payment_id for c in build_checkouts() if c.affected and c.payment_id not in refunded]
    return {pid: rng.randrange(25, 91) for pid in rng.sample(candidates, HEALED_LATE)}


def victim_ids() -> list[str]:
    """Captured payments with no order and no refund: the ones that need recovery (98)."""
    skip = refunded_by_support_ids() | set(healed_late_delays())
    return [c.payment_id for c in build_checkouts() if c.affected and c.payment_id not in skip]


def expired_victim_ids() -> set[str]:
    """Victims whose parked event payload was purged, so replay is impossible (refund path)."""
    return set(random.Random(SEED + 3).sample(victim_ids(), EXPIRED_VICTIMS))


def duplicate_victim_ids() -> set[str]:
    """Replayable victims that have two identical parked events."""
    replayable = [p for p in victim_ids() if p not in expired_victim_ids()]
    return set(random.Random(SEED + 4).sample(replayable, DUPLICATE_VICTIMS))


def duplicate_normal_ids() -> set[str]:
    """Healthy payments the gateway published twice; the consumer created only one order."""
    normal = [c.payment_id for c in build_checkouts() if not c.affected]
    return set(random.Random(SEED + 5).sample(normal, DUPLICATE_NORMAL))


def build_checkouts() -> list[Checkout]:
    rng = random.Random(SEED)
    items: list[Checkout] = []

    def spread(count, start, end, affected):
        span = int((end - start).total_seconds())
        for t in sorted(rng.randrange(span) for _ in range(count)):
            items.append((start + timedelta(seconds=t), affected))

    spread(NORMAL_CHECKOUTS, DAY_START, FIRST_FAILURE_TIME, False)
    spread(AFFECTED_CHECKOUTS, FIRST_FAILURE_TIME, AFFECTED_END, True)
    items.sort(key=lambda x: x[0])

    return [
        Checkout(
            payment_id=f"PAY-{100001 + i}",
            cart_id=f"CART-{500001 + i}",
            order_id=f"ORD-{700001 + i}",
            at=at,
            affected=affected,
        )
        for i, (at, affected) in enumerate(items)
    ]
