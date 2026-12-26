"""Engine behavior with the fake agent, but real Git, processes, and SQLite."""

import asyncio

import httpx
import pytest

from tests.conftest import Client, sh


async def test_verified_change_completes_in_isolated_worktree(client, project):
    (project / "README").write_text("my uncommitted edit\n")
    ws = await client.workspace(project, test_commands=["grep -q hi new.txt"], autonomy="autonomous")
    task = await client.goal(ws, "write new.txt hi")
    task = await client.until(task["id"], "completed", "failed", "partially_completed", "blocked")
    assert task["state"] == "completed", task["state_reason"]
    assert task["report"]["files"] == [{"path": "new.txt", "change": "created"}]
    assert task["report"]["verification"][0]["passed"]
    assert not (project / "new.txt").exists()
    assert (project / "README").read_text() == "my uncommitted edit\n"
    assert "Do it" in sh(project, "git", "log", "-1", "--format=%s", task["branch"])
    diff = await client.ok("GET", f"/api/tasks/{task['id']}/diff")
    assert "+hi" in diff["diff"]


async def test_inspection_and_verification_leave_no_trace(client, project):
    ws = await client.workspace(project, test_commands=["mkdir -p cache/deep", "touch cache/deep/junk.pyc"])
    task = await client.goal(ws, "write new.txt hi")
    task = await client.until(task["id"], "completed")
    assert [f["path"] for f in task["report"]["files"]] == ["new.txt"]
    await client.ok("GET", f"/api/tasks/{task['id']}/diff")
    assert sh(task["worktree"], "git", "status", "--porcelain").split() == ["??", "new.txt"]  # Not staged.


async def test_failed_verification_is_never_reported_complete(client, project):
    ws = await client.workspace(project, test_commands=["false"], autonomy="autonomous")
    task = await client.goal(ws, "write a.txt x", max_retries=2)
    task = await client.until(task["id"], "partially_completed", "completed", "failed")
    assert task["state"] == "partially_completed"
    assert task["attempt"] == 2
    assert len(await client.ok("GET", f"/api/tasks/{task['id']}/verification")) == 3


async def test_developer_mode_neither_retries_nor_commits(client, project):
    ws = await client.workspace(project, test_commands=["false"])
    task = await client.goal(ws, "write a.txt x")
    task = await client.until(task["id"], "partially_completed")
    assert task["attempt"] == 0
    assert sh(project, "git", "rev-parse", "main") == sh(project, "git", "rev-parse", task["branch"])


async def test_no_verification_commands_means_not_verified(client, project):
    ws = await client.workspace(project)
    task = await client.goal(ws, "write a.txt x")
    task = await client.until(task["id"], "partially_completed", "completed")
    assert task["state"] == "partially_completed" and "Not verified" in task["state_reason"]


async def test_agent_failure_and_unavailable_agent(client, project):
    ws = await client.workspace(project)
    failed = await client.goal(ws, "fail boom")
    assert (await client.until(failed["id"], "failed"))["state_reason"] == "boom"
    blocked = await client.goal(ws, "x", agent="codex")
    await client.until(blocked["id"], "blocked")


async def test_approval_flow_and_double_decision(client, project):
    ws = await client.workspace(project, test_commands=["true"])
    task = await client.goal(ws, "run git push origin main\nwrite a.txt x")
    await client.until(task["id"], "awaiting_approval")
    [approval] = await client.ok("GET", "/api/approvals?status=pending")
    assert approval["risk"] == "high"
    with pytest.raises(PermissionError):
        client.app.state.engine.decide(approval["id"], True, "sms")
    await client.ok("POST", f"/api/approvals/{approval['id']}", json={"allow": True})
    again = await client.post(f"/api/approvals/{approval['id']}", json={"allow": False})
    assert again.status_code == 409
    await client.until(task["id"], "completed")
    events = await client.ok("GET", f"/api/tasks/{task['id']}/events")
    assert any("approved: git push" in e["summary"] for e in events)


async def test_clarification_answer_reaches_agent(client, project):
    ws = await client.workspace(project)
    task = await client.goal(ws, "ask Fixed or external pricing?")
    await client.until(task["id"], "awaiting_clarification")
    [q] = await client.ok("GET", "/api/approvals?status=pending")
    assert (await client.post(f"/api/approvals/{q['id']}", json={"allow": True})).status_code == 422
    await client.ok("POST", f"/api/approvals/{q['id']}", json={"allow": True, "answer": "fixed"})
    await client.until(task["id"], "partially_completed")
    events = await client.ok("GET", f"/api/tasks/{task['id']}/events")
    assert any("answer: fixed" in e["summary"] for e in events)


