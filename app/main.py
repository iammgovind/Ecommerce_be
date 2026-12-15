from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api import auth
from app.config import settings
from app.db.seed import seed_users


@asynccontextmanager
async def lifespan(_: FastAPI):
    seed_users()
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


@app.get("/health", tags=["System"], summary="Liveness check")
def health():
    return {"status": "ok"}
