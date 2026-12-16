import uuid

from fastapi.testclient import TestClient

from app.db.models import Deployment
from app.db.seed import seed_deployments
from app.db.session import SessionLocal
from app.main import app

client = TestClient(app)


def _headers(email, password):
    token = client.post("/auth/login", json={"email": email, "password": password}).json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def _operator():
    return _headers("operator@example.com", "Operator12345")


def _admin():
    return _headers("admin@example.com", "Admin12345")


def _release(service, version):
    items = client.get("/deployments", params={"service": service}, headers=_operator()).json()
    return next(d for d in items if d["version"] == version)


def _call(arguments, tool="get_deployment_diff"):
    return client.post("/tools/call", json={"tool": tool, "arguments": arguments}, headers=_operator())


def test_requires_login():
    assert client.get("/deployments/1/diff").status_code in (401, 403)


def test_culprit_diff_contains_the_smoking_gun_and_the_red_herring():
    release = _release("checkout", "v2.14.0")
    r = client.get(f"/deployments/{release['id']}/diff", headers=_operator())
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["previous_version"] == "v2.13.2" and d["deployed_at"] == "2026-12-15T09:00:00"
    assert d["schema_changes"] == [{
        "event": "payments.captured", "change": "field renamed: cart_id -> cartId",
        "from_version": "1.0", "to_version": "2.0"}]
    cfg = {c["key"]: (c["old"], c["new"]) for c in d["config_changes"]}
    assert cfg == {"ORDER_SERVICE_TIMEOUT": ("5s", "2s"), "DB_POOL_SIZE": ("20", "30")}
    assert len(d["files_changed"]) == 3


def test_first_release_has_no_previous_and_missing_is_404():
    first = _release("payment-gateway", "v5.3.1")
    assert client.get(f"/deployments/{first['id']}/diff", headers=_operator()).json()["previous_version"] is None
    assert client.get("/deployments/999999/diff", headers=_operator()).status_code == 404


def test_tools_are_listed_and_match_the_rest_api():
    names = {t["name"] for t in client.get("/tools", headers=_operator()).json()}
    assert {"list_deployments", "get_deployment_diff"} <= names

    release = _release("checkout", "v2.14.0")
    rest = client.get(f"/deployments/{release['id']}/diff", headers=_operator()).json()
    by_name = _call({"service": "checkout", "version": "v2.14.0"})
    by_id = _call({"deployment_id": release["id"]})
    assert by_name.status_code == by_id.status_code == 200
    assert by_name.json()["result"] == rest == by_id.json()["result"]

    listed = _call({"service": "checkout"}, tool="list_deployments").json()["result"]["items"]
    assert listed == client.get("/deployments", params={"service": "checkout"}, headers=_operator()).json()


def test_tool_errors_are_plain_and_logged():
    r = _call({})
    assert r.status_code == 422
    assert "provide either deployment_id, or both service and version" in " ".join(r.json()["detail"]["errors"])
    missing = _call({"service": "checkout", "version": "v0.0.0"})
    assert missing.status_code == 404 and "not found" in missing.json()["detail"].lower()
    last = client.get("/tool-calls", params={"tool": "get_deployment_diff", "status": "ERROR"}, headers=_operator())
    assert "not found" in last.json()["items"][0]["error"].lower()


def test_post_accepts_a_diff_and_defaults_to_empty():
    service = f"svc-{uuid.uuid4().hex[:6]}"
    base = {"service": service, "deployed_by": "tester", "summary": "diff test"}
    with_diff = client.post("/deployments", headers=_admin(), json={
        **base, "version": "v1.0.0", "deployed_at": "2026-01-01T10:00:00",
        "diff": {"config_changes": [{"key": "FLAG", "old": "off", "new": "on"}]}})
    without = client.post("/deployments", headers=_admin(), json={
        **base, "version": "v1.1.0", "deployed_at": "2026-01-02T10:00:00"})
    assert with_diff.status_code == without.status_code == 201

    d1 = client.get(f"/deployments/{with_diff.json()['id']}/diff", headers=_operator()).json()
    assert d1["config_changes"] == [{"key": "FLAG", "old": "off", "new": "on"}] and d1["previous_version"] is None
    d2 = client.get(f"/deployments/{without.json()['id']}/diff", headers=_operator()).json()
    assert d2["files_changed"] == d2["config_changes"] == d2["schema_changes"] == []
    assert d2["previous_version"] == "v1.0.0"


def test_seed_backfills_missing_diffs():
    release = _release("checkout", "v2.14.0")
    with SessionLocal() as db:
        db.get(Deployment, release["id"]).diff = None
        db.commit()
    seed_deployments()
    with SessionLocal() as db:
        assert db.get(Deployment, release["id"]).diff["schema_changes"]
