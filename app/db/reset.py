import threading
import time

from sqlalchemy import delete

from app.connectors import faults
from app.db.models import (
    Approval,
    AppLog,
    Deployment,
    Event,
    IdempotencyKey,
    IncidentReport,
    IncidentRun,
    Lesson,
    Notification,
    Order,
    Payment,
    RunEvent,
    ToolCall,
)
from app.db.seed import build_deployments
from app.db.seed_events import build_events
from app.db.seed_logs import build_logs
from app.db.seed_orders import build_orders
from app.db.seed_payments import build_payments
from app.db.session import SessionLocal

KEPT_TABLES = ["users", "revoked_tokens"]

# (table name, model, row builder). Order matters only for readability; there are no foreign keys between them.
SYNTHETIC = [
    ("deployments", Deployment, build_deployments),
    ("app_logs", AppLog, build_logs),
    ("payments", Payment, build_payments),
    ("orders", Order, build_orders),
    ("events", Event, build_events),
    ("tool_calls", ToolCall, list),  # agent history: cleared, never seeded
    ("idempotency_keys", IdempotencyKey, list),  # completed write actions: cleared, never seeded
    ("incident_reports", IncidentReport, list),  # tickets: cleared, never seeded
    ("notifications", Notification, list),  # customer outbox: cleared, never seeded
    ("incident_runs", IncidentRun, list),  # agent investigations: cleared, never seeded
    ("run_events", RunEvent, list),  # agent timeline: cleared, never seeded
    ("approvals", Approval, list),  # human decisions: cleared, never seeded
]

_lock = threading.Lock()


class ResetInProgress(Exception):
    pass


def reset_demo_data(clear_memory: bool = False) -> dict:
    """Wipes and rebuilds the synthetic data in one transaction. Users, logins and (unless asked) lessons are kept."""
    if not _lock.acquire(blocking=False):
        raise ResetInProgress()
    try:
        faults.disarm()
        started = time.perf_counter()
        seeded: dict[str, int] = {}
        with SessionLocal() as db:
            for _, model, _ in SYNTHETIC:
                db.execute(delete(model))
            if clear_memory:
                db.execute(delete(Lesson))
            for name, model, build in SYNTHETIC:
                rows = build()
                db.bulk_insert_mappings(model, rows)
                seeded[name] = len(rows)
            db.commit()
        if clear_memory:
            from app.rag import lessons as lesson_index
            lesson_index.sync_lessons()                      # empties the lesson index to match
        return {
            "status": "reset",
            "duration_ms": int((time.perf_counter() - started) * 1000),
            "kept": KEPT_TABLES if clear_memory else [*KEPT_TABLES, "lessons"],
            "seeded": seeded,
        }
    finally:
        _lock.release()