async def test_cancel_pause_resume(client, project):
    ws = await client.workspace(project)
    task = await client.goal(ws, "sleep 30")
    await client.until(task["id"], "running")
    await client.ok("POST", f"/api/tasks/{task['id']}/pause")
    await client.until(task["id"], "paused")
    await client.ok("POST", f"/api/tasks/{task['id']}/resume")
    # The fake agent ignores the resume prompt, so the resumed session ends at once.
    await client.until(task["id"], "partially_completed")
    other = await client.goal(ws, "sleep 30")
    await client.until(other["id"], "running")
    await client.ok("POST", f"/api/tasks/{other['id']}/cancel")
    await client.until(other["id"], "canceled")
    await client.ok("POST", f"/api/tasks/{other['id']}/cancel")  # Repeating a cancel is harmless.
    assert (await client.post(f"/api/tasks/{task['id']}/cancel")).status_code == 409


async def test_follow_up_continues_same_worktree(client, project):
    ws = await client.workspace(project, test_commands=["true"])
    task = await client.goal(ws, "write a.txt x")
    first = await client.until(task["id"], "completed")
    await client.ok("POST", f"/api/tasks/{task['id']}/instructions", json={"text": "write b.txt y"})
    await client.until(task["id"], "queued", "planning", "running", "verifying")
    second = await client.until(task["id"], "completed")
    assert second["worktree"] == first["worktree"]
    assert {f["path"] for f in second["report"]["files"]} == {"a.txt", "b.txt"}


async def test_concurrency_limit_and_emergency_stop(client, project):
    ws = await client.workspace(project)
    ids = [(await client.goal(ws, "sleep 30"))["id"] for _ in range(3)]
    await client.until(ids[0], "running")
    await client.until(ids[1], "running")
    await asyncio.sleep(0.2)
    assert (await client.ok("GET", f"/api/tasks/{ids[2]}"))["state"] == "queued"
    assert (await client.ok("POST", "/api/emergency-stop", json={"on": True}))["stopped"] == 2
    await client.until(ids[0], "paused")
    await asyncio.sleep(0.2)
    assert (await client.ok("GET", f"/api/tasks/{ids[2]}"))["state"] == "queued"


async def test_runtime_limit(client, project):
    ws = await client.workspace(project)
    task = await client.goal(ws, "sleep 30")
    await client.until(task["id"], "running")
    client.app.state.engine.cancel(task["id"])
    await client.until(task["id"], "canceled")
    create = client.app.state.engine
    with create.store.tx() as db:
        from backend.database.models import Task

        db.get_one(Task, task["id"]).max_runtime_s = 1
        db.get_one(Task, task["id"]).session_id = None
    await client.ok("POST", f"/api/tasks/{task['id']}/resume")
    done = await client.until(task["id"], "failed")
    assert "maximum runtime" in done["state_reason"]


async def test_restart_marks_active_tasks_interrupted(make_app, settings, project):
    first = make_app()
    auth = {"Authorization": f"Bearer {settings.token_path.read_text()}"}
    async with first.router.lifespan_context(first):
        async with Client(transport=httpx.ASGITransport(first), base_url="http://t", headers=auth) as c:
            ws = await c.workspace(project)
            task = await c.goal(ws, "sleep 30")
            await c.until(task["id"], "running")
            # A second engine on the same database stands in for a crash and restart.
            second = make_app()
            second.state.engine.recover()
            state = await c.ok("GET", f"/api/tasks/{task['id']}")
            assert state["state"] == "interrupted"
            assert "saved session" in state["state_reason"]


@pytest.mark.live
async def test_live_goals_run_on_both_agents_at_once(make_app, settings, project):
    from backend.agents.claude import ClaudeAdapter
    from backend.agents.codex import CodexAdapter

    app = make_app({"claude": ClaudeAdapter(), "codex": CodexAdapter()})
    auth = {"Authorization": f"Bearer {settings.token_path.read_text()}"}
    async with app.router.lifespan_context(app):
        async with Client(transport=httpx.ASGITransport(app), base_url="http://t", headers=auth) as c:
            ws = await c.workspace(project, test_commands=["grep -qx hi new.txt"], autonomy="autonomous")
            ask = "Create new.txt containing exactly the line: hi"
            ids = [
                (await c.goal(ws, ask, agent="claude", model="haiku"))["id"],
                (await c.goal(ws, ask, agent="codex"))["id"],
            ]
            for task_id in ids:
                task = await c.until(
                    task_id, "completed", "failed", "blocked", "partially_completed", timeout=60
                )
                assert task["state"] == "completed", task["state_reason"]
                assert task["report"]["files"] == [{"path": "new.txt", "change": "created"}]
