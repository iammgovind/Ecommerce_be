"""Creates the MySQL database if missing; with --seed, adds a default admin user (dev only)."""
import sys

from sqlalchemy import create_engine, text

from app.config import settings
from app.db.seed import seed_users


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


if __name__ == "__main__":
    if "--seed" in sys.argv:
        print(f"Created: {seed_users() or 'nothing (already present)'}")
    else:
        create_database()
        print(f"Database {settings.db_name} ready")
