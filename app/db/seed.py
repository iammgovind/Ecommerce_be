from datetime import timedelta

from sqlalchemy import select

from app.auth.security import hash_password
from app.db.models import Deployment, DeploymentStatus, Role, User
from app.db.session import SessionLocal
from app.scenario import RELEASE_TIME

ADMIN_EMAIL = "admin@example.com"
ADMIN_PASSWORD = "Admin12345"
OPERATOR_EMAIL = "operator@example.com"
OPERATOR_PASSWORD = "Operator12345"

DEFAULT_USERS = [
    (ADMIN_EMAIL, "Demo Admin", ADMIN_PASSWORD, Role.ADMIN),
    (OPERATOR_EMAIL, "Demo Operator", OPERATOR_PASSWORD, Role.OPERATOR),
]

def _diff(files=(), config=(), schema=()):
    return {
        "files_changed": [dict(path=p, additions=a, deletions=d) for p, a, d in files],
        "config_changes": [dict(key=k, old=o, new=n) for k, o, n in config],
        "schema_changes": [dict(event=e, change=c, from_version=f, to_version=t) for e, c, f, t in schema],
    }


# The synthetic "CI/CD history". Only checkout v2.14.0 is the culprit; the rest are harmless noise.
# DB_POOL_SIZE in its diff is a red herring that points at the unrelated database slowdown.
DEPLOYMENTS = [
    ("checkout", "v2.12.0", timedelta(days=-6, hours=-1), "priya.s", "Cart page performance tuning",
     ["Lazy-load product images in cart"],
     _diff(files=[("cart/ImageLoader.js", 18, 2)], config=[("LAZY_LOAD_IMAGES", "false", "true")])),
    ("payment-gateway", "v5.3.1", timedelta(days=-4, hours=-3), "arjun.k", "Gateway SDK security patch",
     ["Upgraded payment SDK to 5.3.1"],
     _diff(files=[("requirements.txt", 1, 1), ("sdk/client.py", 5, 2)])),
    ("order-service", "v3.8.0", timedelta(days=-3), "meera.r", "Order history pagination",
     ["Added pagination to order history endpoint"],
     _diff(files=[("orders/api/history.py", 40, 6)], config=[("ORDER_HISTORY_PAGE_SIZE", "none", "20")])),
    ("checkout", "v2.13.2", timedelta(days=-1, hours=8, minutes=30), "priya.s", "Banner text fix",
     ["Updated homepage banner copy"],
     _diff(files=[("templates/home_banner.html", 3, 3)])),
    ("checkout", "v2.14.0", timedelta(0), "release-bot", "Payment event payload format changed",
     ["Renamed event field cart_id to cartId", "Reduced order-service call timeout from 5s to 2s"],
     _diff(
         files=[
             ("checkout/events/payment_captured.py", 12, 4),
             ("tests/test_payment_event.py", 20, 3),
             ("CHANGELOG.md", 2, 0),
         ],
         config=[("ORDER_SERVICE_TIMEOUT", "5s", "2s"), ("DB_POOL_SIZE", "20", "30")],
         schema=[("payments.captured", "field renamed: cart_id -> cartId", "1.0", "2.0")],
     )),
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


def build_deployments() -> list[dict]:
    return [
        dict(
            service=service,
            version=version,
            deployed_at=RELEASE_TIME + offset,
            deployed_by=by,
            status=DeploymentStatus.SUCCESS,
            summary=summary,
            changes=changes,
            diff=diff,
        )
        for service, version, offset, by, summary, changes, diff in DEPLOYMENTS
    ]


def seed_deployments() -> int:
    """Creates any missing synthetic releases and fills in missing diffs. Returns how many were created."""
    created = 0
    with SessionLocal() as db:
        for row in build_deployments():
            existing = db.scalar(
                select(Deployment).where(Deployment.service == row["service"], Deployment.version == row["version"])
            )
            if existing:
                if existing.diff is None:
                    existing.diff = row["diff"]
                continue
            db.add(Deployment(**row))
            created += 1
        db.commit()
    return created
