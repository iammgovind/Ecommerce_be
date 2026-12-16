"""A one-shot fault for the self-correction demo. Off until an admin arms it; a reset disarms it."""
import threading

from app.connectors.base import ToolExecutionError

_lock = threading.Lock()
_fault: dict | None = None

KINDS = ("replay_rejected",)


def arm(kind: str, at_call: int) -> dict:
    global _fault
    with _lock:
        _fault = {"kind": kind, "at_call": at_call, "calls_seen": 0}
        return dict(_fault)


def disarm() -> None:
    global _fault
    with _lock:
        _fault = None


def status() -> dict | None:
    with _lock:
        return dict(_fault) if _fault else None


def check_replay(event_id: str) -> None:
    """Called just before a real replay creates its order. Fires once, then disarms itself."""
    global _fault
    with _lock:
        if not _fault or _fault["kind"] != "replay_rejected":
            return
        _fault["calls_seen"] += 1
        if _fault["calls_seen"] != _fault["at_call"]:
            return
        _fault = None
    raise ToolExecutionError(
        f"Replay of {event_id} refused: missing required field cart_id; payload uses cartId (schema 2.0). "
        "Try transform 'cartId_to_cart_id'", 422)
