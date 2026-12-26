import asyncio
import subprocess

import httpx
import pytest

from backend.agents.fake import FakeAdapter
from backend.api.app import create_app
from backend.config import Settings


def sh(cwd, *args):
    return subprocess.run(args, cwd=cwd, check=True, capture_output=True, text=True).stdout


@pytest.fixture
def project(tmp_path):
    path = tmp_path / "code" / "shop"
    path.mkdir(parents=True)
    sh(path, "git", "init", "-q", "-b", "main")
    sh(path, "git", "config", "user.email", "t@example.com")
    sh(path, "git", "config", "user.name", "T")
    (path / "README").write_text("hello\n")
    sh(path, "git", "add", ".")
    sh(path, "git", "commit", "-qm", "init")
    return path


@pytest.fixture
def settings(tmp_path):
    return Settings(
        data_dir=tmp_path / "data", allowed_roots=[tmp_path / "code"], dev_mode=True,
        min_free_ram_mb=0, min_free_disk_mb=0,
    )  # fmt: skip


class Client(httpx.AsyncClient):
    async def ok(self, method, url, **kw):
        r = await self.request(method, url, **kw)
        assert r.is_success, f"{r.status_code} {r.text}"
        return r.json() if r.content else None

    async def workspace(self, path, **kw):
        body = {"name": path.name, "path": str(path), "preferred_agent": "fake", **kw}
        return await self.ok("POST", "/api/workspaces", json=body)

    async def goal(self, ws, instructions, headers=None, **kw):
        body = {"workspace_id": ws["id"], "title": "Do it", "instructions": instructions, **kw}
        return await self.ok("POST", "/api/goals", json=body, headers=headers)

    async def until(self, task_id, *states, timeout=15):
        try:
            async with asyncio.timeout(timeout):
                while True:
                    task = await self.ok("GET", f"/api/tasks/{task_id}")
                    if task["state"] in states:
                        return task
                    await asyncio.sleep(0.02)
        except TimeoutError:
            waiting = [a["action"] for a in await self.ok("GET", "/api/approvals?status=pending")]
            events = [e["summary"][:200] for e in await self.ok("GET", f"/api/tasks/{task_id}/events")][-6:]
            pytest.fail(
                f"Task {task_id} stayed {task['state']}. Waiting for: {waiting}. Last events: {events}"
            )


@pytest.fixture
def make_app(settings):
    return lambda adapters=None: create_app(settings, adapters or {"fake": FakeAdapter()})


@pytest.fixture
async def client(make_app, settings):
    app = make_app()
    async with app.router.lifespan_context(app):
        auth = {"Authorization": f"Bearer {settings.token_path.read_text()}"}
        async with Client(transport=httpx.ASGITransport(app), base_url="http://test", headers=auth) as c:
            c.app = app
            yield c
