from sqlalchemy import select

from app.auth.security import hash_password
from app.db.models import Role, User
from app.db.session import SessionLocal

ADMIN_EMAIL = "admin@example.com"
ADMIN_PASSWORD = "Admin12345"
OPERATOR_EMAIL = "operator@example.com"
OPERATOR_PASSWORD = "Operator12345"

DEFAULT_USERS = [
    (ADMIN_EMAIL, "Demo Admin", ADMIN_PASSWORD, Role.ADMIN),
    (OPERATOR_EMAIL, "Demo Operator", OPERATOR_PASSWORD, Role.OPERATOR),
]


def seed_users() -> list[str]:
    """Creates any missing default users. Returns the emails that were created."""
    created = []
    with SessionLocal() as db:
        for email, name, password, role in DEFAULT_USERS:
            if not db.scalar(select(User).where(User.email == email)):
                db.add(User(email=email, full_name=name, password_hash=hash_password(password), role=role))
                created.append(email)
        db.commit()
    return created
