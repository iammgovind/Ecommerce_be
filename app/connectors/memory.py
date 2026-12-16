from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.connectors.base import Tool
from app.rag import lessons as lesson_index


class MemoryHit(BaseModel):
    lesson_id: str
    run_id: str
    title: str
    root_cause_id: str
    root_cause: str
    what_fixed: str
    tricky: list[str]
    score: float


class MemoryResult(BaseModel):
    query: str
    total: int
    items: list[MemoryHit]


def search_memory(query: str, top_k: int) -> MemoryResult:
    items = lesson_index.search_lessons(query, top_k)
    return MemoryResult(query=query, total=len(items), items=items)


class SearchMemoryInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str = Field(min_length=3, max_length=500, description="What is being seen now, in plain words")
    top_k: int = Field(3, ge=1, le=5)


SEARCH_MEMORY = Tool(
    name="search_memory",
    description="Search the lessons the agent saved from earlier incidents by meaning. Returns similar past incidents with "
    "their cause, the fix and what was tricky, ranked by a 0 to 1 score. A match is only a lead for what to check first: "
    "it never proves the cause, so every check must still be run against today's evidence.",
    kind="read",
    input_model=SearchMemoryInput,
    handler=lambda db, a: search_memory(a.query, a.top_k),
    summarize=lambda r: f"{r['total']} similar past incidents" + (": " + ", ".join(i["lesson_id"] for i in r["items"]) if r["items"] else ""),
)
