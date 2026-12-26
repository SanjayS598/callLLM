import pytest
from starlette.testclient import TestClient


async def test_every_api_route_requires_the_token(client):
    for route in client.app.routes:
        for method in getattr(route, "methods", None) or []:
            if route.path == "/healthz":
                continue
            url = (
                route.path.replace("{task_id}", "1")
                .replace("{workspace_id}", "1")
                .replace("{approval_id}", "1")
            )
            for auth in ("", "Bearer wrong"):
                r = await client.request(method, url, headers={"Authorization": auth})
                assert r.status_code == 401, (method, url)


async def test_duplicate_key_creates_one_task(client, project):
    ws = await client.workspace(project)
    a = await client.goal(ws, "ask x", headers={"Idempotency-Key": "k1"})
    b = await client.goal(ws, "ask x", headers={"Idempotency-Key": "k1"})
    assert a["id"] == b["id"]
    assert len(await client.ok("GET", "/api/tasks")) == 1


async def test_paths_outside_allowed_roots_are_rejected(client, project, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (project.parent / "link").symlink_to(outside)
    (project.parent / ".ssh").mkdir()
    for bad in (
        outside,
        project.parent / "link",
        project.parent / ".ssh",
        project / ".." / ".." / "outside",
        project.parent,
        "relative",
    ):
        r = await client.post("/api/workspaces", json={"name": "x", "path": str(bad)})
        assert r.status_code == 422, bad
    listing = await client.ok("GET", "/api/directories", params={"path": str(project.parent)})
    assert listing["directories"] == [str(project.resolve())]


@pytest.mark.parametrize("command", ["a && b", "a | b", "a > f", "a; b", "a &", "'open"])
async def test_shell_syntax_in_commands_is_rejected(client, project, command):
    r = await client.post(
        "/api/workspaces", json={"name": "x", "path": str(project), "test_commands": [command]}
    )
    assert r.status_code == 422


async def test_workspace_edit_and_reregister(client, project):
    ws = await client.workspace(project, aliases=["store"])
    assert ws["is_git"] and ws["default_branch"] == "main"
    ws = await client.ok("PATCH", f"/api/workspaces/{ws['id']}", json={"autonomy": "autonomous"})
    assert ws["autonomy"] == "autonomous" and ws["aliases"] == ["store"]
    await client.ok("DELETE", f"/api/workspaces/{ws['id']}")
    assert await client.ok("GET", "/api/workspaces") == []
    assert (await client.workspace(project))["id"] == ws["id"]


async def test_status(client):
    status = await client.ok("GET", "/api/status")
    assert status["dev_mode"] and status["resources"]["ram_total_mb"] > 0


def test_stream_requires_token_and_delivers_events(make_app, settings, project):
    with TestClient(make_app()) as c:
        token = settings.token_path.read_text()
        with c.websocket_connect("/api/stream") as ws:
            ws.send_json({"token": "wrong"})
            assert ws.receive()["code"] == 4401
        with c.websocket_connect("/api/stream") as ws:
            ws.send_json({"token": token})
            assert ws.receive_json() == {"type": "ready"}
            auth = {"Authorization": f"Bearer {token}"}
            made = c.post(
                "/api/workspaces",
                headers=auth,
                json={"name": "w", "path": str(project), "preferred_agent": "fake"},
            )
            c.post(
                "/api/goals",
                headers=auth,
                json={"workspace_id": made.json()["id"], "title": "t", "instructions": "x"},
            )
            assert ws.receive_json()["data"]["to"] == "queued"
