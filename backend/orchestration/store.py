from __future__ import annotations

import asyncio
from collections.abc import Callable
from contextlib import contextmanager
from datetime import timedelta
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.orm import Session, sessionmaker

from backend.database.models import Approval, AppSetting, AuditEvent, Task, TaskEvent, TaskState, now
from backend.notifications.outbox import enqueue
from backend.orchestration.states import ALLOWED, FINISHED, InvalidTransition
from backend.security.redact import redact, redact_data


class EventBus:
    """Fan-out to connected clients. The database remains the source of truth."""

    def __init__(self) -> None:
        self._queues: set[asyncio.Queue] = set()

    @contextmanager
    def subscribe(self):
        queue: asyncio.Queue = asyncio.Queue(maxsize=1000)
        self._queues.add(queue)
        try:
            yield queue
        finally:
            self._queues.discard(queue)

    def publish(self, message: dict[str, Any]) -> None:
        for queue in list(self._queues):
            if queue.full():
                # A stalled client reconnects and catches up from the database.
                self._queues.discard(queue)
                queue.get_nowait()
                queue.put_nowait({"type": "overflow"})
            else:
                queue.put_nowait(message)


def event_json(e: TaskEvent) -> dict[str, Any]:
    return {
        "type": "event",
        "id": e.id,
        "task_id": e.task_id,
        "kind": e.kind,
        "summary": e.summary,
        "data": e.data,
        "created_at": e.created_at.isoformat(),
    }


class Store:
    """Every change to task state goes through here, in one transaction with its event."""

    def __init__(self, sessions: sessionmaker, bus: EventBus):
        self.sessions = sessions
        self.bus = bus

    @contextmanager
    def tx(self):
        with self.sessions.begin() as db:
            db.info["events"] = []
            yield db
            db.flush()
            messages = [event_json(e) for e in db.info["events"]]
        for message in messages:
            self.bus.publish(message)

    def add_event(self, db: Session, task_id: int, kind: str, summary: str, data: dict | None = None) -> None:
        event = TaskEvent(task_id=task_id, kind=kind, summary=redact(summary), data=redact_data(data or {}))
        db.add(event)
        db.info["events"].append(event)

    def event(self, task_id: int, kind: str, summary: str, data: dict | None = None) -> None:
        with self.tx() as db:
            self.add_event(db, task_id, kind, summary, data)

    def transition(self, db: Session, task: Task, to: TaskState, reason: str = "") -> None:
        source = TaskState(task.state)
        if to == source:
            return
        if to not in ALLOWED[source]:
            raise InvalidTransition(f"Task {task.id} is {source} and cannot become {to}.")
        task.state, task.state_reason = to, redact(reason)
        if to == TaskState.PLANNING:
            task.started_at, task.finished_at = task.started_at or now(), None
        elif to in FINISHED:
            task.finished_at = now()
        self.add_event(
            db, task.id, "state", f"{source} -> {to}", {"from": source, "to": to, "reason": reason}
        )
        enqueue(db, task)

    def move(self, task_id: int, to: TaskState, reason: str = "", edit: Callable[[Task], None] | None = None):
        with self.tx() as db:
            task = db.get_one(Task, task_id)
            if edit:
                edit(task)
            self.transition(db, task, to, reason)

    def audit(self, db: Session, actor: str, action: str, **detail: Any) -> None:
        db.add(AuditEvent(actor=actor, action=action, detail=redact_data(detail)))

    def get_setting(self, key: str, default: Any) -> Any:
        with self.sessions() as db:
            row = db.get(AppSetting, key)
            return row.value["value"] if row else default

    def set_setting(self, key: str, value: Any) -> None:
        with self.tx() as db:
            db.merge(AppSetting(key=key, value={"value": value}))

    def create_approval(self, db: Session, task_id: int, ttl_s: int, **fields: str) -> Approval:
        fields = {k: redact(v) for k, v in fields.items()}
        approval = Approval(task_id=task_id, expires_at=now() + timedelta(seconds=ttl_s), **fields)
        db.add(approval)
        db.flush()
        self.add_event(
            db, task_id, approval.kind, approval.action, {"approval_id": approval.id, "risk": approval.risk}
        )
        return approval

    def close_approval(
        self, db: Session, approval_id: int, status: str, via: str, answer: str | None = None
    ) -> bool:
        """Decide a pending approval once. Returns False if it was already decided."""
        done = db.execute(
            update(Approval)
            .where(Approval.id == approval_id, Approval.status == "pending")
            .values(status=status, decided_via=via, answer=answer, decided_at=now())
        )
        return done.rowcount == 1

    def expire_task_approvals(self, db: Session, task_id: int) -> None:
        for row in db.scalars(
            select(Approval).where(Approval.task_id == task_id, Approval.status == "pending")
        ):
            row.status, row.decided_via, row.decided_at = "expired", "system", now()
