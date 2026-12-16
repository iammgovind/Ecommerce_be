"""Semantic index over the agent's lessons (a second Chroma collection next to the knowledge base)."""
from sqlalchemy import select

from app.db.models import Lesson
from app.db.session import SessionLocal
from app.rag.store import _client_instance

COLLECTION = "lessons"
MIN_SCORE = 0.35


def lesson_text(lesson) -> str:
    return f"{lesson.title}. Seen as: {'; '.join(lesson.signals)}. Fixed by: {lesson.what_fixed}"


def _collection():
    return _client_instance().get_or_create_collection(COLLECTION, metadata={"hnsw:space": "cosine"})


def sync_lessons() -> int:
    """Makes the index match the lessons table. Cheap when nothing changed. Returns how many were (re)indexed."""
    with SessionLocal() as db:
        wanted = {l.lesson_id: (lesson_text(l), l) for l in db.scalars(select(Lesson))}
    col = _collection()
    have = col.get()
    existing = dict(zip(have["ids"], have["documents"] or []))
    stale = [i for i in existing if i not in wanted]
    if stale:
        col.delete(ids=stale)
    changed = [i for i, (text, _) in wanted.items() if existing.get(i) != text]
    if changed:
        col.upsert(
            ids=changed,
            documents=[wanted[i][0] for i in changed],
            metadatas=[{"run_id": wanted[i][1].run_id} for i in changed],
        )
    return len(changed)


def search_lessons(query: str, top_k: int = 3) -> list[dict]:
    sync_lessons()
    col = _collection()
    if col.count() == 0:
        return []
    res = col.query(query_texts=[query], n_results=min(top_k, col.count()))
    scored = {i: round(1 - d, 3) for i, d in zip(res["ids"][0], res["distances"][0])}
    with SessionLocal() as db:
        lessons = {l.lesson_id: l for l in db.scalars(select(Lesson).where(Lesson.lesson_id.in_(list(scored))))}
    items = []
    for lesson_id, score in sorted(scored.items(), key=lambda kv: kv[1], reverse=True):
        if score < MIN_SCORE or lesson_id not in lessons:
            continue
        l = lessons[lesson_id]
        items.append({"lesson_id": l.lesson_id, "run_id": l.run_id, "title": l.title, "root_cause_id": l.root_cause_id,
                      "root_cause": l.root_cause, "what_fixed": l.what_fixed, "tricky": l.tricky, "score": score})
    return items
