from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import JSON, DateTime, ForeignKey, Index, String, Text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship
from sqlalchemy.types import TypeDecorator


def now() -> datetime:
    return datetime.now(UTC)


class UTCDateTime(TypeDecorator):
    """SQLite drops timezones; store UTC and always hand back aware values."""

    impl = DateTime
    cache_ok = True

    def process_bind_param(self, value, dialect):
        return value.astimezone(UTC).replace(tzinfo=None) if value else None

    def process_result_value(self, value, dialect):
        return value.replace(tzinfo=UTC) if value else None


class TaskState(StrEnum):
    RECEIVED = "received"
    AWAITING_CLARIFICATION = "awaiting_clarification"
    QUEUED = "queued"
    PLANNING = "planning"
    RUNNING = "running"
    AWAITING_APPROVAL = "awaiting_approval"
    VERIFYING = "verifying"
    PAUSED = "paused"
    COMPLETED = "completed"
    PARTIALLY_COMPLETED = "partially_completed"
    FAILED = "failed"
    BLOCKED = "blocked"
    CANCELED = "canceled"
    INTERRUPTED = "interrupted"


class Autonomy(StrEnum):
    READ_ONLY = "read_only"
    DEVELOPER = "developer"
    AUTONOMOUS = "autonomous"
    EXTENDED = "extended"


class Base(DeclarativeBase):
    type_annotation_map = {datetime: UTCDateTime, dict[str, Any]: JSON, list[Any]: JSON}


class Workspace(Base):
    __tablename__ = "workspaces"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120), unique=True)
    path: Mapped[str] = mapped_column(Text, unique=True)
    aliases: Mapped[list[Any]] = mapped_column(default=list)
    is_git: Mapped[bool]
    repository: Mapped[str | None] = mapped_column(String(200))  # GitHub "owner/name", if cloned from there.
    allow_non_git: Mapped[bool] = mapped_column(default=False)
    default_branch: Mapped[str | None] = mapped_column(String(200))
    preferred_agent: Mapped[str] = mapped_column(String(20), default="claude")
    preferred_model: Mapped[str | None] = mapped_column(String(100))
    instructions: Mapped[str] = mapped_column(Text, default="")
    setup_commands: Mapped[list[Any]] = mapped_column(default=list)
    build_commands: Mapped[list[Any]] = mapped_column(default=list)
    test_commands: Mapped[list[Any]] = mapped_column(default=list)
    lint_commands: Mapped[list[Any]] = mapped_column(default=list)
    autonomy: Mapped[str] = mapped_column(String(20), default=Autonomy.DEVELOPER)
    notification: Mapped[str] = mapped_column(String(20), default="desktop")
    archived: Mapped[bool] = mapped_column(default=False)
    created_at: Mapped[datetime] = mapped_column(default=now)


class Goal(Base):
    __tablename__ = "goals"
    id: Mapped[int] = mapped_column(primary_key=True)
    workspace_id: Mapped[int] = mapped_column(ForeignKey("workspaces.id"), index=True)
    title: Mapped[str] = mapped_column(String(200))
    instructions: Mapped[str] = mapped_column(Text)
    acceptance_criteria: Mapped[list[Any]] = mapped_column(default=list)
    constraints: Mapped[list[Any]] = mapped_column(default=list)
    source: Mapped[str] = mapped_column(String(20), default="desktop")
    publish: Mapped[bool] = mapped_column(default=False)  # Push and open a pull request when done.
    notification: Mapped[str] = mapped_column(String(20), default="desktop")
    created_at: Mapped[datetime] = mapped_column(default=now)
    workspace: Mapped[Workspace] = relationship()


