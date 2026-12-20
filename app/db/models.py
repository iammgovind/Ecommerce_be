import enum
from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import JSON, Boolean, DateTime, Enum, Integer, Numeric, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db.session import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Role(str, enum.Enum):
    ADMIN = "ADMIN"
    OPERATOR = "OPERATOR"
    VIEWER = "VIEWER"


class RunStatus(str, enum.Enum):
    RUNNING = "RUNNING"
    WAITING_APPROVAL = "WAITING_APPROVAL"
    APPROVED = "APPROVED"
    EXECUTING = "EXECUTING"
    EXECUTED = "EXECUTED"
    STOPPED = "STOPPED"
    COMPLETED = "COMPLETED"
    REJECTED = "REJECTED"
    FAILED = "FAILED"


class Lesson(Base):
    """Long-term memory: what the agent learned from a finished incident. Survives a data reset."""

    __tablename__ = "lessons"

    lesson_id: Mapped[str] = mapped_column(String(20), primary_key=True)
    run_id: Mapped[str] = mapped_column(String(20), index=True)
    title: Mapped[str] = mapped_column(String(300))
    root_cause_id: Mapped[str] = mapped_column(String(10), index=True)
    root_cause: Mapped[str] = mapped_column(String(500))
    signals: Mapped[list] = mapped_column(JSON, default=list)
    what_fixed: Mapped[str] = mapped_column(String(1000))
    tricky: Mapped[list] = mapped_column(JSON, default=list)
    approved_by: Mapped[str | None] = mapped_column(String(255), nullable=True)
    outcome: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)


class Approval(Base):
    """Every human decision on a plan: who, when, what, and which exact plan version and hash."""

    __tablename__ = "approvals"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_id: Mapped[str] = mapped_column(String(20), index=True)
    decision: Mapped[str] = mapped_column(String(10), index=True)
    plan_version: Mapped[int] = mapped_column(Integer)
    plan_hash: Mapped[str] = mapped_column(String(64))
    actor_id: Mapped[int] = mapped_column(Integer)
    actor_email: Mapped[str] = mapped_column(String(255))
    comment: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    details: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)


class IncidentRun(Base):
    """One investigation by the agent. `state` is its notebook, saved after every step."""

    __tablename__ = "incident_runs"

    run_id: Mapped[str] = mapped_column(String(20), primary_key=True)
    alert: Mapped[str] = mapped_column(String(1000))
    status: Mapped[RunStatus] = mapped_column(Enum(RunStatus), index=True, default=RunStatus.RUNNING)
    current_step: Mapped[str | None] = mapped_column(String(40), nullable=True)
    state: Mapped[dict] = mapped_column(JSON, default=dict)
    error: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    started_by_id: Mapped[int] = mapped_column(Integer)
    started_by: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class RunEvent(Base):
    """One thing that happened during a run: the live timeline and the observability record."""

    __tablename__ = "run_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_id: Mapped[str] = mapped_column(String(20), index=True)
    type: Mapped[str] = mapped_column(String(30), index=True)
    step: Mapped[str | None] = mapped_column(String(40), nullable=True)
    message: Mapped[str] = mapped_column(String(1000))
    data: Mapped[dict] = mapped_column(JSON, default=dict)
    tool_call_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class NotificationTemplate(str, enum.Enum):
    ORDER_RECOVERED = "ORDER_RECOVERED"
    REFUND_ISSUED = "REFUND_ISSUED"


class Notification(Base):
    """The dummy outbox: a message that would have been emailed to a customer. Nothing is actually sent."""

    __tablename__ = "notifications"
    __table_args__ = (UniqueConstraint("payment_id", "template", name="uq_notification_payment_template"),)

    notification_id: Mapped[str] = mapped_column(String(20), primary_key=True)
    payment_id: Mapped[str] = mapped_column(String(30), index=True)
    customer_email: Mapped[str] = mapped_column(String(255), index=True)
    channel: Mapped[str] = mapped_column(String(10), default="EMAIL")
    template: Mapped[NotificationTemplate] = mapped_column(Enum(NotificationTemplate), index=True)
    subject: Mapped[str] = mapped_column(String(200))
    body: Mapped[str] = mapped_column(String(2000))
    incident_ref: Mapped[str | None] = mapped_column(String(20), nullable=True, index=True)
    created_by: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)


