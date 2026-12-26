from __future__ import annotations

from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from backend.config import Settings
from backend.database.models import Goal, IdempotencyKey, Task, TaskState, Workspace
from backend.orchestration.store import Store


def next_run(days: list[int], at: str, zone: str, after: datetime | None = None) -> datetime:
    """The next time a schedule is due. Days count from Monday as 0."""
    local = (after or datetime.now(UTC)).astimezone(ZoneInfo(zone))
    for ahead in range(8):
        day = local.date() + timedelta(days=ahead)
        due = datetime.combine(day, time.fromisoformat(at), ZoneInfo(zone))
        if day.weekday() in days and due > local:
            return due
    raise ValueError("Choose at least one day.")


class UnknownWorkspace(LookupError):
    pass


def create_goal(
    store: Store, settings: Settings, data: dict, source: str, key: str | None = None
) -> tuple[int, bool]:
    """Persist a goal and queue its task. A repeated key returns the first task unchanged."""
    data = dict(data)
    try:
        with store.tx() as db:
            if key and (seen := db.get(IdempotencyKey, key)):
                return seen.task_id, False
            ws = db.scalar(select(Workspace).where(Workspace.id == data["workspace_id"], ~Workspace.archived))
            if not ws:
                raise UnknownWorkspace("That workspace is not registered.")
            goal = Goal(
                workspace_id=ws.id,
                title=data["title"],
                instructions=data["instructions"],
                acceptance_criteria=data.get("acceptance_criteria") or [],
                constraints=data.get("constraints") or [],
                source=source,
                publish=bool(data.get("publish")),
                notification=data.get("notification") or ws.notification,
            )
            db.add(goal)
            db.flush()
            if data.get("depends_on"):
                first = db.get(Task, data["depends_on"])
                if not first or db.get_one(Goal, first.goal_id).workspace_id != ws.id:
                    raise ValueError("A task can only wait for an existing task in the same workspace.")
            agent = data.get("agent") or ws.preferred_agent
            task = Task(
                goal_id=goal.id,
                agent=agent,
                # A workspace's model belongs to its preferred agent only.
                model=data.get("model") or (ws.preferred_model if agent == ws.preferred_agent else None),
                autonomy=data.get("autonomy") or ws.autonomy,
                priority=data.get("priority", 0),
                max_runtime_s=data.get("max_runtime_s") or settings.default_max_runtime_s,
                max_retries=data.get("max_retries", 2),
                depends_on=data.get("depends_on"),
                reviewer=data.get("reviewer"),
                not_before=data.get("not_before"),
                state=TaskState.RECEIVED,
            )
            db.add(task)
            db.flush()
            if key:
                db.add(IdempotencyKey(key=key, task_id=task.id))
            store.audit(db, source, "goal.create", task_id=task.id, workspace_id=ws.id)
            store.transition(db, task, TaskState.QUEUED)
            return task.id, True
    except IntegrityError:
        with store.sessions() as db:
            if key and (seen := db.get(IdempotencyKey, key)):
                return seen.task_id, False
        raise
