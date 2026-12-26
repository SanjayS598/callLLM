"""The complete set of actions a phone call or text message can take."""

from __future__ import annotations

import asyncio
import inspect
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import select
from sqlalchemy.orm import joinedload

from backend.database.models import (
    Approval,
    Goal,
    Schedule,
    Task,
    TaskEvent,
    TaskState,
    VerificationResult,
    Workspace,
)
from backend.monitoring.resources import snapshot
from backend.orchestration.goals import create_goal, next_run
from backend.orchestration.states import FINISHED
from backend.services import Services
from backend.workspaces import github

log = logging.getLogger(__name__)
CLONE_WAIT = 12


class ToolError(ValueError):
    """A problem worth explaining to the caller."""


class UnknownProject(ToolError):
    pass


class Args(BaseModel):
    model_config = ConfigDict(extra="forbid")


class NoArgs(Args):
    pass


class WorkspaceArgs(Args):
    workspace: str = Field(description="Project name or alias, as the user said it.")


class CloneArgs(Args):
    repository: str = Field(max_length=200, description="Repository name, as the user said it.")


class TaskArgs(Args):
    task_id: int | None = Field(None, description="Omit for the task most recently discussed.")


class CreateArgs(WorkspaceArgs):
    title: str = Field(max_length=100, description="A few words naming the goal.")
    instructions: str = Field(max_length=10_000, description="Everything the user asked for, in full.")
    acceptance_criteria: list[str] = Field(
        [], max_length=20, description="Checkable outcomes the user stated or implied."
    )
    agent: Literal["claude", "codex"] | None = Field(
        None, description="The agent the user named, as in 'tell Claude to' or 'have Codex'."
    )
    notify: Literal["call", "sms", "both", "none"] | None = Field(
        None, description="Only if the user chose one."
    )
    reviewer: Literal["claude", "codex"] | None = Field(
        None, description="An agent to review the work, only if asked."
    )
    publish: bool = Field(True, description="False only if the user said not to push or open a pull request.")
    after_task_id: int | None = Field(None, description="Start only once this task completes, only if asked.")


class ScheduleArgs(CreateArgs):
    start_at: datetime = Field(description="Local date and time to start, in ISO 8601.")


