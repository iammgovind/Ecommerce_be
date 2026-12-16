import asyncio
import json

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.agent.events import emit, save_state
from app.api import stream as stream_mod
from app.config import settings
from app.db.models import IncidentRun, RunStatus, ToolCall
from app.db.session import SessionLocal
from app.main import app

client = TestClient(app)
ALERT = "Customers report payment deducted but no order since 9:15"


def _headers(email, password):
    token = client.post("/auth/login", json={"email": email, "password": password}).json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def _op():
    return _headers("operator@example.com", "Operator12345")


def _admin():
    return _headers("admin@example.com", "Admin12345")


def _reset():
    assert client.post("/demo/reset", json={"confirm": True, "clear_memory": True}, headers=_admin()).status_code == 200


@pytest.fixture(scope="module", autouse=True)
def cleanup():
    yield
    _reset()


def _parse(text: str) -> list[dict]:
    messages = []
    for block in (b for b in text.split("\n\n") if b.strip()):
        msg = {}
        for line in block.split("\n"):
            if line.startswith(":"):
                msg["comment"] = line[1:].strip()
            elif ": " in line:
                key, value = line.split(": ", 1)
                msg[key] = json.loads(value) if key == "data" else value
        messages.append(msg)
    return messages


def _is_finished() -> bool:
    with SessionLocal() as db:
        run = db.get(IncidentRun, "RUN-0001")
        return bool(run and run.status == RunStatus.COMPLETED and run.state.get("report"))


@pytest.fixture
def finished_run():
    """A fully executed and finalized run. Rebuilt only if an earlier test replaced it."""
    if not _is_finished():
        _reset()
        client.post("/incidents/start", json={"alert": ALERT}, headers=_op())
        plan_hash = client.get("/incidents/RUN-0001/plan", headers=_op()).json()["hash"]
        client.post("/incidents/RUN-0001/approve", json={"plan_hash": plan_hash}, headers=_admin())
        client.post("/incidents/RUN-0001/execute", headers=_op())
        assert client.post("/incidents/RUN-0001/finalize", headers=_op()).status_code == 200
    return "RUN-0001"


def test_a_finished_run_replays_in_order_and_closes(finished_run):
    r = client.get(f"/incidents/{finished_run}/stream", headers=_op())
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
    assert r.headers["cache-control"] == "no-cache"
    messages = _parse(r.text)
    assert messages[0]["event"] == "run_state" and messages[0]["data"] == {"run_id": "RUN-0001", "status": "COMPLETED"}
    events = [m for m in messages if "id" in m]
    stored = client.get(f"/incidents/{finished_run}/events", headers=_op()).json()
    assert [int(m["id"]) for m in events] == [e["id"] for e in stored]                       # same events, same order, no gaps
    assert [m["event"] for m in events] == [e["type"] for e in stored] and events[-1]["event"] == "run_completed"
    assert all(m["data"]["id"] == int(m["id"]) and m["data"]["run_id"] == "RUN-0001" for m in events)
    types = {m["event"] for m in events}
    assert {"hypothesis_tested", "plan_ready", "plan_approved", "batch_verified", "report_ready"} <= types


def test_resuming_never_repeats_or_loses_an_event(finished_run):
    stored = [e["id"] for e in client.get(f"/incidents/{finished_run}/events", headers=_op()).json()]
    cut = stored[40]
    by_param = [int(m["id"]) for m in _parse(client.get(f"/incidents/{finished_run}/stream", params={"after": cut}, headers=_op()).text) if "id" in m]
    by_header = [int(m["id"]) for m in _parse(client.get(f"/incidents/{finished_run}/stream", headers={**_op(), "Last-Event-ID": str(cut)}).text) if "id" in m]
    assert by_param == by_header == [i for i in stored if i > cut]
    replay = client.get(f"/incidents/{finished_run}/stream", params={"follow": "false", "after": stored[-1]}, headers=_op()).text
    assert [m for m in _parse(replay) if "id" in m] == []


def test_access_rules(finished_run):
    url = f"/incidents/{finished_run}/stream"
    assert client.get(url).status_code == 401 and client.get("/stream").status_code == 401
    assert client.get(url, headers={"Authorization": "Bearer garbage"}).status_code == 401
    assert client.get("/incidents/RUN-9999/stream", headers=_op()).status_code == 404
    email = "viewer-stream@example.com"
    client.post("/auth/register", json={"email": email, "full_name": "Stream Viewer", "password": "Passw0rd123"})
    assert client.get(url, headers=_headers(email, "Passw0rd123")).status_code == 200            # everyone may watch

    token = _op()["Authorization"].split(" ")[1]
    assert client.get(url, params={"access_token": token}).status_code == 401                    # off by default
    settings.allow_query_token = True
    try:
        assert client.get(url, params={"access_token": token}).status_code == 200
        assert client.get(url, params={"access_token": "garbage"}).status_code == 401
    finally:
        settings.allow_query_token = False


def _latest_id():
    return stream_mod._latest_id()


def _emit(run_id, type_, message):
    with SessionLocal() as db:
        return emit(db, run_id, type_, message).id


