from __future__ import annotations

import asyncio
import json
import sys
from contextlib import asynccontextmanager
from dataclasses import asdict
from pathlib import Path

from fastapi import (
    APIRouter,
    Depends,
    FastAPI,
    Header,
    HTTPException,
    Query,
    Request,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError, NoResultFound
from sqlalchemy.orm import joinedload

from backend.agents.base import AgentAdapter
from backend.agents.claude import ClaudeAdapter
from backend.agents.codex import CodexAdapter
from backend.agents.fake import FakeAdapter
from backend.api import schemas as s
from backend.api.communication import communication_routes
from backend.config import Settings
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
from backend.database.session import open_database
from backend.git import repo
from backend.monitoring.resources import snapshot
from backend.notifications.notifier import Notifier
from backend.orchestration.engine import Engine, NotPermitted
from backend.orchestration.goals import UnknownWorkspace, create_goal, next_run
from backend.orchestration.states import InvalidTransition
from backend.orchestration.store import EventBus, Store, event_json
from backend.runtime import Secrets
from backend.security.auth import load_or_create_token, token_matches
from backend.security.pin import PinGuard
from backend.security.process import isolate_children
from backend.services import Services
from backend.telephony.providers import DeliveryError, FakeTelephony, TelephonyProvider, TwilioTelephony
from backend.workspaces.paths import PathNotAllowed, resolve_directory

VIA = "dashboard"


def create_app(
    settings: Settings | None = None,
    adapters: dict[str, AgentAdapter] | None = None,
    telephony: TelephonyProvider | None = None,
) -> FastAPI:
    settings = settings or Settings()
    settings.data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    token = load_or_create_token(settings.token_path)
    store = Store(open_database(settings.db_path), EventBus())
    if adapters is None:
        adapters = {"claude": ClaudeAdapter(), "codex": CodexAdapter()}
        if settings.dev_mode:
            adapters["fake"] = FakeAdapter()
    settings.worktrees_dir.mkdir(parents=True, exist_ok=True)
    settings.ingress_files.mkdir(parents=True, exist_ok=True)
    if sys.platform == "linux":
        isolate_children([settings.data_dir, settings.ingress_files], [settings.worktrees_dir])
    engine = Engine(store, settings, adapters)
    secrets = Secrets(settings.secrets_path, settings.ingress_files)
    telephony = telephony or (FakeTelephony() if settings.dev_mode else TwilioTelephony(secrets))
    services = Services(settings, store, engine, secrets, PinGuard(store), telephony)
    notifier = Notifier(services)
    comms = communication_routes(
        services, notifier, load_or_create_token(settings.internal_token_path, 0o640)
    )

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        await engine.start()
        await notifier.start()
        await comms.start()
        yield
        await comms.stop()
        await notifier.stop()
        await engine.stop()

    app = FastAPI(title="CallLLM", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    # The desktop webview's fixed origins. Requests still need the token, and no cookies are used.
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[
            "tauri://localhost",
            "http://tauri.localhost",
            *(["http://localhost:1420"] if settings.dev_mode else []),
        ],
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
        allow_headers=["Authorization", "Content-Type", "Idempotency-Key"],
    )
    app.state.engine, app.state.store = engine, store
    app.state.services, app.state.notifier, app.state.comms = services, notifier, comms

    async def authorize(authorization: str = Header("")) -> None:
        scheme, _, given = authorization.partition(" ")
        if scheme.lower() != "bearer" or not token_matches(token, given):
            raise HTTPException(401, "Missing or invalid API token.")

    def handler(status: int):
        async def handle(_: Request, exc: Exception) -> JSONResponse:
            return JSONResponse({"detail": str(exc)}, status)

        return handle

    async def missing(_: Request, exc: Exception) -> JSONResponse:
        return JSONResponse({"detail": "Not found."}, 404)

    for kind, status in ((InvalidTransition, 409), (NotPermitted, 403), (PathNotAllowed, 422), (UnknownWorkspace, 404), (repo.GitError, 409), (DeliveryError, 502)):  # fmt: skip
        app.add_exception_handler(kind, handler(status))
    app.add_exception_handler(NoResultFound, missing)

    api = APIRouter(prefix="/api", dependencies=[Depends(authorize)])

    @app.get("/healthz")
    async def healthz():
        return {"ok": True}

    # Workspaces

    @api.get("/workspaces", response_model=list[s.WorkspaceOut])
    async def list_workspaces():
        with store.sessions() as db:
            return db.scalars(select(Workspace).where(~Workspace.archived).order_by(Workspace.name)).all()

    @api.post("/workspaces", response_model=s.WorkspaceOut, status_code=201)
    async def add_workspace(body: s.WorkspaceCreate):
        path = resolve_directory(body.path, settings.allowed_roots)
        is_git = await repo.is_repo_root(path)
        fields = body.model_dump(exclude={"path"})
        fields["default_branch"] = body.default_branch or (
            await repo.default_branch(path) if is_git else None
        )
        try:
            with store.tx() as db:
                ws = db.scalar(select(Workspace).where(Workspace.path == str(path)))
                if ws and not ws.archived:
                    raise HTTPException(409, "That directory is already registered.")
                ws = ws or Workspace(path=str(path))
                for k, v in {**fields, "is_git": is_git, "archived": False}.items():
                    setattr(ws, k, v)
                db.add(ws)
                db.flush()
                store.audit(db, VIA, "workspace.add", workspace_id=ws.id, path=str(path))
        except IntegrityError:
            raise HTTPException(409, "A workspace with that name already exists.") from None
        return ws

    @api.patch("/workspaces/{workspace_id}", response_model=s.WorkspaceOut)
    async def edit_workspace(workspace_id: int, body: s.WorkspaceUpdate):
        changes = body.model_dump(exclude_unset=True)
        if changes.get("name", "") is None:
            raise HTTPException(422, "A workspace needs a name.")
        try:
            with store.tx() as db:
                ws = db.get_one(Workspace, workspace_id)
                for k, v in changes.items():
                    setattr(ws, k, v)
                store.audit(db, VIA, "workspace.edit", workspace_id=ws.id, fields=sorted(changes))
        except IntegrityError:
            raise HTTPException(409, "A workspace with that name already exists.") from None
        return ws

    @api.delete("/workspaces/{workspace_id}", status_code=204)
    async def remove_workspace(workspace_id: int):
        """Forget the registration. Files and task history are kept."""
        with store.tx() as db:
            ws = db.get_one(Workspace, workspace_id)
            if any(r.workspace_id == ws.id for r in engine.runs.values()):
                raise HTTPException(409, "A task is running in that workspace.")
            ws.archived = True
            store.audit(db, VIA, "workspace.remove", workspace_id=ws.id)

    @api.get("/workspaces/{workspace_id}/git")
    async def workspace_git(workspace_id: int):
        with store.sessions() as db:
            ws = db.get_one(Workspace, workspace_id)
        return await repo.status(Path(ws.path)) if ws.is_git else {"branch": None, "changes": []}

    @api.get("/directories")
    async def directories(path: str | None = None):
        """Browse the server's directories to pick a workspace."""
        if path is None:
            return {
                "path": None,
                "directories": [str(r.expanduser().resolve()) for r in settings.allowed_roots],
            }
        here = resolve_directory(path, settings.allowed_roots, allow_root=True)
        found = []
        for child in sorted(here.iterdir(), key=lambda p: p.name.lower()):
            try:
                found.append(str(resolve_directory(str(child), settings.allowed_roots)))
            except (PathNotAllowed, OSError):
                continue
        return {"path": str(here), "directories": [d for d in found if not Path(d).name.startswith(".")]}

    # Tasks

    def load_task(task_id: int) -> Task:
        with store.sessions() as db:
            return db.scalars(select(Task).options(joinedload(Task.goal)).where(Task.id == task_id)).one()

    @api.post("/goals", response_model=s.TaskOut, status_code=201)
    async def add_goal(body: s.GoalCreate, idempotency_key: str | None = Header(None, max_length=150)):
        key = f"{VIA}:{idempotency_key}" if idempotency_key else None
        try:
            task_id, _ = create_goal(store, settings, body.model_dump(), VIA, key)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        engine.wake()
        return load_task(task_id)

    @api.get("/tasks", response_model=list[s.TaskOut])
    async def list_tasks(state: list[TaskState] = Query([]), workspace_id: int | None = None, limit: int = Query(100, ge=1, le=500)):  # fmt: skip
        query = select(Task).options(joinedload(Task.goal)).join(Goal, Task.goal_id == Goal.id)
        if state:
            query = query.where(Task.state.in_(state))
        if workspace_id:
            query = query.where(Goal.workspace_id == workspace_id)
        with store.sessions() as db:
            return db.scalars(query.order_by(Task.id.desc()).limit(limit)).all()

    @api.get("/tasks/{task_id}", response_model=s.TaskOut)
    async def get_task(task_id: int):
        return load_task(task_id)

    @api.get("/tasks/{task_id}/events")
    async def task_events(task_id: int, after: int = 0, limit: int = Query(500, ge=1, le=2000)):
        load_task(task_id)
        query = select(TaskEvent).where(TaskEvent.task_id == task_id, TaskEvent.id > after)
        with store.sessions() as db:
            return [event_json(e) for e in db.scalars(query.order_by(TaskEvent.id).limit(limit))]

    @api.get("/tasks/{task_id}/verification", response_model=list[s.VerificationOut])
    async def task_verification(task_id: int):
        query = select(VerificationResult).where(VerificationResult.task_id == task_id)
        with store.sessions() as db:
            return db.scalars(query.order_by(VerificationResult.id)).all()

    @api.get("/tasks/{task_id}/diff")
    async def task_diff(task_id: int):
        task = load_task(task_id)
        if not task.worktree or not task.base_sha or not Path(task.worktree).is_dir():
            return {"files": [], "diff": ""}
        tree = Path(task.worktree)
        return {
            "files": await repo.changed_files(tree, task.base_sha),
            "diff": await repo.diff(tree, task.base_sha),
        }

    def audited(task_id: int, action: str) -> None:
        with store.tx() as db:
            db.get_one(Task, task_id)
            store.audit(db, VIA, f"task.{action}", task_id=task_id)

    @api.post("/tasks/{task_id}/cancel", status_code=202)
    async def cancel_task(task_id: int):
        audited(task_id, "cancel")
        engine.cancel(task_id)

    @api.post("/tasks/{task_id}/pause", status_code=202)
    async def pause_task(task_id: int):
        audited(task_id, "pause")
        engine.pause(task_id)

    @api.post("/tasks/{task_id}/resume", status_code=202)
    async def resume_task(task_id: int):
        audited(task_id, "resume")
        engine.requeue(task_id)

    @api.post("/tasks/{task_id}/instructions", status_code=202)
    async def instruct_task(task_id: int, body: s.InstructionIn):
        audited(task_id, "instruct")
        return {"delivery": engine.instruct(task_id, body.text)}

    @api.post("/tasks/{task_id}/publish")
    async def publish_task(task_id: int, body: s.PublishIn):
        audited(task_id, "publish")
        return {"result": await engine.publish(task_id, body.pull_request)}

    @api.post("/tasks/{task_id}/discard", status_code=204)
    async def discard_task(task_id: int):
        audited(task_id, "discard")
        await engine.discard(task_id)

    @api.get("/schedules", response_model=list[s.ScheduleOut])
    async def schedules():
        with store.sessions() as db:
            return db.scalars(select(Schedule).order_by(Schedule.next_run_at)).all()

    @api.post("/schedules", response_model=s.ScheduleOut, status_code=201)
    async def add_schedule(body: s.ScheduleIn):
        days = sorted(set(body.days))
        with store.tx() as db:
            db.get_one(Workspace, body.goal.workspace_id)
            row = Schedule(goal=body.goal.model_dump(exclude={"depends_on"}), days=days, at=body.at)
            row.next_run_at = next_run(days, body.at, services.config.timezone)
            db.add(row)
            store.audit(db, VIA, "schedule.add", title=body.goal.title)
        return row

    @api.delete("/schedules/{schedule_id}", status_code=204)
    async def remove_schedule(schedule_id: int):
        with store.tx() as db:
            db.delete(db.get_one(Schedule, schedule_id))
            store.audit(db, VIA, "schedule.remove", schedule_id=schedule_id)

    @api.post("/tasks/{task_id}/priority", response_model=s.TaskOut)
    async def prioritize_task(task_id: int, body: s.PriorityIn):
        with store.tx() as db:
            db.get_one(Task, task_id).priority = body.priority
        return load_task(task_id)

    # Approvals

    @api.get("/approvals", response_model=list[s.ApprovalOut])
    async def approvals(status: str | None = None, limit: int = Query(100, ge=1, le=500)):
        query = select(Approval).order_by(Approval.id.desc()).limit(limit)
        if status:
            query = query.where(Approval.status == status)
        with store.sessions() as db:
            return db.scalars(query).all()

    @api.post("/approvals/{approval_id}", response_model=s.ApprovalOut)
    async def decide(approval_id: int, body: s.DecisionIn):
        try:
            engine.decide(approval_id, body.allow, VIA, body.answer)
        except ValueError as exc:
            if isinstance(exc, InvalidTransition):
                raise
            raise HTTPException(422, str(exc)) from None
        with store.sessions() as db:
            return db.get_one(Approval, approval_id)

    # Server

    @api.get("/agents")
    async def agents():
        return [asdict(a) for a in await asyncio.gather(*(a.detect() for a in adapters.values()))]

    @api.get("/status")
    async def status():
        with store.sessions() as db:
            counts = dict(db.execute(select(Task.state, func.count()).group_by(Task.state)).all())
            pending = db.scalar(
                select(func.count()).select_from(Approval).where(Approval.status == "pending")
            )
        return {
            "dev_mode": settings.dev_mode,
            "tasks": counts,
            "running": sorted(engine.runs),
            "pending_approvals": pending,
            "emergency_stop": engine.emergency_stopped,
            "waiting_reason": engine.waiting_reason,
            "max_concurrent_agents": store.get_setting(
                "max_concurrent_agents", settings.max_concurrent_agents
            ),
            "resources": await snapshot(settings.data_dir),
        }

    @api.post("/emergency-stop")
    async def emergency_stop(body: s.SwitchIn):
        with store.tx() as db:
            store.audit(db, VIA, "emergency_stop", on=body.on)
        return {"stopped": engine.set_emergency_stop(body.on)}

    @api.put("/limits")
    async def limits(body: s.LimitsIn):
        store.set_setting("max_concurrent_agents", body.max_concurrent_agents)
        engine.wake()
        return body

    api.include_router(comms.management)
    app.include_router(api)
    app.include_router(comms.internal)

    @app.websocket("/api/stream")
    async def stream(ws: WebSocket):
        """Live events. The first message must be {"token": "..."}; tokens stay out of URLs."""
        await ws.accept()
        try:
            hello = json.loads(await asyncio.wait_for(ws.receive_text(), 10))
            if not isinstance(hello, dict) or not token_matches(token, str(hello.get("token", ""))):
                raise ValueError
        except (TimeoutError, ValueError):
            await ws.close(4401)
            return
        except WebSocketDisconnect:
            return
        with store.bus.subscribe() as queue:
            await ws.send_json({"type": "ready"})
            closed = asyncio.create_task(ws.receive_text())
            try:
                while True:
                    item = asyncio.create_task(queue.get())
                    await asyncio.wait({item, closed}, return_when=asyncio.FIRST_COMPLETED)
                    if closed.done():
                        item.cancel()
                        closed.exception()
                        return
                    message = item.result()
                    await ws.send_json(message)
                    if message["type"] == "overflow":
                        await ws.close(4408)
                        return
            except WebSocketDisconnect:
                pass
            finally:
                closed.cancel()

    return app
