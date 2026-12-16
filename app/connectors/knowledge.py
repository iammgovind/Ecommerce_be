from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.connectors.base import Tool
from app.rag import store


class KnowledgeHit(BaseModel):
    doc_id: str
    doc_type: Literal["runbook", "incident"]
    title: str
    section: str
    source: str
    score: float
    text: str


class KnowledgeResult(BaseModel):
    query: str
    total: int
    items: list[KnowledgeHit]


class KnowledgeDocument(BaseModel):
    doc_id: str
    doc_type: Literal["runbook", "incident"]
    title: str
    source: str
    chunks: int


def search_knowledge(query: str, doc_type: str | None, top_k: int) -> KnowledgeResult:
    items = store.search(query, doc_type, top_k)
    return KnowledgeResult(query=query, total=len(items), items=items)


class SearchKnowledgeInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str = Field(min_length=3, max_length=500, description="The question in plain words")
    doc_type: Literal["runbook", "incident"] | None = Field(None, description="Only runbooks or only past incidents")
    top_k: int = Field(4, ge=1, le=10)


SEARCH_KNOWLEDGE = Tool(
    name="search_knowledge",
    description="Search the runbooks and past incident post-mortems by meaning. Returns cited chunks (doc id, section, "
    "source) ranked by relevance score from 0 to 1. Use it to find the procedure for a situation and whether a similar "
    "incident happened before. A similar-looking incident may have a different cause, so check it against the evidence.",
    kind="read",
    input_model=SearchKnowledgeInput,
    handler=lambda db, a: search_knowledge(a.query, a.doc_type, a.top_k),
    summarize=lambda r: f"{r['total']} chunks" + (": " + ", ".join(dict.fromkeys(i["doc_id"] for i in r["items"])) if r["items"] else ""),
)