class IncidentSeverity(str, enum.Enum):
    SEV1 = "SEV1"
    SEV2 = "SEV2"
    SEV3 = "SEV3"


class IncidentStatus(str, enum.Enum):
    OPEN = "OPEN"
    MITIGATED = "MITIGATED"
    RESOLVED = "RESOLVED"


class IncidentReport(Base):
    """The (synthetic) ticket tracking an incident from creation to resolution."""

    __tablename__ = "incident_reports"

    incident_ref: Mapped[str] = mapped_column(String(20), primary_key=True)
    incident_key: Mapped[str] = mapped_column(String(120), unique=True)
    title: Mapped[str] = mapped_column(String(200))
    severity: Mapped[IncidentSeverity] = mapped_column(Enum(IncidentSeverity), index=True)
    status: Mapped[IncidentStatus] = mapped_column(Enum(IncidentStatus), index=True, default=IncidentStatus.OPEN)
    summary: Mapped[str] = mapped_column(String(2000))
    root_cause: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    impact: Mapped[dict] = mapped_column(JSON, default=dict)
    actions_taken: Mapped[list] = mapped_column(JSON, default=list)
    recommendations: Mapped[list] = mapped_column(JSON, default=list)
    timeline: Mapped[list] = mapped_column(JSON, default=list)
    created_by: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class IdempotencyKey(Base):
    """One row per completed write action. A repeated action finds its key and does nothing."""

    __tablename__ = "idempotency_keys"

    key: Mapped[str] = mapped_column(String(120), primary_key=True)
    action: Mapped[str] = mapped_column(String(40), index=True)
    target: Mapped[str] = mapped_column(String(60), index=True)
    request: Mapped[dict] = mapped_column(JSON, default=dict)
    result: Mapped[dict] = mapped_column(JSON, default=dict)
    caller_email: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)


class ToolCallStatus(str, enum.Enum):
    OK = "OK"
    ERROR = "ERROR"


class ToolCall(Base):
    """Every tool invocation: the audit and trace record."""

    __tablename__ = "tool_calls"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tool: Mapped[str] = mapped_column(String(60), index=True)
    kind: Mapped[str] = mapped_column(String(10))
    arguments: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[ToolCallStatus] = mapped_column(Enum(ToolCallStatus), index=True)
    result_summary: Mapped[str | None] = mapped_column(String(500), nullable=True)
    error: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    duration_ms: Mapped[int] = mapped_column(Integer, default=0)
    caller_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    caller_email: Mapped[str | None] = mapped_column(String(255), nullable=True)
    run_id: Mapped[str | None] = mapped_column(String(20), nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)


class EventStatus(str, enum.Enum):
    CONSUMED = "CONSUMED"
    DEAD_LETTERED = "DEAD_LETTERED"
    EXPIRED = "EXPIRED"


class Event(Base):
    """A message on the event bus (payments.captured)."""

    __tablename__ = "events"

    event_id: Mapped[str] = mapped_column(String(20), primary_key=True)
    topic: Mapped[str] = mapped_column(String(60), index=True)
    payment_id: Mapped[str] = mapped_column(String(30), index=True)
    cart_id: Mapped[str] = mapped_column(String(30), index=True)
    schema_version: Mapped[str] = mapped_column(String(10))
    payload: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    status: Mapped[EventStatus] = mapped_column(Enum(EventStatus), index=True)
    attempts: Mapped[int] = mapped_column(Integer, default=1)
    last_error: Mapped[str | None] = mapped_column(String(255), nullable=True)
    published_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    processed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class OrderStatus(str, enum.Enum):
    CONFIRMED = "CONFIRMED"
    CANCELLED = "CANCELLED"


