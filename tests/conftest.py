import pytest

from app.db.seed import seed_deployments, seed_users
from app.db.seed_events import seed_events
from app.db.seed_logs import seed_logs
from app.db.seed_orders import seed_orders
from app.db.seed_payments import seed_payments


@pytest.fixture(scope="session", autouse=True)
def default_data():
    seed_users()
    seed_deployments()
    seed_logs()
    seed_payments()
    seed_orders()
    seed_events()