def test_events_saved_while_the_stream_is_open_arrive_and_the_stream_closes_when_the_run_ends(monkeypatch):
    _reset()
    client.post("/incidents/start", json={"alert": ALERT}, headers=_op())          # WAITING_APPROVAL
    monkeypatch.setattr(settings, "stream_poll_seconds", 0.05)

    async def main():
        gen = stream_mod.event_stream("RUN-0001", _latest_id())
        first = await asyncio.wait_for(anext(gen), 5)
        assert first.startswith("event: run_state") and '"WAITING_APPROVAL"' in first          # state first, then it waits
        new_id = await asyncio.get_running_loop().run_in_executor(None, _emit, "RUN-0001", "demo_event", "arrived live")
        live = await asyncio.wait_for(anext(gen), 5)
        assert live.startswith(f"id: {new_id}\nevent: demo_event") and "arrived live" in live

        def finish():
            with SessionLocal() as db:
                run = db.get(IncidentRun, "RUN-0001")
                save_state(db, run, run.state, status=RunStatus.COMPLETED)
                emit(db, "RUN-0001", "run_completed", "closed")

        await asyncio.get_running_loop().run_in_executor(None, finish)
        rest = [m async for m in gen]
        assert rest[0].startswith("event: run_state") and '"COMPLETED"' in rest[0]
        assert rest[1].startswith("id:") and "event: run_completed" in rest[1] and len(rest) == 2     # then it ends by itself

    asyncio.run(main())


def test_quiet_streams_send_keep_alives_then_a_timeout(monkeypatch):
    _reset()
    client.post("/incidents/start", json={"alert": ALERT}, headers=_op())
    monkeypatch.setattr(settings, "stream_poll_seconds", 0.05)
    monkeypatch.setattr(settings, "stream_keepalive_seconds", 0.15)
    monkeypatch.setattr(settings, "stream_idle_timeout_seconds", 0.5)

    async def main():
        return [m async for m in stream_mod.event_stream("RUN-0001", _latest_id())]

    messages = asyncio.run(main())
    assert messages[0].startswith("event: run_state")
    assert any(m.startswith(": keep-alive") for m in messages)
    assert messages[-1].startswith("event: timeout") and "no activity" in messages[-1] and "last_event_id" in messages[-1]


def test_the_global_stream_carries_every_run_and_starts_from_now(monkeypatch):
    monkeypatch.setattr(settings, "stream_poll_seconds", 0.05)
    monkeypatch.setattr(settings, "stream_idle_timeout_seconds", 1)
    before = _emit("RUN-0001", "demo_event", "before the stream opened")

    async def main():
        gen = stream_mod.event_stream(None, _latest_id())
        fresh = await asyncio.get_running_loop().run_in_executor(None, _emit, "RUN-0001", "demo_event", "seen by the feed")
        got = await asyncio.wait_for(anext(gen), 5)
        assert got.startswith(f"id: {fresh}") and "seen by the feed" in got and f"id: {before}" not in got
        assert '"run_id": "RUN-0001"' in got
        await gen.aclose()

    asyncio.run(main())


def test_metrics_match_the_stored_records(finished_run):
    m = client.get("/metrics", headers=_op()).json()
    with SessionLocal() as db:
        total_calls = db.scalar(select(func.count()).select_from(ToolCall))
        errors = db.scalar(select(func.count()).select_from(ToolCall).where(ToolCall.status == "ERROR"))
    assert m["tool_calls"]["total"] == total_calls and m["tool_calls"]["errors"] == errors
    assert m["runs"] == {"total": 1, "by_status": {"COMPLETED": 1}, "stopped": 0, "failed": 0}
    assert m["recovery"] == {"customers_recovered": 98, "amount_inr": "557994.00"}
    assert m["approvals"] == {"APPROVED": 1} and m["memory"]["lessons"] == 1 and m["notifications"] == 98
    assert m["agent"]["hypotheses_tested"] == 5 and m["agent"]["batches_verified"] == 10 and m["agent"]["self_corrections"] >= 1
    assert m["idempotency"]["keys_by_action"]["replay_event"] == 90 and m["idempotency"]["keys_by_action"]["refund_payment"] == 8
    assert all(m["timing_seconds"][k] is not None and m["timing_seconds"][k] >= 0 for k in ("investigation_avg", "execution_avg"))
    assert sum(v["calls"] for v in m["tool_calls"]["by_tool"].values()) == total_calls


def test_prometheus_format_and_access(finished_run):
    r = client.get("/metrics/prometheus", headers=_op())
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/plain")
    lines = r.text.splitlines()
    assert 'incident_runs{status="COMPLETED"} 1' in lines and "recovery_customers_total 98" in lines
    assert "recovery_amount_inr 557994.00" in lines and "memory_lessons 1" in lines
    assert any(l.startswith('agent_tool_calls_total{tool="get_orders"}') for l in lines)
    assert all(l.startswith("#") or l.count(" ") >= 1 for l in lines if l)
    assert client.get("/metrics").status_code in (401, 403) and client.get("/metrics/prometheus").status_code in (401, 403)
