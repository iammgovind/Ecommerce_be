from app.db.migrate import run_migrations
from app.db.session import SessionLocal
from app.db.models import IncidentRun, RunStatus
from sqlalchemy import text

run_migrations()

db = SessionLocal()
try:
    # Fix any run whose plan was rejected but status was incorrectly set to COMPLETED
    runs = db.query(IncidentRun).filter(IncidentRun.status == RunStatus.COMPLETED).all()
    fixed = 0
    for run in runs:
        plan = run.state.get("plan", {})
        if plan.get("status") == "REJECTED":
            run.status = RunStatus.REJECTED
            fixed += 1
            print(f"Fixed {run.run_id}: COMPLETED -> REJECTED")
    db.commit()
    print(f"Done. Fixed {fixed} run(s).")
finally:
    db.close()
