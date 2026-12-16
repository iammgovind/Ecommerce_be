from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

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
