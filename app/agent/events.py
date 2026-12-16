from sqlalchemy import select
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from app.db.models import IncidentRun, RunEvent, RunStatus, utcnow


def emit(db: Session, run_id: str, type_: str, message: str, step: str | None = None,
         data: dict | None = None, tool_call_id: int | None = None) -> RunEvent:
    event = RunEvent(run_id=run_id, type=type_, step=step, message=message[:1000], data=data or {},
                     tool_call_id=tool_call_id)
    db.add(event)
    db.commit()
    return event


def save_state(db: Session, run: IncidentRun, state: dict, step: str | None = None, status: RunStatus | None = None,
               error: str | None = None) -> None:
    run.state = state
    flag_modified(run, "state")  # the dict is often edited in place and re-assigned; force the write
    if step is not None:
        run.current_step = step
    if status is not None:
        run.status = status
    if error is not None:
        run.error = error[:1000]
    run.updated_at = utcnow()
    db.commit()


def next_run_id(db: Session) -> str:
    last = db.scalar(select(IncidentRun.run_id).order_by(IncidentRun.run_id.desc()).limit(1))
    return f"RUN-{(int(last.split('-')[1]) + 1) if last else 1:04d}"
