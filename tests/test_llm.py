import pytest
from fastapi.testclient import TestClient

from app.agent import reasoning
from app.config import settings
from app.llm import gateway
from app.llm.gateway import LLMError, MockLLM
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


@pytest.fixture(scope="module", autouse=True)
def cleanup():
    yield
    client.post("/demo/reset", json={"confirm": True, "clear_memory": True}, headers=_admin())


class FakeLLM(MockLLM):
    """A model that does exactly what a test scripts, including misbehaving."""

    name, is_real = "fake", True

    def __init__(self, actions=None, opinion=None, narration=None, fail=None):
        self.actions, self.opinion, self.narration, self.fail = list(actions or []), opinion, narration, fail or set()
        self.calls = {"next_action": 0, "second_opinion": 0, "narrate": 0}
        self.seen_contexts = []

    def _meta(self):
        return {"model": "fake-1", "ms": 1, "tokens": 10}

    def next_action(self, ctx):
        self.calls["next_action"] += 1
        self.seen_contexts.append(ctx)
        if "next_action" in self.fail:
            raise LLMError("quota exceeded")
        a = self.actions.pop(0) if self.actions else {"action": "done", "thought": "enough", "summary": "nothing more"}
        return {**a, "_meta": self._meta()}

    def second_opinion(self, ctx):
        self.calls["second_opinion"] += 1
        if "second_opinion" in self.fail:
            raise LLMError("HTTP 503")
        top = max(ctx["hypotheses"], key=lambda h: h["confidence"])["id"]
        return {**(self.opinion or {"root_cause_id": top, "reasoning": "The evidence points here.", "concerns": []}), "_meta": self._meta()}

    def narrate(self, kind, facts):
        self.calls["narrate"] += 1
        if "narrate" in self.fail:
            raise LLMError("timeout")
        return {"text": self.narration or f"A grounded {kind} summary.", "_meta": self._meta()}


def _use(monkeypatch, fake):
    monkeypatch.setattr(reasoning, "get_llm", lambda: fake)
    monkeypatch.setattr(gateway, "get_llm", lambda: fake)


def _investigate(clear=True):
    client.post("/demo/reset", json={"confirm": True, "clear_memory": clear}, headers=_admin())
    client.post("/incidents/start", json={"alert": ALERT}, headers=_op())
    return client.get("/incidents/RUN-0001", headers=_op()).json()


def _events(*types):
    return [e for e in client.get("/incidents/RUN-0001/events", headers=_op()).json() if not types or e["type"] in types]


def test_the_model_chooses_read_tools_and_every_call_is_validated_and_logged(monkeypatch):
    fake = FakeLLM(actions=[
        {"action": "tool", "thought": "Check how many orders the incident window really has.", "tool": "get_orders",
         "arguments": {"from": "2026-12-15T09:15:00", "limit": 1}},
        {"action": "tool", "thought": "Look for gateway trouble.", "tool": "search_logs",
         "arguments": {"service": "payment-gateway", "level": "ERROR", "limit": 1}},
        {"action": "done", "thought": "Nothing else to check.", "summary": "Gateway is quiet."}])
    _use(monkeypatch, fake)
    run = _investigate()
    assert run["status"] == "WAITING_APPROVAL"
    steps = run["state"]["investigation"]
    assert [s["tool"] for s in steps] == ["get_orders", "search_logs"] and all(s["call_id"] for s in steps)
    thoughts = _events("llm_thought")
    assert [t["data"].get("tool") for t in thoughts[:2]] == ["get_orders", "search_logs"] and thoughts[-1]["message"].startswith("Done exploring")
    calls = client.get("/tool-calls", params={"run_id": "RUN-0001", "limit": 200}, headers=_op()).json()["items"]
    chosen = [c for c in calls if c["tool"] == "get_orders" and c["arguments"].get("limit") == 1]
    assert chosen and chosen[0]["status"] == "OK"
    assert fake.seen_contexts[1]["steps"][0]["tool"] == "get_orders"                         # it saw its own earlier result
    assert {t["name"] for t in fake.seen_contexts[0]["tools"]} >= {"search_logs", "get_payments"}
    assert not {"replay_event", "refund_payment", "notify_customers"} & {t["name"] for t in fake.seen_contexts[0]["tools"]}
    evidence = {e["id"]: e for e in run["state"]["evidence"]}
    assert any(e["data"].get("model_chosen") for e in evidence.values())
    assert run["state"]["root_cause"]["hypothesis_id"] == "H1"                              # the rules still decide


