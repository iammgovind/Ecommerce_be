from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text
from sqlalchemy.orm import Session
from fastapi import Depends
from app.db.session import get_db
from app.db.models import AppLog, Event, EventStatus, LogLevel, Payment, PaymentStatus

from app.api import (
    auth,
    demo,
    deployments,
    evaluation,
    events,
    idempotency,
    incidents,
    knowledge,
    llm,
    logs,
    memory,
    metrics,
    notifications,
    orders,
    payments,
    runs,
    stream,
    summary,
    tools,
)
from app.config import settings
from app.db.migrate import run_migrations
from app.db.seed import seed_deployments, seed_users
from app.db.seed_events import seed_events
from app.db.seed_logs import seed_logs
from app.db.seed_orders import seed_orders
from app.db.seed_payments import seed_payments
from app.rag.lessons import sync_lessons
from app.rag.store import index_knowledge


@asynccontextmanager
async def lifespan(_: FastAPI):
    run_migrations()
    seed_users()
    seed_deployments()
    seed_logs()
    seed_payments()
    seed_orders()
    seed_events()
    index_knowledge()
    sync_lessons()
    yield


app = FastAPI(
    lifespan=lifespan,
    title="Checkout Incident Recovery Agent API",
    version="0.1.0",
    description="Backend for the checkout incident investigation and recovery agent POC.\n\n"
    "Use **Authorize** and paste the `access_token` from `/auth/login`.",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[o.strip() for o in settings.cors_origins.split(",")],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(auth.router)
app.include_router(deployments.router)
app.include_router(logs.router)
app.include_router(payments.router)
app.include_router(orders.router)
app.include_router(events.router)
app.include_router(demo.router)
app.include_router(summary.router)
app.include_router(tools.router)
app.include_router(idempotency.router)
app.include_router(incidents.router)
app.include_router(notifications.router)
app.include_router(knowledge.router)
app.include_router(runs.router)
app.include_router(memory.router)
app.include_router(stream.router)
app.include_router(metrics.router)
app.include_router(evaluation.router)
app.include_router(llm.router)


@app.get("/health", tags=["System"], summary="Liveness check")
def health():
    return {"status": "ok"}


@app.get("/health/detailed", tags=["System"], summary="Detailed system health check")
def health_detailed(db: Session = Depends(get_db), days: int = 1):
    from datetime import datetime, timedelta, timezone
    from app.scenario import INCIDENT_DATE
    # Seed data is anchored to INCIDENT_DATE (2026-12-15); query relative to it
    since = INCIDENT_DATE - timedelta(days=days)
    checks = {}
    errors = []

    # 1. DB connectivity
    try:
        db.execute(text("SELECT 1"))
        checks["database"] = "ok"
    except Exception as e:
        checks["database"] = "error"
        errors.append(f"DB connection failed: {e}")

    # 2. Failed payments in last `hours`
    try:
        failed_payments = db.query(Payment).filter(
            Payment.status == PaymentStatus.FAILED,
            Payment.created_at >= since
        ).count()
        checks["failed_payments"] = failed_payments
        if failed_payments > 0:
            errors.append(f"{failed_payments} failed payment(s) in the last {days}d")
    except Exception as e:
        checks["failed_payments"] = "error"
        errors.append(f"Failed payments check error: {e}")

    # 3. Dead-lettered events in last `hours`
    try:
        dead_events = db.query(Event).filter(
            Event.status == EventStatus.DEAD_LETTERED,
            Event.published_at >= since
        ).count()
        checks["dead_lettered_events"] = dead_events
        if dead_events > 0:
            errors.append(f"{dead_events} dead-lettered event(s) in the last {days}d")
    except Exception as e:
        checks["dead_lettered_events"] = "error"
        errors.append(f"Dead-lettered events check error: {e}")

    # 4. ERROR logs in last `hours`
    try:
        error_logs = db.query(AppLog).filter(
            AppLog.level == LogLevel.ERROR,
            AppLog.timestamp >= since
        ).count()
        checks["error_logs"] = error_logs
        if error_logs > 0:
            errors.append(f"{error_logs} ERROR log(s) in the last {days}d")
    except Exception as e:
        checks["error_logs"] = "error"
        errors.append(f"Error logs check error: {e}")

    overall = "healthy" if not errors else "unhealthy"
    return {"status": overall, "checks": checks, "errors": errors, "since": since.isoformat()}
