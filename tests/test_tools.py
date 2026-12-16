from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def _headers(email, password):
    token = client.post("/auth/login", json={"email": email, "password": password}).json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def _operator():
    return _headers("operator@example.com", "Operator12345")


def _viewer():
    email = "viewer-tools@example.com"
    client.post("/auth/register", json={"email": email, "full_name": "Tool Viewer", "password": "Passw0rd123"})
    return _headers(email, "Passw0rd123")


def _call(tool, arguments, headers=None):
    return client.post("/tools/call", json={"tool": tool, "arguments": arguments}, headers=headers or _operator())


def test_requires_login():
    assert client.get("/tools").status_code in (401, 403)
    assert client.post("/tools/call", json={"tool": "search_logs"}).status_code in (401, 403)


def test_list_tools_describes_search_logs_for_any_role():
    tools = client.get("/tools", headers=_viewer()).json()
    t = next(t for t in tools if t["name"] == "search_logs")
    assert t["kind"] == "read" and "errors started" in t["description"]
    assert {"service", "level", "from", "payment_id", "limit"} <= set(t["input_schema"]["properties"])


def test_viewer_cannot_run_tools():
    assert _call("search_logs", {}, _viewer()).status_code == 403


def test_search_logs_matches_the_rest_api_and_is_recorded():
    r = _call("search_logs", {"service": "order-service", "level": "ERROR", "from": "2026-12-15T09:00:00", "limit": 2})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "OK" and body["result"]["total"] == 120 and len(body["result"]["items"]) == 2
    rest = client.get(
        "/logs", params={"service": "order-service", "level": "ERROR", "from": "2026-12-15T09:00:00", "limit": 2},
        headers=_operator(),
    ).json()
    assert body["result"] == rest

    calls = client.get("/tool-calls", params={"tool": "search_logs"}, headers=_operator()).json()
    latest = calls["items"][0]
    assert latest["id"] == body["call_id"] and latest["status"] == "OK"
    assert latest["caller_email"] == "operator@example.com"
    assert latest["arguments"]["service"] == "order-service"
    assert "120 matching" in latest["result_summary"]


def test_invalid_arguments_are_explained_and_still_logged():
    r = _call("search_logs", {"level": "LOUD", "limit": 999, "colour": "red"})
    assert r.status_code == 422
    detail = r.json()["detail"]
    text = " ".join(detail["errors"])
    assert "level" in text and "limit" in text and "colour" in text
    failed = client.get("/tool-calls", params={"status": "ERROR"}, headers=_operator()).json()["items"][0]
    assert failed["id"] == detail["call_id"] and failed["tool"] == "search_logs" and "level" in failed["error"]


def test_unknown_tool_is_404_and_not_logged():
    before = client.get("/tool-calls", headers=_operator()).json()["total"]
    r = _call("refund_everyone", {})
    assert r.status_code == 404 and "search_logs" in r.json()["detail"]
    assert client.get("/tool-calls", headers=_operator()).json()["total"] == before


def test_reset_clears_tool_history():
    _call("search_logs", {"limit": 1})
    admin = _headers("admin@example.com", "Admin12345")
    r = client.post("/demo/reset", json={"confirm": True}, headers=admin)
    assert r.status_code == 200 and r.json()["seeded"]["tool_calls"] == 0
    assert client.get("/tool-calls", headers=admin).json()["total"] == 0
