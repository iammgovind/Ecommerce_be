import hashlib
import re
from pathlib import Path

import truststore

truststore.inject_into_ssl()  # lets the one-time model download work behind a corporate proxy

import chromadb  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
KNOWLEDGE_DIR = ROOT / "app" / "data" / "knowledge"
STORE_DIR = ROOT / "chroma_store"
COLLECTION = "knowledge"
MIN_SCORE = 0.25
DOC_TYPES = {"runbooks": "runbook", "incidents": "incident"}

_client = None


def _client_instance():
    global _client
    if _client is None:
        _client = chromadb.PersistentClient(path=str(STORE_DIR))
    return _client


def _collection():
    return _client_instance().get_or_create_collection(COLLECTION, metadata={"hnsw:space": "cosine"})


def load_chunks() -> list[dict]:
    """Splits every markdown file by its ## sections; the document title travels with each chunk."""
    chunks = []
    for folder, doc_type in DOC_TYPES.items():
        for path in sorted((KNOWLEDGE_DIR / folder).glob("*.md")):
            text = path.read_text(encoding="utf-8")
            heading = re.match(r"#\s+(.+)", text)
            title = heading.group(1).strip() if heading else path.stem
            doc_id = path.stem
            if doc_type == "incident":
                title = re.sub(r"^INC-\d{4}-\d+:\s*", "", title)
            parts = re.split(r"^##\s+", text, flags=re.M)[1:]
            for n, part in enumerate(parts):
                section, _, body = part.partition("\n")
                chunks.append(dict(
                    id=f"{doc_id}#{n}", doc_id=doc_id, doc_type=doc_type, title=title,
                    section=section.strip(), source=f"{folder}/{path.name}",
                    text=body.strip(), embed_text=f"{title}. {section.strip()}. {body.strip()}",
                ))
    return chunks


def _fingerprint(chunks: list[dict]) -> str:
    return hashlib.sha256("".join(c["id"] + c["embed_text"] for c in chunks).encode()).hexdigest()


def index_knowledge() -> int:
    """(Re)builds the index only if the documents changed. Returns the number of chunks indexed (0 if unchanged)."""
    chunks = load_chunks()
    digest = _fingerprint(chunks)
    col = _collection()
    if col.metadata and col.metadata.get("digest") == digest and col.count() == len(chunks):
        return 0
    existing = col.get()["ids"]
    if existing:
        col.delete(ids=existing)
    col.add(
        ids=[c["id"] for c in chunks],
        documents=[c["embed_text"] for c in chunks],
        metadatas=[{k: c[k] for k in ("doc_id", "doc_type", "title", "section", "source", "text")} for c in chunks],
    )
    col.modify(metadata={"digest": digest})
    return len(chunks)


def search(query: str, doc_type: str | None = None, top_k: int = 4) -> list[dict]:
    col = _collection()
    if col.count() == 0:
        index_knowledge()
    res = col.query(query_texts=[query], n_results=top_k, where={"doc_type": doc_type} if doc_type else None)
    items = []
    for meta, dist in zip(res["metadatas"][0], res["distances"][0]):
        score = round(1 - dist, 3)
        if score >= MIN_SCORE:
            items.append({**{k: meta[k] for k in ("doc_id", "doc_type", "title", "section", "source", "text")}, "score": score})
    return items


def list_documents() -> list[dict]:
    docs: dict[str, dict] = {}
    for c in load_chunks():
        d = docs.setdefault(c["doc_id"], dict(doc_id=c["doc_id"], doc_type=c["doc_type"], title=c["title"],
                                              source=c["source"], chunks=0))
        d["chunks"] += 1
    return list(docs.values())
