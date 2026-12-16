import asyncio
import json
import time
from datetime import datetime

import jwt
from fastapi import APIRouter, Depends, Header, HTTPException, Query
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select

from app.auth.schemas import ErrorResponse
from app.auth.security import decode_access_token
from app.config import settings
from app.db.models import IncidentRun, RevokedToken, RunEvent, RunStatus, User
from app.db.session import SessionLocal

router = APIRouter(tags=["Live stream"])
bearer = HTTPBearer(bearerFormat="JWT", auto_error=False, description="Paste the access_token returned by /auth/login")

# The run is finished for good once it reaches one of these; a stream closes after sending the last events.
TERMINAL = {RunStatus.COMPLETED.value, RunStatus.FAILED.value}
BATCH = 500


def stream_user(creds: HTTPAuthorizationCredentials | None = Depends(bearer), access_token: str | None = Query(None)) -> User:
    """Like get_current_user but without holding a database connection for the whole life of the stream.
    The token may also come in the URL for plain EventSource, but only when ALLOW_QUERY_TOKEN is on."""
    token = creds.credentials if creds else (access_token if settings.allow_query_token else None)
    unauthorized = HTTPException(401, "Invalid or expired token", headers={"WWW-Authenticate": "Bearer"})
    if not token:
        raise HTTPException(401, "Not authenticated", headers={"WWW-Authenticate": "Bearer"})
    try:
        payload = decode_access_token(token)
    except jwt.PyJWTError:
        raise unauthorized
    with SessionLocal() as db:
        if db.get(RevokedToken, payload.get("jti")):
            raise unauthorized
        user = db.get(User, int(payload["sub"]))
        if not user or not user.is_active:
            raise unauthorized
        db.expunge(user)
        return user


def _serialize(e: RunEvent) -> dict:
    return {"id": e.id, "run_id": e.run_id, "type": e.type, "step": e.step, "message": e.message, "data": e.data,
            "tool_call_id": e.tool_call_id, "created_at": e.created_at.isoformat(timespec="seconds")}


def _fetch(run_id: str | None, after: int) -> tuple[list[dict], str | None]:
    with SessionLocal() as db:
        query = select(RunEvent).where(RunEvent.id > after)
        if run_id:
            query = query.where(RunEvent.run_id == run_id)
        events = [_serialize(e) for e in db.scalars(query.order_by(RunEvent.id).limit(BATCH))]
        run = db.get(IncidentRun, run_id) if run_id else None
        return events, run.status.value if run else None


def _latest_id() -> int:
    with SessionLocal() as db:
        return db.scalar(select(RunEvent.id).order_by(RunEvent.id.desc()).limit(1)) or 0


def sse(data: dict, event: str, event_id: int | None = None) -> str:
    head = f"id: {event_id}\n" if event_id is not None else ""
    return f"{head}event: {event}\ndata: {json.dumps(data)}\n\n"


async def event_stream(run_id: str | None, after: int, follow: bool = True):
    """Yields SSE messages: what already happened, then new events as they are saved."""
    poll, keepalive, idle = settings.stream_poll_seconds, settings.stream_keepalive_seconds, settings.stream_idle_timeout_seconds
    last_status, quiet_since, last_sent, terminal_polls = None, time.monotonic(), time.monotonic(), 0
    while True:
        events, status = await run_in_threadpool(_fetch, run_id, after)
        if run_id and status != last_status:
            last_status = status
            yield sse({"run_id": run_id, "status": status}, "run_state")
        for e in events:
            yield sse(e, e["type"], e["id"])
            after = e["id"]
        if events:
            quiet_since = last_sent = time.monotonic()
            terminal_polls = 0
            continue                                              # drain a large backlog without waiting
        if not follow:
            return
        if status in TERMINAL:
            terminal_polls += 1                                    # two empty polls: the final events have landed
            if terminal_polls >= 2:
                return
        now = time.monotonic()
        if now - quiet_since >= idle:
            yield sse({"reason": f"no activity for {idle:g} seconds", "last_event_id": after}, "timeout")
            return
        if now - last_sent >= keepalive:
            last_sent = now
            yield ": keep-alive\n\n"
        await asyncio.sleep(poll)


def _response(generator) -> StreamingResponse:
    return StreamingResponse(generator, media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "Connection": "keep-alive"})


def _start(after: int | None, last_event_id: str | None, default: int) -> int:
    if after is not None:
        return after
    if last_event_id and last_event_id.isdigit():
        return int(last_event_id)
    return default


@router.get(
    "/incidents/{run_id}/stream",
    responses={401: {"model": ErrorResponse}, 404: {"model": ErrorResponse}},
    summary="Live timeline of one run (Server-Sent Events). Replays what happened, then pushes new events.",
)
async def run_stream(
    run_id: str,
    after: int | None = Query(None, ge=0, description="Resume after this event id"),
    follow: bool = Query(True, description="false replays what exists and closes"),
    last_event_id: str | None = Header(None, alias="Last-Event-ID"),
    _: User = Depends(stream_user),
):
    def exists() -> bool:
        with SessionLocal() as db:
            return db.get(IncidentRun, run_id) is not None

    if not await run_in_threadpool(exists):
        raise HTTPException(404, "Run not found")
    return _response(event_stream(run_id, _start(after, last_event_id, 0), follow))


@router.get(
    "/stream",
    responses={401: {"model": ErrorResponse}},
    summary="Live feed of every run's events (Server-Sent Events); starts from now unless `after` is given",
)
async def global_stream(
    after: int | None = Query(None, ge=0),
    last_event_id: str | None = Header(None, alias="Last-Event-ID"),
    _: User = Depends(stream_user),
):
    start = _start(after, last_event_id, -1)
    if start < 0:
        start = await run_in_threadpool(_latest_id)
    return _response(event_stream(None, start))
