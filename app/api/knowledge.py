from typing import Literal

from fastapi import APIRouter, Depends, Query

from app.auth.deps import get_current_user
from app.auth.schemas import ErrorResponse
from app.connectors.knowledge import KnowledgeDocument, KnowledgeResult, search_knowledge
from app.db.models import User
from app.rag import store

router = APIRouter(prefix="/knowledge", tags=["Knowledge"])


@router.get(
    "/search",
    response_model=KnowledgeResult,
    responses={401: {"model": ErrorResponse}},
    summary="Search runbooks and past incidents by meaning; every hit is cited",
)
def search(
    query: str = Query(min_length=3, max_length=500),
    doc_type: Literal["runbook", "incident"] | None = Query(None),
    top_k: int = Query(4, ge=1, le=10),
    _: User = Depends(get_current_user),
):
    return search_knowledge(query, doc_type, top_k)


@router.get(
    "/documents",
    response_model=list[KnowledgeDocument],
    responses={401: {"model": ErrorResponse}},
    summary="Every document in the library",
)
def documents(_: User = Depends(get_current_user)):
    return store.list_documents()