class RepeatArgs(CreateArgs):
    days: list[Literal["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]] = Field(
        min_length=1
    )
    at: str = Field(pattern=r"^([01]\d|2[0-3]):[0-5]\d$", description="Local 24-hour time, HH:MM.")


class UpdateArgs(TaskArgs):
    instructions: str = Field(max_length=10_000, description="What to change or add.")


class SwitchArgs(TaskArgs):
    agent: Literal["claude", "codex"]


class NotifyArgs(TaskArgs):
    notify: Literal["call", "sms", "both", "none", "failures"]


class ApprovalArgs(Args):
    approval_id: int
    answer: str | None = Field(None, max_length=2000, description="The user's answer, for a question.")


@dataclass
class Tool:
    description: str
    args: type[Args]
    run: Callable[..., Any]


class ToolBox:
    def __init__(self, services: Services, channel: Literal["sms", "voice"], number: str):
        self.s, self.channel, self.number = services, channel, number
        self._store = services.store
        self.tools: dict[str, Tool] = {
            "list_workspaces": Tool("List the user's projects.", NoArgs, self.list_workspaces),
            "clone_repository": Tool("Add one of the user's GitHub repositories as a project. Only for a repository the user asked for by name.", CloneArgs, self.clone_repository),
            "get_workspace_details": Tool("Describe one project's setup.", WorkspaceArgs, self.workspace_details),
            "list_available_agents": Tool("Say which coding agents are ready.", NoArgs, self.agents),
            "list_active_tasks": Tool("List unfinished tasks and recent results.", NoArgs, self.active_tasks),
            "get_task_status": Tool("Get a task's current state.", TaskArgs, self.task_status),
            "create_goal": Tool("Give a coding agent a task. The project can be any of the user's GitHub repositories: it is cloned if needed. The agent's work is tested, pushed as a pull request, and the user is called with the results.", CreateArgs, self.create),
            "schedule_task": Tool("Create a coding task that starts later.", ScheduleArgs, self.create),
            "repeat_task": Tool("Create a coding task that repeats on chosen weekdays.", RepeatArgs, self.repeat),
            "create_pull_request": Tool("Push a finished task and open a pull request, only when asked.", TaskArgs, self.pull_request),
            "update_goal": Tool("Give more instructions to an existing task.", UpdateArgs, self.update),
            "switch_agent": Tool("Hand a stopped task to the other coding agent.", SwitchArgs, self.switch),
            "pause_task": Tool("Pause a task.", TaskArgs, self.pause),
            "resume_task": Tool("Resume or retry a stopped task.", TaskArgs, self.resume),
            "cancel_task": Tool("Cancel a task. Its work so far is kept.", TaskArgs, self.cancel),
            "get_task_results": Tool("Get the final report of a task.", TaskArgs, self.results),
            "get_changed_files": Tool("List files a task changed.", TaskArgs, self.changed_files),
            "get_test_results": Tool("Get a task's latest lint, test, and build results.", TaskArgs, self.tests),
            "list_pending_approvals": Tool("List decisions and questions waiting for the user.", NoArgs, self.approvals),
            "approve_action": Tool("Approve a request or answer a question, only when the user clearly says so.", ApprovalArgs, self.approve),
            "deny_action": Tool("Deny a pending request.", ApprovalArgs, self.deny),
            "set_notification_preferences": Tool("Choose how the user hears about a task.", NotifyArgs, self.notify),
            "get_server_status": Tool("Get the server's load and queue.", NoArgs, self.server),
        }  # fmt: skip

    def definitions(self) -> list[dict[str, Any]]:
        return [
            {
                "type": "function",
                "name": n,
                "description": t.description,
                "parameters": t.args.model_json_schema(),
            }
            for n, t in self.tools.items()
        ]

    async def call(self, name: str, arguments: str | dict, key: str) -> dict[str, Any]:
        """Validate and run a tool. `key` identifies this request, so a repeat cannot act twice."""
        tool = self.tools.get(name)
        if not tool:
            return {"error": "There is no such tool."}
        try:
            args = (
                tool.args.model_validate_json(arguments)
                if isinstance(arguments, str)
                else tool.args.model_validate(arguments)
            )
            result = tool.run(args, key) if tool.run == self.create else tool.run(args)
            if inspect.isawaitable(result):
                result = await result
        except ValidationError as exc:
            return {
                "error": "Invalid arguments: "
                + "; ".join(f"{e['loc']}: {e['msg']}" for e in exc.errors())[:500]
            }
        except (ValueError, LookupError, PermissionError) as exc:
            return {"error": str(exc)}
        except Exception as exc:
            if type(exc).__name__ == "NoResultFound":
                return {"error": "There is no such task or request."}
            log.exception("Tool %s failed", name)
            return {"error": "Something went wrong on the server."}
        with self._store.tx() as db:
            self._store.audit(db, self.channel, f"tool.{name}", args=args.model_dump(mode="json"))
        return result

    # Lookups

    def resolve_workspace(self, said: str) -> Workspace:
        with self._store.sessions() as db:
            every = list(db.scalars(select(Workspace).where(~Workspace.archived)))
        want = _norm(said)
        names = {w.id: [_norm(n) for n in (w.name, *w.aliases)] for w in every}
        for test in (
            lambda n: n == want,
            lambda n: bool(want) and (f" {n} " in f" {want} " or f" {want} " in f" {n} "),
        ):
            found = [w for w in every if any(test(n) for n in names[w.id])]
            if len(found) == 1:
                return found[0]
            if found:
                raise ToolError("Which project: " + ", ".join(w.name for w in found) + "?")
        known = ", ".join(w.name for w in every) or "none are registered yet"
        raise UnknownProject(f"No project matches '{said}'. Projects: {known}.")

    def _task(self, args: TaskArgs) -> Task:
        task_id = args.task_id or self.s.focus(self.number)
        if not task_id:
            raise ToolError("Which task? None has been discussed recently.")
        with self._store.sessions() as db:
            query = (
                select(Task)
                .options(joinedload(Task.goal).joinedload(Goal.workspace))
                .where(Task.id == task_id)
            )
            task = db.scalars(query).one()
        self.s.set_focus(self.number, task.id)
        return task

    @staticmethod
    def _brief(task: Task) -> dict[str, Any]:
        return {
            "task_id": task.id,
            "title": task.goal.title,
            "project": task.goal.workspace.name,
            "agent": task.agent,
            "state": task.state,
            "detail": task.state_reason[:300],
        }

    # Tools

    def list_workspaces(self, _: NoArgs) -> dict:
        with self._store.sessions() as db:
            rows = db.scalars(select(Workspace).where(~Workspace.archived).order_by(Workspace.name)).all()
        return {"projects": [{"name": w.name, "aliases": w.aliases} for w in rows]}

    async def clone_repository(self, args: CloneArgs) -> dict:
        root = self.s.settings.allowed_roots[0].expanduser().resolve()
        full_name = await github.find_repository(args.repository, root)
        job = github.start_clone(self.s.engine.clones, self._store, root, full_name)
        name = full_name.split("/")[1]
        # A caller should not wait in silence, so a slow clone finishes in the background.
        done, _ = await asyncio.wait([job], timeout=CLONE_WAIT)
        if not done:
            return {
                "repository": name,
                "result": "still cloning; it will appear in the project list when done",
            }
        return {"repository": job.result(), "result": "cloned and ready"}

    def workspace_details(self, args: WorkspaceArgs) -> dict:
        w = self.resolve_workspace(args.workspace)
        return {
            "name": w.name, "agent": w.preferred_agent, "autonomy": w.autonomy, "branch": w.default_branch,
            "verification": [*w.lint_commands, *w.test_commands, *w.build_commands], "notify": w.notification,
        }  # fmt: skip

    async def agents(self, _: NoArgs) -> dict:
        found = [await a.detect() for a in self.s.engine.adapters.values()]
        return {
            "agents": [
                {"name": a.name, "ready": a.installed and a.authenticated is not False, "detail": a.detail}
                for a in found
            ]
        }

    def active_tasks(self, _: NoArgs) -> dict:
        query = (
            select(Task).options(joinedload(Task.goal).joinedload(Goal.workspace)).order_by(Task.id.desc())
        )
        with self._store.sessions() as db:
            active = db.scalars(query.where(Task.state.not_in(FINISHED)).limit(10)).all()
            recent = db.scalars(query.where(Task.state.in_(FINISHED)).limit(3)).all()
        return {"active": [self._brief(t) for t in active], "recent": [self._brief(t) for t in recent]}

    def task_status(self, args: TaskArgs) -> dict:
        task = self._task(args)
        with self._store.sessions() as db:
            query = select(TaskEvent).where(
                TaskEvent.task_id == task.id, TaskEvent.kind.in_(["message", "tool", "verification"])
            )
            events = [e.summary[:200] for e in db.scalars(query.order_by(TaskEvent.id.desc()).limit(3))]
        return {**self._brief(task), "latest_activity": events}

    async def _find_workspace(self, said: str) -> Workspace:
        """A registered project, or else a GitHub repository with that name, which its first task will clone."""
        try:
            return self.resolve_workspace(said)
        except UnknownProject as unknown:
            root = self.s.settings.allowed_roots[0].expanduser().resolve()
            try:
                full_name = await github.find_repository(said, root)
            except github.CloneError as exc:
                raise ToolError(f"{unknown} {exc}") from None
        with self._store.tx() as db:
            return github.register(db, root, full_name)

    @staticmethod
    def _outcome(ws: Workspace, args: CreateArgs) -> dict:
        """What happens when a task started by phone ends. The user is away, so call unless told otherwise."""
        return {
            "publish": bool(args.publish and ws.repository and ws.autonomy == "extended"),
            "notification": args.notify or ("call" if ws.notification == "desktop" else ws.notification),
        }

    async def create(self, args: CreateArgs, key: str) -> dict:
        ws = await self._find_workspace(args.workspace)
        data = args.model_dump(include={"title", "instructions", "acceptance_criteria", "agent", "reviewer"})
        data |= {"workspace_id": ws.id, "depends_on": args.after_task_id, **self._outcome(ws, args)}
        if isinstance(args, ScheduleArgs):
            zone = ZoneInfo(self.s.config.timezone)
            start = args.start_at if args.start_at.tzinfo else args.start_at.replace(tzinfo=zone)
            if start <= datetime.now(zone):
                raise ToolError("That start time has already passed.")
            data["not_before"] = start
        task_id, created = create_goal(self._store, self.s.settings, data, self.channel, key)
        self.s.engine.wake()
        task = self._task(TaskArgs(task_id=task_id))
        note = "scheduled" if task.not_before else "accepted"
        return {
            **self._brief(task),
            "result": note if created else "already created",
            "opens_pull_request": data["publish"],
            "notify": data["notification"],
        }

    async def repeat(self, args: RepeatArgs) -> dict:
        ws = await self._find_workspace(args.workspace)
        names = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
        days = sorted({names.index(d) for d in args.days})
        goal = args.model_dump(include={"title", "instructions", "acceptance_criteria", "agent", "reviewer"})
        goal |= {"workspace_id": ws.id, **self._outcome(ws, args)}
        with self._store.tx() as db:
            row = Schedule(
                goal=goal, days=days, at=args.at, next_run_at=next_run(days, args.at, self.s.config.timezone)
            )
            db.add(row)
        return {"result": "scheduled", "project": ws.name, "next_run": row.next_run_at.isoformat()}

    async def pull_request(self, args: TaskArgs) -> dict:
        task = self._task(args)
        if self.channel != "voice" or task.goal.workspace.autonomy != "extended":
            raise ToolError(
                "Publishing is done in the desktop app, or by phone for projects set to Extended autonomy."
            )
        return {
            "task_id": task.id,
            "result": "Opened a pull request.",
            "url": await self.s.engine.publish(task.id, True),
        }

    def update(self, args: UpdateArgs) -> dict:
        task = self._task(args)
        how = self.s.engine.instruct(task.id, args.instructions)
        return {
            "task_id": task.id,
            "result": "The agent will get this after its current step."
            if how != "restarted"
            else "The task started again with this.",
        }

    def switch(self, args: SwitchArgs) -> dict:
        task = self._task(args)
        self.s.engine.switch_agent(task.id, args.agent)
        return {"task_id": task.id, "result": f"Handed to {args.agent}."}

    def pause(self, args: TaskArgs) -> dict:
        task = self._task(args)
        self.s.engine.pause(task.id)
        return {"task_id": task.id, "result": "paused"}

    def resume(self, args: TaskArgs) -> dict:
        task = self._task(args)
        self.s.engine.requeue(task.id)
        return {"task_id": task.id, "result": "queued to continue"}

    def cancel(self, args: TaskArgs) -> dict:
        task = self._task(args)
        self.s.engine.cancel(task.id)
        return {"task_id": task.id, "title": task.goal.title, "result": "canceled"}

    def results(self, args: TaskArgs) -> dict:
        task = self._task(args)
        if not task.report:
            return {**self._brief(task), "report": "No report yet."}
        r = task.report
        return {
            **self._brief(task), "summary": r["agent_summary"][:1500], "files_changed": len(r["files"]),
            "verification": r["verification"], "branch": r["branch"],
            "pull_request": r.get("pull_request"), "duration_s": r["duration_s"],
        }  # fmt: skip

    def changed_files(self, args: TaskArgs) -> dict:
        task = self._task(args)
        files = (task.report or {}).get("files", [])
        return {
            "task_id": task.id,
            "count": len(files),
            "files": files[:20],
            "final": task.report is not None,
        }

    def tests(self, args: TaskArgs) -> dict:
        task = self._task(args)
        with self._store.sessions() as db:
            query = select(VerificationResult).where(VerificationResult.task_id == task.id)
            rows = db.scalars(query.order_by(VerificationResult.id.desc()).limit(20)).all()
        latest = {}
        for r in rows:
            latest.setdefault((r.kind, r.command), r)
        return {
            "task_id": task.id,
            "results": [
                {"kind": r.kind, "command": r.command, "passed": r.passed, "output_end": r.output[-300:]}
                for r in latest.values()
            ],
        }

    def approvals(self, _: NoArgs) -> dict:
        with self._store.sessions() as db:
            rows = db.scalars(select(Approval).where(Approval.status == "pending").limit(10)).all()
        return {
            "pending": [
                {"approval_id": a.id, "task_id": a.task_id, "kind": a.kind, "action": a.action[:300], "reason": a.reason[:300], "risk": a.risk, "risk_detail": a.risk_detail}
                for a in rows
            ]
        }  # fmt: skip

    def approve(self, args: ApprovalArgs) -> dict:
        self.s.engine.decide(args.approval_id, True, self.channel, args.answer)
        return {"approval_id": args.approval_id, "result": "approved"}

    def deny(self, args: ApprovalArgs) -> dict:
        self.s.engine.decide(args.approval_id, False, self.channel, args.answer)
        return {"approval_id": args.approval_id, "result": "denied"}

    def notify(self, args: NotifyArgs) -> dict:
        task = self._task(args)
        with self._store.tx() as db:
            db.get_one(Goal, task.goal_id).notification = args.notify
        return {"task_id": task.id, "notify": args.notify}

    async def server(self, _: NoArgs) -> dict:
        r = await snapshot(self.s.settings.data_dir)
        with self._store.sessions() as db:
            queued = len(db.scalars(select(Task.id).where(Task.state == TaskState.QUEUED)).all())
        return {
            "running": len(self.s.engine.runs), "queued": queued, "waiting_because": self.s.engine.waiting_reason,
            "emergency_stop": self.s.engine.emergency_stopped, "cpu_percent": r["cpu_percent"],
            "ram_free_mb": r["ram_total_mb"] - r["ram_used_mb"], "disk_free_mb": r["disk_free_mb"],
        }  # fmt: skip


def _norm(text: str) -> str:
    words = "".join(c if c.isalnum() else " " for c in text.casefold()).split()
    return " ".join(w for w in words if w not in ("the", "my", "project", "repo", "workspace"))
