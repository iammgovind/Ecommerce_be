import pytest

from app.db.seed import seed_users


@pytest.fixture(scope="session", autouse=True)
def default_users():
    seed_users()