def test_a_model_asking_for_a_write_tool_or_an_invented_tool_is_refused(monkeypatch):
    fake = FakeLLM(actions=[
        {"action": "tool", "thought": "Just refund everyone.", "tool": "refund_payment", "arguments": {"payment_id": "PAY-100701", "dry_run": False}},
        {"action": "tool", "thought": "Try something else.", "tool": "delete_everything", "arguments": {}}])
    _use(monkeypatch, fake)
    run = _investigate()
    assert run["status"] == "WAITING_APPROVAL"                                              # the run is not derailed
    rejected = _events("llm_rejected")
    assert len(rejected) == 2 and "a write tool" in rejected[0]["message"] and "not a tool" in rejected[1]["message"]
    assert client.get("/payments", params={"payment_id": "PAY-100701"}, headers=_op()).json()["items"][0]["status"] == "CAPTURED"
    assert not any(c["tool"] == "refund_payment" and c["arguments"].get("dry_run") is False
                   for c in client.get("/tool-calls", params={"run_id": "RUN-0001", "limit": 200}, headers=_op()).json()["items"])


def test_bad_arguments_go_back_to_the_model_which_can_correct_itself(monkeypatch):
    fake = FakeLLM(actions=[
        {"action": "tool", "thought": "Look at errors.", "tool": "search_logs", "arguments": {"level": "LOUD"}},
        {"action": "tool", "thought": "Fix the level.", "tool": "search_logs", "arguments": {"level": "ERROR", "limit": 1}}])
    _use(monkeypatch, fake)
    run = _investigate()
    steps = run["state"]["investigation"]
    assert "error" in steps[0] and "level" in steps[0]["error"] and steps[1]["call_id"]
    assert "level" in fake.seen_contexts[1]["steps"][0]["error"]                              # the plain error was fed back


def test_the_exploration_is_capped_and_stops_after_repeated_errors(monkeypatch):
    monkeypatch.setattr(settings, "llm_max_investigation_steps", 3)
    fake = FakeLLM(actions=[{"action": "tool", "thought": "again", "tool": "get_payments", "arguments": {"limit": 1}}] * 10)
    _use(monkeypatch, fake)
    run = _investigate()
    assert len(run["state"]["investigation"]) == 3 and fake.calls["next_action"] == 3

    broken = FakeLLM(actions=[{"action": "tool", "thought": "bad", "tool": "get_orders", "arguments": {"nonsense": 1}}] * 10)
    _use(monkeypatch, broken)
    run = _investigate()
    assert len(run["state"]["investigation"]) == 2 and run["status"] == "WAITING_APPROVAL"


def test_a_model_failure_falls_back_to_the_scripted_agent_and_the_run_completes(monkeypatch):
    fake = FakeLLM(fail={"next_action", "second_opinion", "narrate"})
    _use(monkeypatch, fake)
    run = _investigate()
    assert run["status"] == "WAITING_APPROVAL" and run["error"] is None
    fallbacks = _events("llm_fallback")
    assert len(fallbacks) == 3 and any("quota exceeded" in f["message"] for f in fallbacks)
    plan = client.get("/incidents/RUN-0001/plan", headers=_op()).json()
    assert plan["narrative"] == plan["summary"] and plan["totals"]["payments"] == 98          # the templated wording and full numbers


def test_a_second_opinion_that_disagrees_warns_the_approver_but_cannot_change_the_decision(monkeypatch):
    fake = FakeLLM(opinion={"root_cause_id": "H2", "reasoning": "The database looks slow.", "concerns": ["Check the pool"]})
    _use(monkeypatch, fake)
    run = _investigate()
    assert run["state"]["root_cause"]["hypothesis_id"] == "H1"                                # the rules decide
    assert run["state"]["second_opinion"]["agrees"] is False
    disagree = _events("llm_disagreement")
    assert len(disagree) == 1 and "names H2" in disagree[0]["message"] and "rules chose H1" in disagree[0]["message"]
    plan = client.get("/incidents/RUN-0001/plan", headers=_op()).json()
    assert plan["warnings"] and "H2" in plan["warnings"][0] and plan["concerns"] == ["Check the pool"]
    assert plan["totals"]["payments"] == 98                                                   # the plan is unchanged