class Task(Base):
    __tablename__ = "tasks"
    __table_args__ = (Index("ix_tasks_state_priority", "state", "priority"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    goal_id: Mapped[int] = mapped_column(ForeignKey("goals.id"), index=True)
    state: Mapped[str] = mapped_column(String(30), default=TaskState.RECEIVED)
    state_reason: Mapped[str] = mapped_column(Text, default="")
    agent: Mapped[str] = mapped_column(String(20))
    model: Mapped[str | None] = mapped_column(String(100))
    autonomy: Mapped[str] = mapped_column(String(20))
    priority: Mapped[int] = mapped_column(default=0)
    max_runtime_s: Mapped[int]
    max_retries: Mapped[int] = mapped_column(default=2)
    attempt: Mapped[int] = mapped_column(default=0)
    session_id: Mapped[str | None] = mapped_column(String(100))
    not_before: Mapped[datetime | None]
    depends_on: Mapped[int | None] = mapped_column(ForeignKey("tasks.id"))
    reviewer: Mapped[str | None] = mapped_column(String(20))
    pull_request: Mapped[str | None] = mapped_column(Text)
    pending_instructions: Mapped[list[Any]] = mapped_column(default=list)
    branch: Mapped[str | None] = mapped_column(String(200))
    worktree: Mapped[str | None] = mapped_column(Text)
    base_sha: Mapped[str | None] = mapped_column(String(64))
    report: Mapped[dict[str, Any] | None]
    created_at: Mapped[datetime] = mapped_column(default=now)
    started_at: Mapped[datetime | None]
    finished_at: Mapped[datetime | None]
    goal: Mapped[Goal] = relationship()


class TaskEvent(Base):
    __tablename__ = "task_events"
    id: Mapped[int] = mapped_column(primary_key=True)
    task_id: Mapped[int] = mapped_column(ForeignKey("tasks.id"), index=True)
    kind: Mapped[str] = mapped_column(String(30))
    summary: Mapped[str] = mapped_column(Text)
    data: Mapped[dict[str, Any]] = mapped_column(default=dict)
    created_at: Mapped[datetime] = mapped_column(default=now)


class Approval(Base):
    """A decision (kind=approval) or an answer (kind=clarification) an agent waits for."""

    __tablename__ = "approvals"
    id: Mapped[int] = mapped_column(primary_key=True)
    task_id: Mapped[int] = mapped_column(ForeignKey("tasks.id"), index=True)
    kind: Mapped[str] = mapped_column(String(20), default="approval")
    action: Mapped[str] = mapped_column(Text)
    reason: Mapped[str] = mapped_column(Text, default="")
    risk: Mapped[str] = mapped_column(String(10))
    risk_detail: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(20), default="pending", index=True)
    answer: Mapped[str | None] = mapped_column(Text)
    decided_via: Mapped[str | None] = mapped_column(String(20))
    expires_at: Mapped[datetime]
    created_at: Mapped[datetime] = mapped_column(default=now)
    decided_at: Mapped[datetime | None]


class VerificationResult(Base):
    __tablename__ = "verification_results"
    id: Mapped[int] = mapped_column(primary_key=True)
    task_id: Mapped[int] = mapped_column(ForeignKey("tasks.id"), index=True)
    attempt: Mapped[int]
    kind: Mapped[str] = mapped_column(String(10))
    command: Mapped[str] = mapped_column(Text)
    exit_code: Mapped[int | None]
    passed: Mapped[bool]
    duration_s: Mapped[float]
    output: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(default=now)


class Schedule(Base):
    """A goal that starts again on chosen weekdays at a local time."""

    __tablename__ = "schedules"
    id: Mapped[int] = mapped_column(primary_key=True)
    goal: Mapped[dict[str, Any]]
    days: Mapped[list[Any]]
    at: Mapped[str] = mapped_column(String(5))
    next_run_at: Mapped[datetime] = mapped_column(index=True)
    created_at: Mapped[datetime] = mapped_column(default=now)


class IdempotencyKey(Base):
    __tablename__ = "idempotency_keys"
    key: Mapped[str] = mapped_column(String(200), primary_key=True)
    task_id: Mapped[int] = mapped_column(ForeignKey("tasks.id"))
    created_at: Mapped[datetime] = mapped_column(default=now)


class AppSetting(Base):
    __tablename__ = "app_settings"
    key: Mapped[str] = mapped_column(String(100), primary_key=True)
    value: Mapped[dict[str, Any]]


class AuditEvent(Base):
    __tablename__ = "audit_events"
    id: Mapped[int] = mapped_column(primary_key=True)
    actor: Mapped[str] = mapped_column(String(50))
    action: Mapped[str] = mapped_column(String(100))
    detail: Mapped[dict[str, Any]] = mapped_column(default=dict)
    created_at: Mapped[datetime] = mapped_column(default=now, index=True)


class Conversation(Base):
    """What one phone number has recently been discussing, shared by calls and SMS."""

    __tablename__ = "conversations"
    number: Mapped[str] = mapped_column(String(20), primary_key=True)
    task_id: Mapped[int | None] = mapped_column(ForeignKey("tasks.id"))
    updated_at: Mapped[datetime] = mapped_column(default=now, onupdate=now)


class Message(Base):
    __tablename__ = "messages"
    id: Mapped[int] = mapped_column(primary_key=True)
    direction: Mapped[str] = mapped_column(String(10))
    number: Mapped[str] = mapped_column(String(20), index=True)
    body: Mapped[str] = mapped_column(Text)
    provider_sid: Mapped[str | None] = mapped_column(String(64), unique=True)
    status: Mapped[str] = mapped_column(String(20), index=True)
    task_id: Mapped[int | None] = mapped_column(ForeignKey("tasks.id"))
    simulated: Mapped[bool] = mapped_column(default=False)
    created_at: Mapped[datetime] = mapped_column(default=now)


class Call(Base):
    __tablename__ = "calls"
    id: Mapped[int] = mapped_column(primary_key=True)
    direction: Mapped[str] = mapped_column(String(10))
    number: Mapped[str] = mapped_column(String(20))
    provider_sid: Mapped[str | None] = mapped_column(String(64), unique=True)
    status: Mapped[str] = mapped_column(String(20), index=True)
    task_id: Mapped[int | None] = mapped_column(ForeignKey("tasks.id"))
    notification_id: Mapped[int | None] = mapped_column(ForeignKey("notifications.id"))
    ticket_hash: Mapped[str | None] = mapped_column(String(64), unique=True)
    authenticated: Mapped[bool] = mapped_column(default=False)
    transcript: Mapped[list[Any]] = mapped_column(default=list)
    simulated: Mapped[bool] = mapped_column(default=False)
    created_at: Mapped[datetime] = mapped_column(default=now)
    ended_at: Mapped[datetime | None]


class Notification(Base):
    """Outbox row, written in the same transaction as the state change it reports."""

    __tablename__ = "notifications"
    id: Mapped[int] = mapped_column(primary_key=True)
    task_id: Mapped[int] = mapped_column(ForeignKey("tasks.id"), index=True)
    task_state: Mapped[str] = mapped_column(String(30))
    preference: Mapped[str] = mapped_column(String(20))
    channel: Mapped[str] = mapped_column(String(10))
    status: Mapped[str] = mapped_column(String(20), default="pending", index=True)
    body: Mapped[str] = mapped_column(Text)
    attempts: Mapped[int] = mapped_column(default=0)
    next_attempt_at: Mapped[datetime] = mapped_column(default=now)
    error: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(default=now)


class UsageRecord(Base):
    __tablename__ = "usage_records"
    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(20), index=True)
    detail: Mapped[dict[str, Any]] = mapped_column(default=dict)
    estimated_usd: Mapped[float]
    created_at: Mapped[datetime] = mapped_column(default=now, index=True)
