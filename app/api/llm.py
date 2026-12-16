import time

from fastapi import APIRouter, Depends
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.auth.deps import get_current_user, require_roles
from app.auth.schemas import ErrorResponse
from app.config import settings
from app.db.models import Role, RunEvent, User
from app.db.session import get_db
from app.llm.gateway import LLMError, get_llm

router = APIRouter(prefix="/llm", tags=["LLM"])


@router.get("/status", responses={401: {"model": ErrorResponse}}, summary="Which model layer is active (the key is never shown)")
def status(_: User = Depends(get_current_user), db: Session = Depends(get_db)):
    llm = get_llm()
    events = {t: n for t, n in db.execute(select(RunEvent.type, func.count()).where(
        RunEvent.type.in_(["llm_call", "llm_fallback", "llm_rejected", "llm_disagreement"])).group_by(RunEvent.type)).all()}
    return {"configured_provider": settings.llm_provider, "active": llm.name, "key_configured": bool(settings.gemini_api_key),
            "model": settings.gemini_model if llm.is_real else None,
            "fallback_models": [m.strip() for m in settings.gemini_fallback_models.split(",") if m.strip()] if llm.is_real else [],
            "call_budget_per_run": settings.llm_call_budget, "max_investigation_steps": settings.llm_max_investigation_steps,
            "events": {k: events.get(k, 0) for k in ("llm_call", "llm_fallback", "llm_rejected", "llm_disagreement")},
            "note": "gemini needs LLM_PROVIDER=gemini and GEMINI_API_KEY in .env; otherwise the scripted agent runs"}


@router.post("/ping", responses={401: {"model": ErrorResponse}, 403: {"model": ErrorResponse}},
             summary="One tiny live call to check the model works (ADMIN)")
def ping(_: User = Depends(require_roles(Role.ADMIN))):
    llm = get_llm()
    if not llm.is_real:
        return {"ok": False, "active": llm.name, "detail": "The scripted agent is active; set LLM_PROVIDER=gemini and a key"}
    started = time.monotonic()
    try:
        answer = llm.second_opinion({"hypotheses": [{"id": "H1", "statement": "ping", "confidence": 1.0, "verdict": "SUPPORTED",
                                                     "for": ["ping"], "against": []}], "evidence": ["ping"]})
    except LLMError as exc:
        return {"ok": False, "active": llm.name, "detail": str(exc)}
    return {"ok": True, "active": llm.name, "model": answer["_meta"].get("model"), "ms": int((time.monotonic() - started) * 1000),
            "tokens": answer["_meta"].get("tokens")}