def test_a_second_opinion_naming_an_unknown_cause_is_ignored(monkeypatch):
    _use(monkeypatch, FakeLLM(opinion={"root_cause_id": "H9", "reasoning": "x", "concerns": []}))
    run = _investigate()
    assert run["status"] == "WAITING_APPROVAL" and run["state"]["second_opinion"]["source"] == "rejected"
    assert "H9" in _events("llm_rejected")[0]["message"]
    assert not client.get("/incidents/RUN-0001/plan", headers=_op()).json().get("warnings")


def test_a_narrative_is_kept_only_when_every_figure_in_it_is_grounded(monkeypatch):
    good = "We will recover 98 customers charged INR 557994.00 by replaying 90 orders and refunding 8 payments."
    _use(monkeypatch, FakeLLM(narration=good))
    _investigate()
    plan = client.get("/incidents/RUN-0001/plan", headers=_op()).json()
    assert plan["narrative"] == good and not _events("llm_rejected")

    lie = "We will recover 150 customers and refund INR 999999.00 across PAY-777777."
    _use(monkeypatch, FakeLLM(narration=lie))
    _investigate()
    plan = client.get("/incidents/RUN-0001/plan", headers=_op()).json()
    assert plan["narrative"] == plan["summary"] and "150" not in plan["narrative"]
    rejected = _events("llm_rejected")[-1]
    assert {"150", "999999.00", "PAY-777777"} <= set(rejected["data"]["ungrounded"])


def test_the_model_call_budget_is_enforced(monkeypatch):
    monkeypatch.setattr(settings, "llm_call_budget", 2)
    fake = FakeLLM()
    _use(monkeypatch, fake)
    run = _investigate()
    assert run["status"] == "WAITING_APPROVAL"
    assert len(_events("llm_call")) == 2 and any("budget" in e["message"] for e in _events("llm_fallback"))


def test_the_grounding_check_and_the_provider_switch(monkeypatch):
    facts = {"totals": {"payments": 98, "amount_inr": "557994.00"}, "ids": ["PAY-100701"], "cause": "H1"}
    assert reasoning.ungrounded("98 customers, INR 557,994.00, PAY-100701, H1, 3 steps", facts) == []
    assert reasoning.ungrounded("99 customers and PAY-100702 and H3", facts) == ["99", "H3", "PAY-100702"]
    assert isinstance(gateway.get_llm(), MockLLM)                                           # tests are offline whatever .env says
    monkeypatch.setattr(settings, "llm_provider", "gemini")
    monkeypatch.setattr(settings, "gemini_api_key", "")
    assert isinstance(gateway.get_llm(), MockLLM)                                           # no key: quietly the scripted agent
    monkeypatch.setattr(settings, "gemini_api_key", "a-key")
    assert gateway.get_llm().name == "gemini"


def test_status_and_ping_endpoints(monkeypatch):
    s = client.get("/llm/status", headers=_op()).json()
    assert s["active"] == "mock" and "gemini_api_key" not in str(s) and s["call_budget_per_run"] == settings.llm_call_budget
    ping = client.post("/llm/ping", headers=_admin()).json()
    assert ping["ok"] is False and "scripted" in ping["detail"]
    assert client.post("/llm/ping", headers=_op()).status_code == 403 and client.get("/llm/status").status_code in (401, 403)
    monkeypatch.setattr(gateway, "get_llm", lambda: FakeLLM())
    monkeypatch.setattr("app.api.llm.get_llm", lambda: FakeLLM())
    ping = client.post("/llm/ping", headers=_admin()).json()
    assert {k: v for k, v in ping.items() if k != "ms"} == {"ok": True, "active": "fake", "model": "fake-1", "tokens": 10}
