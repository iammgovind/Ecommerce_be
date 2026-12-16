from contextvars import ContextVar

from app.db.models import User

# Set by run_tool so a write tool can record who triggered it without every tool taking a user argument.
current_user: ContextVar[User | None] = ContextVar("current_user", default=None)

# Set by the agent while it works. Tool calls are tagged with it, and write tools are refused until a plan is approved.
current_run: ContextVar[str | None] = ContextVar("current_run", default=None)
writes_allowed: ContextVar[bool] = ContextVar("writes_allowed", default=False)
