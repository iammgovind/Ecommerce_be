import pytest
from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


@pytest.fixture(scope="module", autouse=True)
def clean_demo_data():
    # Other tests add extra releases to the shared database; start from the pristine story.
    token = client.post("/auth/login", json={"email": "admin@example.com", "password": "Admin12345"}).json()["access_token"]
    assert client.post("/demo/reset", json={"confirm": True}, headers={"Authorization": f"Bearer {token}"}).status_code == 200


def _summary():
    token = client.post(
        "/auth/login", json={"email": "operator@example.com", "password": "Operator12345"}
    ).json()["access_token"]
    r = client.get("/summary", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200, r.text
    return r.json()


def test_requires_login():
    assert client.get("/summary").status_code in (401, 403)


def test_totals_and_symptoms():
    s = _summary()
    assert s["totals"] == {"deployments": 5, "logs": 4899, "payments": 880, "orders": 712, "events": 830}
    assert s["payments_by_status"] == {"CAPTURED": 810, "REFUNDED": 10, "FAILED": 45, "PENDING": 15}
    assert s["latest_deployment"]["version"] == "v2.14.0"
    assert s["latest_deployment"]["deployed_at"] == "2026-12-15T09:00:00"
    assert s["errors_since_latest_deployment"] == [{"service": "order-service", "count": 120}]


def test_chart_shows_orders_stopping_while_payments_continue():
    series = _summary()["series"]
    assert len(series) == 20 and series[0]["bucket_start"] == "2026-12-15T07:00:00"
    starts = [p["bucket_start"] for p in series]
    assert starts == sorted(starts)
    assert sum(p["payments_captured"] for p in series) == 820
    assert sum(p["orders_created"] for p in series) == 712
    assert sum(p["events_dead_lettered"] for p in series) == 114

    before = [p for p in series if p["bucket_start"] < "2026-12-15T09:15:00"]
    assert all(abs(p["payments_captured"] - p["orders_created"]) <= 2 for p in before)
    incident = [p for p in series if "2026-12-15T09:15:00" <= p["bucket_start"] < "2026-12-15T10:00:00"]
    assert all(p["payments_captured"] > 25 and p["orders_created"] == 0 for p in incident)


def test_does_not_reveal_the_diagnosis():
    text = str(_summary()).lower()
    for leaked in ("victim", "replay", "refund_candidates", "98"):
        assert leaked not in text.replace("4899", "")
