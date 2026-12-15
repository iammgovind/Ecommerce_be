"""Creates the MySQL database if missing; with --seed, adds a default admin user (dev only)."""
import sys

from sqlalchemy import create_engine, select, text

from app.auth.security import hash_password
from app.config import settings
from app.db.models import Role, User
from app.db.session import SessionLocal

ADMIN_EMAIL = "admin@example.com"
ADMIN_PASSWORD = "Admin12345"


def create_database() -> None:
    engine = create_engine(settings.server_url)
    with engine.connect() as conn:
        conn.execute(
            text(
                f"CREATE DATABASE IF NOT EXISTS `{settings.db_name}` "
                "CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"
            )
        )
        conn.commit()


def seed_admin() -> None:
    with SessionLocal() as db:
        if db.scalar(select(User).where(User.email == ADMIN_EMAIL)):
            return
        db.add(
            User(
                email=ADMIN_EMAIL,
                full_name="Demo Admin",
                password_hash=hash_password(ADMIN_PASSWORD),
                role=Role.ADMIN,
            )
        )
        db.commit()


if __name__ == "__main__":
    if "--seed" in sys.argv:
        seed_admin()
        print(f"Seeded admin {ADMIN_EMAIL}")
    else:
        create_database()
        print(f"Database {settings.db_name} ready")
