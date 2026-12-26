from __future__ import annotations

import asyncio
import logging
import shlex
import time
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy import or_, select
from sqlalchemy.orm import joinedload

from backend.agents.base import AgentAdapter, AgentEvent, ApprovalRequest, Decision, TurnResult, TurnSpec
from backend.approvals.policy import channel_may_decide
from backend.config import Settings
from backend.database.models import (
    Approval,
    Goal,
    Task,
    TaskEvent,
    TaskState,
    VerificationResult,
    Workspace,
    now,
)
from backend.git import repo
from backend.monitoring.resources import shortage
from backend.orchestration.prompts import RESUME_PROMPT, fix_prompt, goal_prompt
from backend.orchestration.states import ACTIVE, FINISHED, InvalidTransition
from backend.orchestration.store import Store
from backend.security.process import run_command
from backend.security.redact import redact
from backend.workspaces.paths import PathNotAllowed, resolve_directory

log = logging.getLogger(__name__)
S = TaskState


class NotPermitted(PermissionError):
    pass


@dataclass
class Run:
    workspace_id: int
    exclusive: bool
    job: asyncio.Task | None = None
    stop_state: TaskState | None = None
    stop_reason: str = ""
    waiting: set[int] = field(default_factory=set)
    left: float = 0


class Engine:
    """Runs queued tasks: agent turns, approvals, verification, retries, and reports."""

    def __init__(self, store: Store, settings: Settings, adapters: dict[str, AgentAdapter]):
        self.store, self.settings, self.adapters = store, settings, adapters
        self.runs: dict[int, Run] = {}
        self._waiters: dict[int, asyncio.Future[Decision]] = {}
        self._wake = asyncio.Event()
        self._loop_job: asyncio.Task | None = None
        self.waiting_reason: str | None = None

    # Lifecycle

    async def start(self) -> None:
        self.recover()
        self._loop_job = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        if self._loop_job:
            self._loop_job.cancel()
            await asyncio.gather(self._loop_job, return_exceptions=True)
        jobs = [
            r.job for i, r in list(self.runs.items()) if self._halt(i, S.INTERRUPTED, "The server stopped.")
        ]
        await asyncio.gather(*jobs, return_exceptions=True)

    def recover(self) -> None:
        """After a restart nothing is running, so mark such tasks rather than rerunning them."""
        with self.store.tx() as db:
            for task in db.scalars(select(Task).where(Task.state.in_(ACTIVE))):
                self.store.expire_task_approvals(db, task.id)
                how = "Resume continues its saved session." if task.session_id else "Resume starts it again."
                self.store.transition(db, task, S.INTERRUPTED, f"The server restarted while this ran. {how}")

    def wake(self) -> None:
        self._wake.set()

    # Commands

    @property
    def emergency_stopped(self) -> bool:
        return self.store.get_setting("emergency_stop", False)

    def set_emergency_stop(self, on: bool) -> int:
        self.store.set_setting("emergency_stop", on)
        if not on:
            self.wake()
            return 0
        return sum(self._halt(i, S.PAUSED, "Emergency stop.") for i in list(self.runs))

    def cancel(self, task_id: int) -> None:
        if not self._halt(task_id, S.CANCELED, "Canceled by the user."):
            self.store.move(task_id, S.CANCELED, "Canceled by the user.")

    def pause(self, task_id: int) -> None:
        if not self._halt(task_id, S.PAUSED, "Paused by the user."):
            self.store.move(task_id, S.PAUSED, "Paused by the user.")

    def requeue(self, task_id: int, instruction: str | None = None) -> None:
        """Resume, retry, or continue a task that is not running."""
        with self.store.tx() as db:
            task = db.get_one(Task, task_id)
            if task_id in self.runs:
                raise InvalidTransition(f"Task {task_id} is still running.")
            self.store.transition(db, task, S.QUEUED, "Requested by the user.")
            task.attempt = 0
            if instruction:
                task.pending_instructions = [*task.pending_instructions, instruction]
        self.wake()

    def switch_agent(self, task_id: int, agent: str) -> None:
        """Hand a stopped task to another agent, which continues in the same worktree."""
        if agent not in self.adapters:
            raise ValueError(f"The {agent} agent is not available on this server.")
        with self.store.tx() as db:
            task = db.get_one(Task, task_id)
            if task_id in self.runs:
                raise InvalidTransition(f"Task {task_id} is running. Pause it first, then switch agents.")
            task.agent, task.model, task.session_id = agent, None, None
            self.store.add_event(db, task_id, "agent", f"Switched to {agent}")
            if task.state != S.QUEUED:
                self.store.transition(db, task, S.QUEUED, f"Switched to {agent} by the user.")
        self.wake()

    def instruct(self, task_id: int, text: str) -> str:
        """Deliver now if finished, or after the current turn if running."""
        with self.store.tx() as db:
            task = db.get_one(Task, task_id)
            state = TaskState(task.state)
            if state not in FINISHED or task_id in self.runs:
                task.pending_instructions = [*task.pending_instructions, text]
                self.store.add_event(db, task_id, "instruction", text)
                return "queued_for_next_turn"
        self.requeue(task_id, text)
        return "restarted"

    def decide(self, approval_id: int, allowed: bool, via: str, answer: str | None = None) -> None:
        with self.store.tx() as db:
            approval = db.get_one(Approval, approval_id)
            # Refusing is always safe, so any channel may deny.
            if allowed and not channel_may_decide(via, approval.risk):
                raise NotPermitted(f"This is a {approval.risk}-risk action and cannot be approved by {via}.")
            if allowed and approval.kind == "clarification" and not answer:
                raise ValueError("A clarification needs an answer.")
            if approval.expires_at <= now():
                raise InvalidTransition("That request has expired.")
            if not self.store.close_approval(
                db, approval_id, "approved" if allowed else "denied", via, answer
            ):
                raise InvalidTransition(f"That request was already {approval.status}.")
            self.store.audit(
                db, via, "approval.approve" if allowed else "approval.deny", approval_id=approval_id
            )
        waiter = self._waiters.get(approval_id)
        if waiter and not waiter.done():
            waiter.set_result(Decision(allowed, answer))

    def _halt(self, task_id: int, state: TaskState, reason: str) -> bool:
        run = self.runs.get(task_id)
        if not run or not run.job:
            return False
        if run.stop_state is None:
            run.stop_state, run.stop_reason = state, reason
            run.job.cancel()
        elif state == S.CANCELED:
            run.stop_state, run.stop_reason = state, reason
        return True

    # Scheduling

    async def _loop(self) -> None:
        while True:
            try:
                self._dispatch()
            except Exception:
                log.exception("Scheduling failed")
            self._wake.clear()
            try:
                await asyncio.wait_for(self._wake.wait(), 5)
            except TimeoutError:
                pass

    def _dispatch(self) -> None:
        limit = self.store.get_setting("max_concurrent_agents", self.settings.max_concurrent_agents)
        self.waiting_reason = "Emergency stop is on." if self.emergency_stopped else None
        if self.waiting_reason or len(self.runs) >= limit:
            return
        s = self.settings
        with self.store.sessions() as db:
            queued = db.execute(
                select(Task.id, Workspace.id, Workspace.is_git, Task.autonomy)
                .join(Goal, Task.goal_id == Goal.id)
                .join(Workspace, Goal.workspace_id == Workspace.id)
                .where(Task.state == S.QUEUED, or_(Task.not_before.is_(None), Task.not_before <= now()))
                .order_by(Task.priority.desc(), Task.id)
            ).all()
        for task_id, workspace_id, is_git, autonomy in queued:
            if len(self.runs) >= limit:
                return
            self.waiting_reason = shortage(s.data_dir, s.min_free_ram_mb, s.min_free_disk_mb)
            if self.waiting_reason:
                return
            # Without a worktree, two writers would share one directory.
            exclusive = not is_git and autonomy != "read_only"
            if exclusive and any(r.exclusive and r.workspace_id == workspace_id for r in self.runs.values()):
                continue
            run = self.runs[task_id] = Run(workspace_id, exclusive)
            run.job = asyncio.create_task(self._supervise(task_id, run))

    async def _supervise(self, task_id: int, run: Run) -> None:
        state, reason = S.FAILED, "Internal error."
        try:
            state, reason = await self._execute(task_id, run)
        except asyncio.CancelledError:
            state, reason = run.stop_state or S.INTERRUPTED, run.stop_reason or "The run was stopped."
        except TimeoutError:
            state, reason = S.FAILED, "The task reached its maximum runtime. Partial work is preserved."
        except (repo.GitError, PathNotAllowed, FileNotFoundError) as exc:
            state, reason = S.BLOCKED, str(exc)
        except Exception as exc:
            log.exception("Task %s crashed", task_id)
            reason = f"Internal error: {exc}"
        finally:
            if run.stop_state:
                state, reason = run.stop_state, run.stop_reason
            try:
                report = await self._report(task_id, state, reason)
                with self.store.tx() as db:
                    task = db.get_one(Task, task_id)
                    self.store.expire_task_approvals(db, task_id)
                    task.report = report
                    self.store.transition(db, task, state, reason)
            except Exception:
                log.exception("Could not record the outcome of task %s", task_id)
            finally:
                self.runs.pop(task_id, None)
                self.wake()

    # Execution

    def _load(self, task_id: int) -> Task:
        with self.store.sessions() as db:
            query = select(Task).options(joinedload(Task.goal).joinedload(Goal.workspace))
            return db.scalars(query.where(Task.id == task_id)).one()

    async def _execute(self, task_id: int, run: Run) -> tuple[TaskState, str]:
        self.store.move(task_id, S.PLANNING)
        task = self._load(task_id)
        adapter = self.adapters.get(task.agent)
        if not adapter:
            return S.BLOCKED, f"The {task.agent} agent is not available on this server."
        status = await adapter.detect()
        if not status.installed or status.authenticated is False:
            return S.BLOCKED, status.detail or f"{task.agent} is not ready."

        async with asyncio.timeout(task.max_runtime_s) as deadline:
            cwd = await self._prepare(task)
            task = self._load(task_id)
            prompt = RESUME_PROMPT if task.session_id else goal_prompt(task.goal, task)
            if task.worktree and not task.session_id:
                prompt += "\n\nEarlier work on this goal may already be in this directory. Review it before continuing."
            if extra := self._take_instructions(task_id):
                prompt = extra if task.session_id else f"{prompt}\n\n## Further instructions\n{extra}"

            while True:
                self.store.move(task_id, S.RUNNING)
                result = await self._turn(task_id, run, adapter, task, cwd, prompt, deadline)
                if not result.ok:
                    kind = result.error_kind
                    if kind == "auth":
                        return S.BLOCKED, f"{task.agent} needs you to sign in again: {result.error}"
                    if kind == "usage_limit":
                        return S.BLOCKED, f"{task.agent} reached a usage limit: {result.error}"
                    return S.FAILED, result.error or "The agent stopped without finishing."
                if extra := self._take_instructions(task_id):
                    prompt = extra
                    continue
                if task.autonomy == "read_only":
                    return S.COMPLETED, "The agent answered. Nothing was modified."

                self.store.move(task_id, S.VERIFYING)
                checks = await self._verify(task, cwd)
                failures = [(c.command, c.output) for c in checks if not c.passed]
                if extra := self._take_instructions(task_id):
                    prompt = extra
                    continue
                if not failures:
                    return await self._finish(task, cwd, bool(checks))
                iterates = task.autonomy in ("autonomous", "extended")
                attempt = self._load(task_id).attempt
                if not iterates or attempt >= task.max_retries:
                    await self._commit(task, cwd)
                    return (
                        S.PARTIALLY_COMPLETED,
                        f"{len(failures)} of {len(checks)} verification commands failed.",
                    )
                with self.store.tx() as db:
                    db.get_one(Task, task_id).attempt = attempt + 1
                    self.store.add_event(
                        db, task_id, "retry", f"Fixing failures, retry {attempt + 1} of {task.max_retries}"
                    )
                prompt = fix_prompt(failures)

    async def _prepare(self, task: Task) -> Path:
        ws = task.goal.workspace
        source = resolve_directory(ws.path, self.settings.allowed_roots)
        if task.autonomy == "read_only":
            return source
        if not ws.is_git:
            if not ws.allow_non_git:
                raise PathNotAllowed(
                    "This workspace is not a Git repository and editing it in place is not enabled."
                )
            return source
        if task.worktree:
            if not Path(task.worktree).is_dir():
                raise repo.GitError("This task's worktree is missing.")
            return Path(task.worktree)
        target = self.settings.worktrees_dir.resolve() / str(ws.id) / f"task-{task.id}"
        branch = repo.branch_name(task.id, task.goal.title)
        base_sha = await repo.add_worktree(source, target, branch, ws.default_branch or "HEAD")
        with self.store.tx() as db:
            row = db.get_one(Task, task.id)
            row.worktree, row.branch, row.base_sha = str(target), branch, base_sha
            self.store.add_event(db, task.id, "git", f"Created branch {branch}", {"base": base_sha})
        for command in ws.setup_commands:
            result = await run_command(shlex.split(command), target, self.settings.verification_timeout_s)
            self.store.event(
                task.id, "setup", f"{command} exited {result.exit_code}", {"output": result.output[-4000:]}
            )
            if not result.ok:
                raise repo.GitError(f"Workspace setup failed: {command}")
        return target

    async def _turn(self, task_id, run, adapter, task, cwd, prompt, deadline) -> TurnResult:
        loop = asyncio.get_running_loop()

        def on_event(event: AgentEvent) -> None:
            with self.store.tx() as db:
                if event.kind == "session":
                    db.get_one(Task, task_id).session_id = event.data["session_id"]
                self.store.add_event(db, task_id, event.kind, event.summary, event.data)

        async def on_approval(request: ApprovalRequest) -> Decision:
            waiting = S.AWAITING_CLARIFICATION if request.kind == "clarification" else S.AWAITING_APPROVAL
            with self.store.tx() as db:
                approval = self.store.create_approval(
                    db, task_id, self.settings.approval_ttl_s,
                    kind=request.kind, action=request.action, reason=request.reason,
                    risk=request.risk, risk_detail=request.risk_detail,
                )  # fmt: skip
                self.store.transition(db, db.get_one(Task, task_id), waiting, request.action[:500])
            future = self._waiters[approval.id] = loop.create_future()
            if not run.waiting:  # Time spent waiting for the user does not use up the runtime.
                run.left = deadline.when() - loop.time()
                deadline.reschedule(None)
            run.waiting.add(approval.id)
            try:
                return await asyncio.wait_for(future, self.settings.approval_ttl_s)
            except TimeoutError:
                with self.store.tx() as db:
                    self.store.close_approval(db, approval.id, "expired", "system")
                return Decision(False, "The request expired without an answer.")
            finally:
                self._waiters.pop(approval.id, None)
                run.waiting.discard(approval.id)
                if not run.waiting and run.stop_state is None:
                    deadline.reschedule(loop.time() + run.left)
                    self.store.move(task_id, S.RUNNING)

        ws = task.goal.workspace
        spec = TurnSpec(
            prompt=prompt,
            cwd=cwd,
            autonomy=task.autonomy,
            model=task.model,
            session_id=self._load(task_id).session_id,
            allowed_commands=[*ws.lint_commands, *ws.test_commands, *ws.build_commands],
        )
        return await adapter.run_turn(spec, on_event, on_approval)

    async def _verify(self, task: Task, cwd: Path) -> list[VerificationResult]:
        ws, results = task.goal.workspace, []
        attempt = self._load(task.id).attempt
        for kind, commands in (
            ("lint", ws.lint_commands),
            ("test", ws.test_commands),
            ("build", ws.build_commands),
        ):
            for command in commands:
                began = time.monotonic()
                out = await run_command(shlex.split(command), cwd, self.settings.verification_timeout_s)
                text = redact(out.output[-20_000:]) + ("\n[timed out]" if out.timed_out else "")
                row = VerificationResult(
                    task_id=task.id, attempt=attempt, kind=kind, command=command, exit_code=out.exit_code,
                    passed=out.ok, duration_s=round(time.monotonic() - began, 2), output=text,
                )  # fmt: skip
                with self.store.tx() as db:
                    db.add(row)
                    verdict = "passed" if out.ok else "failed"
                    self.store.add_event(
                        db, task.id, "verification", f"{kind} {verdict}: {command}", {"output": text[-4000:]}
                    )
                results.append(row)
        return results

    async def _finish(self, task: Task, cwd: Path, verified: bool) -> tuple[TaskState, str]:
        if task.base_sha and not await repo.changed_files(cwd, task.base_sha):
            return S.PARTIALLY_COMPLETED, "The agent finished without changing any files."
        await self._commit(task, cwd)
        if not verified:
            return S.PARTIALLY_COMPLETED, "Not verified: this workspace has no test, lint, or build commands."
        return S.COMPLETED, "All verification commands passed."

    async def _commit(self, task: Task, cwd: Path) -> None:
        if task.autonomy not in ("autonomous", "extended") or not task.base_sha:
            return
        sha = await repo.commit_all(cwd, f"{task.goal.title}\n\nCallLLM task {task.id} ({task.agent})")
        if sha:
            self.store.event(task.id, "git", f"Committed {sha[:10]}", {"commit": sha})

    def _take_instructions(self, task_id: int) -> str:
        with self.store.tx() as db:
            task = db.get_one(Task, task_id)
            items, task.pending_instructions = task.pending_instructions, []
        return "\n\n".join(items)

    async def _report(self, task_id: int, state: TaskState, reason: str) -> dict:
        task = self._load(task_id)
        with self.store.sessions() as db:
            last = db.scalars(
                select(TaskEvent)
                .where(TaskEvent.task_id == task_id, TaskEvent.kind == "message")
                .order_by(TaskEvent.id.desc())
            ).first()
            checks = db.scalars(
                select(VerificationResult)
                .where(VerificationResult.task_id == task_id)
                .order_by(VerificationResult.id.desc())
            ).all()
        latest = {}
        for check in checks:
            latest.setdefault((check.kind, check.command), check)
        files, files_error = [], None
        if task.worktree and task.base_sha:
            try:
                files = await repo.changed_files(Path(task.worktree), task.base_sha)
            except (repo.GitError, OSError) as exc:
                files_error = str(exc)
        return {
            "objective": task.goal.instructions,
            "status": state,
            "reason": redact(reason),
            "agent": task.agent,
            "agent_summary": last.summary if last else "",
            "acceptance_criteria": task.goal.acceptance_criteria,
            "criteria_note": "Criteria are not checked individually; see the verification results.",
            "files": files,
            "files_error": files_error,
            "verification": [
                {"kind": c.kind, "command": c.command, "passed": c.passed, "exit_code": c.exit_code}
                for c in reversed(list(latest.values()))
            ],
            "branch": task.branch,
            "duration_s": round((now() - task.started_at).total_seconds()) if task.started_at else None,
        }
