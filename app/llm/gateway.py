"""The model layer. Three tasks, one interface: choose the next read tool, give a second opinion, write a grounded narrative.

`mock` is deterministic and offline (the scripted agent). `gemini` calls Google's Gemini API over plain HTTPS.
Anything the model returns is only a proposal: app/agent/reasoning.py validates it before it is used.
"""
import json
import re
import threading
import time
from typing import Any

import httpx
import truststore

from app.config import settings

truststore.inject_into_ssl()

API = "https://generativelanguage.googleapis.com/v1beta/models"
RETRY_NEXT_MODEL = {404, 429, 500, 502, 503, 504}

SYSTEM = (
    "You are the reasoning engine of an incident-response agent for an e-commerce company. "
    "You only propose; plain code validates everything you say and a human approves any change. "
    "You may only use the read tools you are shown. Never invent ids, numbers or amounts: use only what the facts contain. "
    "Reply with a single JSON object and nothing else."
)


class LLMError(Exception):
    """The model could not be used for this call (network, quota, or an unusable answer)."""


class MockLLM:
    """The scripted agent: deterministic and offline. It never explores on its own and agrees with the rules."""

    name, is_real = "mock", False

    def next_action(self, ctx: dict) -> dict:
        return {"thought": "The scripted evidence gathering already covers the required checks.", "action": "done",
                "summary": "No extra exploration needed.", "_meta": {}}

    def second_opinion(self, ctx: dict) -> dict:
        top = max(ctx["hypotheses"], key=lambda h: h["confidence"])
        return {"root_cause_id": top["id"], "reasoning": f"{top['id']} has the strongest evidence ({top['confidence']}).",
                "concerns": [], "_meta": {}}

    def narrate(self, kind: str, facts: dict) -> dict:
        return {"text": None, "_meta": {}}              # None means: use the templated wording


class GeminiLLM:
    name, is_real = "gemini", True
    _lock = threading.Lock()
    _last_call = 0.0

    def __init__(self, key: str):
        self.key = key

    def _models(self) -> list[str]:
        extra = [m.strip() for m in settings.gemini_fallback_models.split(",") if m.strip()]
        return [settings.gemini_model, *[m for m in extra if m != settings.gemini_model]]

    def _json(self, prompt: str) -> dict:
        body = {"systemInstruction": {"parts": [{"text": SYSTEM}]},
                "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                "generationConfig": {"responseMimeType": "application/json", "temperature": 0.2, "maxOutputTokens": 4096}}
        last = "no model answered"
        for model in self._models():
            with self._lock:                                # stay inside the free-tier rate limits
                wait = settings.llm_min_interval_seconds - (time.monotonic() - GeminiLLM._last_call)
                if wait > 0:
                    time.sleep(wait)
                GeminiLLM._last_call = time.monotonic()
            started = time.monotonic()
            try:
                r = httpx.post(f"{API}/{model}:generateContent", headers={"x-goog-api-key": self.key}, json=body,
                               timeout=settings.llm_timeout_seconds)
            except httpx.HTTPError as exc:
                last = f"{model}: {type(exc).__name__}"
                continue
            if r.status_code in RETRY_NEXT_MODEL:
                last = f"{model}: HTTP {r.status_code}"
                continue
            if r.status_code != 200:
                raise LLMError(f"{model}: HTTP {r.status_code} {self._error(r)}")
            try:
                data = r.json()
                text = "".join(p.get("text", "") for p in data["candidates"][0]["content"]["parts"] if not p.get("thought"))
                parsed = _parse_json(text)
            except (KeyError, IndexError, ValueError, TypeError) as exc:
                raise LLMError(f"{model}: unusable answer ({type(exc).__name__})")
            usage = data.get("usageMetadata", {})
            parsed["_meta"] = {"model": model, "ms": int((time.monotonic() - started) * 1000),
                               "tokens": usage.get("totalTokenCount", 0)}
            return parsed
        raise LLMError(last)

    @staticmethod
    def _error(r: httpx.Response) -> str:
        try:
            return r.json()["error"]["message"][:120]
        except Exception:
            return ""

    def next_action(self, ctx: dict) -> dict:
        prompt = (
            "TASK: investigate why customers are charged but no order exists. Decide the single next step.\n"
            f"ALERT: {ctx['alert']}\nSYMPTOM: {ctx['symptom']}\n"
            f"EVIDENCE SO FAR: {json.dumps(ctx['evidence'])}\n"
            f"YOUR STEPS SO FAR: {json.dumps(ctx['steps'])}\n"
            f"READ TOOLS YOU MAY USE: {json.dumps(ctx['tools'])}\n"
            f"STEPS LEFT: {ctx['steps_left']}\n"
            'Reply as JSON: {"thought": "<one or two sentences>", "action": "tool" or "done", '
            '"tool": "<tool name or null>", "arguments": {<tool arguments or {}>}, "summary": "<what you learned, when done>"}.\n'
            "Prefer a check that could DISPROVE a suspicion. Say done when more calls would not change the picture.")
        return self._json(prompt)

    def second_opinion(self, ctx: dict) -> dict:
        prompt = (
            "TASK: give an independent second opinion on the root cause. The rules scored these hypotheses from tool evidence.\n"
            f"HYPOTHESES: {json.dumps(ctx['hypotheses'])}\nKEY EVIDENCE: {json.dumps(ctx['evidence'])}\n"
            'Reply as JSON: {"root_cause_id": "H1".."H5", "reasoning": "<2-3 sentences using only the facts above>", '
            '"concerns": ["<anything a human approver should double check>"]}.')
        return self._json(prompt)

    def narrate(self, kind: str, facts: dict) -> dict:
        what = {"plan": "a short plain-English summary of the recovery plan for the approver (3-4 sentences)",
                "report": "a short executive summary of the incident outcome for a business reader (3-4 sentences)"}[kind]
        prompt = (f"TASK: write {what}. Use ONLY the facts below; every number and id you write must appear in them.\n"
                  f"FACTS: {json.dumps(facts)}\nReply as JSON: {{\"text\": \"<the summary>\"}}.")
        return self._json(prompt)


def _parse_json(text: str) -> dict:
    text = text.strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    parsed = json.loads(text)
    if not isinstance(parsed, dict):
        raise ValueError("not a JSON object")
    return parsed


def get_llm() -> Any:
    """The configured provider. Without a key, gemini quietly degrades to the scripted agent."""
    if settings.llm_provider == "gemini" and settings.gemini_api_key:
        return GeminiLLM(settings.gemini_api_key)
    return MockLLM()
