from fastapi.testclient import TestClient

from app.main import app
from app.rag import store

client = TestClient(app)


def _h():
    token = client.post(
        "/auth/login", json={"email": "operator@example.com", "password": "Operator12345"}
    ).json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def _search(**params):
    r = client.get("/knowledge/search", params=params, headers=_h())
    assert r.status_code == 200, r.text
    return r.json()


def test_documents_and_index():
    docs = client.get("/knowledge/documents", headers=_h()).json()
    assert len(docs) == 11
    assert sum(d["doc_type"] == "runbook" for d in docs) == 5 and sum(d["doc_type"] == "incident" for d in docs) == 6
    assert store.index_knowledge() == 0 and store._collection().count() == sum(d["chunks"] for d in docs)


def test_close_match_ranks_first_with_citation():
    r = _search(query="orders missing after a field was renamed in an event", top_k=3)
    top = r["items"][0]
    assert top["doc_id"] == "INC-2025-031" and top["source"] == "incidents/INC-2025-031.md"
    assert top["section"] and top["text"] and 0.25 <= top["score"] <= 1
    assert [i["score"] for i in r["items"]] == sorted((i["score"] for i in r["items"]), reverse=True)


def test_misleading_incident_only_wins_for_a_database_question():
    db = _search(query="payments captured but orders delayed because database slow", top_k=2)
    assert db["items"][0]["doc_id"] == "INC-2025-044"
    schema = _search(query="consumer rejects events missing required field cart_id", top_k=3)
    assert "INC-2025-044" not in [i["doc_id"] for i in schema["items"]][:2]


def test_filters_and_irrelevant_questions():
    runbooks = _search(query="how do I decide between refund and replay", doc_type="runbook")
    assert runbooks["items"][0]["doc_id"] == "replay-vs-refund" and {i["doc_type"] for i in runbooks["items"]} == {"runbook"}
    assert {i["doc_type"] for i in _search(query="refund customers twice", doc_type="incident")["items"]} == {"incident"}
    assert _search(query="best pizza recipe")["total"] == 0


def test_tool_matches_rest_and_validates():
    args = {"query": "refund when payload expired", "top_k": 2}
    tool = client.post("/tools/call", json={"tool": "search_knowledge", "arguments": args}, headers=_h())
    assert tool.status_code == 200 and tool.json()["result"] == _search(**args)
    line = client.get("/tool-calls", params={"tool": "search_knowledge"}, headers=_h()).json()["items"][0]
    assert line["result_summary"].startswith("2 chunks")
    bad = client.post("/tools/call", json={"tool": "search_knowledge", "arguments": {"query": "x", "top_k": 99}}, headers=_h())
    assert bad.status_code == 422
    assert client.get("/knowledge/search", params={"query": "ab"}, headers=_h()).status_code == 422
    assert client.get("/knowledge/search", params={"query": "abc def", "doc_type": "memo"}, headers=_h()).status_code == 422
    assert client.get("/knowledge/search", params={"query": "abc def"}).status_code in (401, 403)