class OrderSource(str, enum.Enum):
    EVENT = "EVENT"
    RETRY_JOB = "RETRY_JOB"
    AGENT_RECOVERY = "AGENT_RECOVERY"


class Order(Base):
    """The order service's record. payment_id is the link to the payment gateway."""

    __tablename__ = "orders"

    order_id: Mapped[str] = mapped_column(String(30), primary_key=True)
    payment_id: Mapped[str] = mapped_column(String(30), unique=True)
    cart_id: Mapped[str] = mapped_column(String(30), index=True)
    customer_email: Mapped[str] = mapped_column(String(255))
    total_amount: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    currency: Mapped[str] = mapped_column(String(3), default="INR")
    status: Mapped[OrderStatus] = mapped_column(Enum(OrderStatus), default=OrderStatus.CONFIRMED)
    source: Mapped[OrderSource] = mapped_column(Enum(OrderSource), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, index=True)


class PaymentStatus(str, enum.Enum):
    CAPTURED = "CAPTURED"
    FAILED = "FAILED"
    PENDING = "PENDING"
    REFUNDED = "REFUNDED"


class Payment(Base):
    """The payment gateway's record of a charge attempt."""

    __tablename__ = "payments"

    payment_id: Mapped[str] = mapped_column(String(30), primary_key=True)
    cart_id: Mapped[str] = mapped_column(String(30), index=True)
    customer_email: Mapped[str] = mapped_column(String(255))
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    currency: Mapped[str] = mapped_column(String(3), default="INR")
    method: Mapped[str] = mapped_column(String(20))
    status: Mapped[PaymentStatus] = mapped_column(Enum(PaymentStatus), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    refunded_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class LogLevel(str, enum.Enum):
    INFO = "INFO"
    WARN = "WARN"
    ERROR = "ERROR"


class AppLog(Base):
    """A line written by one of the (synthetic) services."""

    __tablename__ = "app_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    timestamp: Mapped[datetime] = mapped_column(DateTime, index=True)
    service: Mapped[str] = mapped_column(String(60), index=True)
    level: Mapped[LogLevel] = mapped_column(Enum(LogLevel), index=True)
    message: Mapped[str] = mapped_column(String(500))
    trace_id: Mapped[str | None] = mapped_column(String(30), nullable=True)
    payment_id: Mapped[str | None] = mapped_column(String(30), nullable=True, index=True)


class DeploymentStatus(str, enum.Enum):
    SUCCESS = "SUCCESS"
    FAILED = "FAILED"
    ROLLED_BACK = "ROLLED_BACK"


class Deployment(Base):
    """A release recorded by the (synthetic) CI/CD pipeline."""

    __tablename__ = "deployments"
    __table_args__ = (UniqueConstraint("service", "version", name="uq_deployment_service_version"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    service: Mapped[str] = mapped_column(String(60), index=True)
    version: Mapped[str] = mapped_column(String(30))
    deployed_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    deployed_by: Mapped[str] = mapped_column(String(80))
    status: Mapped[DeploymentStatus] = mapped_column(Enum(DeploymentStatus), default=DeploymentStatus.SUCCESS)
    summary: Mapped[str] = mapped_column(String(255))
    changes: Mapped[list] = mapped_column(JSON, default=list)
    diff: Mapped[dict | None] = mapped_column(JSON, nullable=True)


class RevokedToken(Base):
    """Logged-out access tokens (by jti) that must be rejected until they expire."""

    __tablename__ = "revoked_tokens"

    jti: Mapped[str] = mapped_column(String(32), primary_key=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    revoked_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    full_name: Mapped[str] = mapped_column(String(120))
    password_hash: Mapped[str] = mapped_column(String(255))
    role: Mapped[Role] = mapped_column(Enum(Role), default=Role.VIEWER)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
