import time

from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.connectors.base import Tool, ToolExecutionError
from app.connectors.context import current_run, current_user, writes_allowed
from app.connectors.deployments import GET_DEPLOYMENT_DIFF, LIST_DEPLOYMENTS
from app.connectors.events import GET_EVENTS
from app.connectors.incidents import CREATE_INCIDENT_REPORT, UPDATE_INCIDENT_REPORT
from app.connectors.knowledge import SEARCH_KNOWLEDGE
from app.connectors.logs import SEARCH_LOGS
from app.connectors.memory import SEARCH_MEMORY
from app.connectors.notify import NOTIFY_CUSTOMERS
from app.connectors.orders import GET_ORDERS
from app.connectors.payments import GET_PAYMENTS
from app.connectors.refund import REFUND_PAYMENT
from app.connectors.replay import REPLAY_EVENT
from app.db.models import ToolCall, ToolCallStatus, User

TOOLS: dict[str, Tool] = {
    t.name: t
    for t in [
        SEARCH_LOGS, LIST_DEPLOYMENTS, GET_DEPLOYMENT_DIFF, GET_PAYMENTS, GET_ORDERS, GET_EVENTS,
        REPLAY_EVENT, REFUND_PAYMENT, CREATE_INCIDENT_REPORT, UPDATE_INCIDENT_REPORT, NOTIFY_CUSTOMERS,
        SEARCH_KNOWLEDGE, SEARCH_MEMORY,
    ]
}


class ToolNotFound(Exception):
    pass


class ToolArgumentError(Exception):
    def __init__(self, call_id: int, errors: list[str]):
        self.call_id = call_id
        self.errors = errors


def _record(db: Session, tool: Tool, arguments: dict, user: User, status, started: float, summary=None, error=None) -> ToolCall:
    call = ToolCall(
        tool=tool.name,
        kind=tool.kind,
        arguments=arguments,
        status=status,
        result_summary=summary,
        error=error,
        duration_ms=int((time.perf_counter() - started) * 1000),
        caller_id=user.id,
        caller_email=user.email,
        run_id=current_run.get(),
    )
    db.add(call)
    db.commit()
    return call


def run_tool(db: Session, user: User, name: str, arguments: dict) -> dict:
    """Validates the arguments, runs the tool and records the call (successful or not)."""
    tool = TOOLS.get(name)
    if not tool:
        raise ToolNotFound(name)
    started = time.perf_counter()

    if tool.kind == "write" and current_run.get() and not writes_allowed.get() and arguments.get("dry_run", True) is not True:
        message = f"Tool '{name}' changes data and is blocked until a human approves a plan"
        _record(db, tool, arguments, user, ToolCallStatus.ERROR, started, error=message)
        raise ToolExecutionError(message, 403)

    try:
        args = tool.input_model.model_validate(arguments)
    except ValidationError as exc:
        errors = [f"{'.'.join(str(p) for p in e['loc']) or 'arguments'}: {e['msg']}" for e in exc.errors()]
        call = _record(db, tool, arguments, user, ToolCallStatus.ERROR, started, error="; ".join(errors)[:1000])
        raise ToolArgumentError(call.id, errors)

    token = current_user.set(user)
    try:
        result = tool.handler(db, args).model_dump(mode="json")
    except ToolExecutionError as exc:
        db.rollback()
        _record(db, tool, arguments, user, ToolCallStatus.ERROR, started, error=exc.message[:1000])
        raise
    except Exception as exc:
        db.rollback()
        _record(db, tool, arguments, user, ToolCallStatus.ERROR, started, error=f"{type(exc).__name__}: {exc}"[:1000])
        raise
    finally:
        current_user.reset(token)

    # Any writes made by the handler commit here, in the same transaction as the call record.
    call = _record(db, tool, arguments, user, ToolCallStatus.OK, started, summary=tool.summarize(result)[:500])
    return {"call_id": call.id, "tool": tool.name, "status": "OK", "duration_ms": call.duration_ms, "result": result}
