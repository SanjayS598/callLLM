"""Reviews, dependencies, schedules, and publishing, with the fake agent and real Git."""

from datetime import UTC, datetime

import pytest
from sqlalchemy import select

from backend.database.models import Schedule
from backend.orchestration.goals import next_run
from tests.conftest import sh


async def test_review_feedback_is_fixed_before_completion(client, project):
    ws = await client.workspace(project, test_commands=["true"], autonomy="autonomous")
    task = await client.goal(ws, "write a.txt needs-review", reviewer="fake")
    task = await client.until(task["id"], "completed", "partially_completed", "failed")
    assert task["state"] == "completed" and task["attempt"] == 1
    diff = (await client.ok("GET", f"/api/tasks/{task['id']}/diff"))["diff"]
    assert "+reviewed" in diff and "needs-review" not in diff


async def test_unresolved_review_is_not_reported_complete(client, project):
    ws = await client.workspace(project, test_commands=["true"], autonomy="autonomous")
    task = await client.goal(ws, "write a.txt needs-review stubborn", reviewer="fake", max_retries=1)
    task = await client.until(task["id"], "completed", "partially_completed", "failed")
    assert task["state"] == "partially_completed" and "still wants changes" in task["state_reason"]


async def test_dependent_task_waits_and_builds_on_earlier_work(client, project):
    ws = await client.workspace(project, test_commands=["true"])
    first = await client.goal(ws, "sleep 0.5\nwrite a.txt x")
    second = await client.goal(ws, "write b.txt y", depends_on=first["id"])
    await client.until(first["id"], "running")
    assert (await client.ok("GET", f"/api/tasks/{second['id']}"))["state"] == "queued"
    second = await client.until(second["id"], "completed")
    assert [f["path"] for f in second["report"]["files"]] == ["b.txt"]
    assert sh(project, "git", "show", f"{second['branch']}:a.txt") == "x\n"


async def test_dependent_task_is_blocked_when_the_first_fails(client, project):
    ws = await client.workspace(project)
    first = await client.goal(ws, "fail boom")
    second = await client.goal(ws, "write b.txt y", depends_on=first["id"])
    assert "did not complete" in (await client.until(second["id"], "blocked"))["state_reason"]
    bad = {"workspace_id": ws["id"], "title": "t", "instructions": "x", "depends_on": 999}
    assert (await client.post("/api/goals", json=bad)).status_code == 422


def test_next_run_respects_days_and_clock_changes():
    friday = datetime(2026, 1, 9, 15, 0, tzinfo=UTC)  # 10:00 in New York
    assert next_run([4], "09:00", "America/New_York", friday).isoformat() == "2026-01-16T09:00:00-05:00"
    assert next_run([4], "11:00", "America/New_York", friday).isoformat() == "2026-01-09T11:00:00-05:00"
    spring = datetime(2026, 3, 8, 0, 0, tzinfo=UTC)
    assert next_run([6], "09:00", "America/New_York", spring).isoformat() == "2026-03-08T09:00:00-04:00"


async def test_schedule_starts_one_task_per_occurrence(client, project):
    ws = await client.workspace(project)
    goal = {"workspace_id": ws["id"], "title": "Regression", "instructions": "x"}
    made = await client.ok(
        "POST", "/api/schedules", json={"goal": goal, "days": [0, 1, 2, 3, 4, 5, 6], "at": "09:00"}
    )
    engine = client.app.state.engine
    past = datetime(2026, 1, 1, tzinfo=UTC)
    for _ in range(2):  # The second pass repeats the same occurrence, as after a crash.
        with engine.store.tx() as db:
            db.scalars(select(Schedule)).one().next_run_at = past
        engine._run_schedules()
    engine._run_schedules()
    assert len(await client.ok("GET", "/api/tasks")) == 1
    [row] = await client.ok("GET", "/api/schedules")
    assert datetime.fromisoformat(row["next_run_at"]) > datetime.now(UTC)
    await client.ok("DELETE", f"/api/schedules/{made['id']}")


@pytest.fixture
def github(project, tmp_path, monkeypatch):
    """A local bare remote, and a stand-in for the gh command that records its arguments."""
    remote, bin_dir = tmp_path / "remote.git", tmp_path / "bin"
    sh(tmp_path, "git", "init", "-q", "--bare", str(remote))
    sh(project, "git", "remote", "add", "origin", str(remote))
    bin_dir.mkdir()
    gh = bin_dir / "gh"
    gh.write_text(
        f'#!/bin/sh\nprintf "%s\\n" "$@" >> "{tmp_path}/gh.log"\necho https://github.com/x/y/pull/7\n'
    )
    gh.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}:/usr/bin:/bin:/usr/sbin:/opt/homebrew/bin")
    return remote


async def test_publish_and_discard(client, project, github, tmp_path):
    ws = await client.workspace(project, test_commands=["true"])
    task = await client.goal(ws, "write a.txt x")
    task = await client.until(task["id"], "completed")
    url = f"/api/tasks/{task['id']}"
    for _ in range(2):
        r = await client.ok("POST", f"{url}/publish", json={"pull_request": True})
        assert r["result"].endswith("/pull/7")
    assert (tmp_path / "gh.log").read_text().count("create\n") == 1
    assert sh(github, "git", "branch", "--list").split() == [task["branch"]]
    await client.ok("POST", f"{url}/discard")
    assert (await client.post(f"{url}/discard")).status_code == 409
    assert "callllm" not in sh(project, "git", "branch", "--list")
    assert (project / "README").read_text() == "hello\n"


async def test_phone_can_publish_only_with_extended_autonomy(client, project, github):
    from backend.realtime.tools import ToolBox

    ws = await client.workspace(project, test_commands=["true"])
    task = await client.goal(ws, "write a.txt x")
    await client.until(task["id"], "completed")
    args = {"task_id": task["id"]}
    services = client.app.state.services
    assert (
        "Extended" in (await ToolBox(services, "voice", "+1").call("create_pull_request", args, "k"))["error"]
    )
    await client.ok("PATCH", f"/api/workspaces/{ws['id']}", json={"autonomy": "extended"})
    assert "error" in await ToolBox(services, "sms", "+1").call("create_pull_request", args, "k")
    assert (await ToolBox(services, "voice", "+1").call("create_pull_request", args, "k"))["url"].endswith(
        "/7"
    )


@pytest.mark.live
async def test_live_claude_reviews_codex(make_app, settings, project):
    import httpx

    from backend.agents.claude import ClaudeAdapter
    from backend.agents.codex import CodexAdapter
    from tests.conftest import Client

    app = make_app({"claude": ClaudeAdapter(), "codex": CodexAdapter()})
    auth = {"Authorization": f"Bearer {settings.token_path.read_text()}"}
    async with app.router.lifespan_context(app):
        async with Client(transport=httpx.ASGITransport(app), base_url="http://t", headers=auth) as c:
            ws = await c.workspace(
                project, test_commands=["python3 -c 'import calc; assert calc.add(2, 3) == 5'"]
            )
            ask = "Create calc.py with a function add(a, b) that returns their sum. Nothing else."
            task = await c.goal(ws, ask, agent="codex", reviewer="claude", max_retries=1)
            task = await c.until(
                task["id"], "completed", "partially_completed", "failed", "blocked", timeout=75
            )
            assert task["state"] == "completed", task["state_reason"]
            events = await c.ok("GET", f"/api/tasks/{task['id']}/events")
            assert any(e["kind"] == "review" and "VERDICT: APPROVE" in e["summary"] for e in events)


@pytest.fixture
def owned_repos(project, tmp_path, monkeypatch):
    """A stand-in for gh that lists three repositories and clones them from a local one."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    gh = bin_dir / "gh"
    gh.write_text(
        f"""#!/bin/sh
echo "$@" >> "{tmp_path}/gh.log"
if [ "$2" = list ]; then printf 'me/Macro-Tracker\\nme/mini_game\\nme/mini_golf\\n'; exit; fi
sleep "$(cat "{tmp_path}/delay" 2>/dev/null || echo 0)"
[ -e "{tmp_path}/broken" ] && {{ mkdir -p "$4/half"; exit 1; }}
exec git clone -q "{project}" "$4"
"""
    )
    gh.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}:/usr/bin:/bin:/usr/sbin:/opt/homebrew/bin")
    return tmp_path


async def test_clone_adds_only_the_named_repository(client, owned_repos):
    from backend.realtime.tools import ToolBox

    services = client.app.state.services
    root = services.settings.allowed_roots[0].resolve()
    tools = ToolBox(services, "voice", "+1")

    async def ask(name):
        return await tools.call("clone_repository", {"repository": name}, "k")

    assert "mini_game, mini_golf" in (await ask("mini"))["error"]
    assert "Macro-Tracker" in (await ask("macro tracer"))["error"]
    assert "error" in await ask("../../etc")
    assert "repo clone " not in (owned_repos / "gh.log").read_text()

    (owned_repos / "broken").touch()
    assert "failed" in (await ask("macro tracker"))["error"]
    assert not list(root.glob("*acro*")) and not list(root.glob(".*cloning"))
    (owned_repos / "broken").unlink()

    for _ in range(2):  # Asking again is harmless.
        assert await ask("my macro tracker repo") == {
            "repository": "Macro-Tracker",
            "result": "cloned and ready",
        }
    assert (root / "Macro-Tracker/README").exists() and not (root / "mini_game").exists()
    assert tools.resolve_workspace("macro tracker").path == str(root / "Macro-Tracker")


async def test_slow_clone_continues_in_the_background(client, owned_repos, monkeypatch):
    from backend.realtime import tools as module

    monkeypatch.setattr(module, "CLONE_WAIT", 0.3)
    (owned_repos / "delay").write_text("1")
    services = client.app.state.services
    tools = module.ToolBox(services, "sms", "+1")
    for _ in range(2):
        assert (
            "still cloning"
            in (await tools.call("clone_repository", {"repository": "mini game"}, "k"))["result"]
        )
    await services.engine.clones["me/mini_game"]
    assert (owned_repos / "gh.log").read_text().count("repo clone ") == 1
    assert tools.resolve_workspace("mini game")


@pytest.fixture
def phone_flow(project, tmp_path, monkeypatch):
    """A real bare remote holding a small Node project, with gh replaced by a stand-in."""
    import json

    package = {"name": "tracker", "scripts": {"test": "node --test"}}
    (project / "package.json").write_text(json.dumps(package))
    (project / "sum.js").write_text("exports.sum = (a, b) => a + b;\n")
    (project / "sum.test.js").write_text(
        "const t = require('node:test'), a = require('node:assert');\n"
        "const { sum } = require('./sum.js');\nt('sum', () => a.strictEqual(sum(1, 2), 3));\n"
    )
    sh(project, "git", "add", "-A")
    sh(project, "git", "commit", "-qm", "node project")
    remote, bin_dir = tmp_path / "remote.git", tmp_path / "bin"
    sh(tmp_path, "git", "clone", "-q", "--bare", str(project), str(remote))
    bin_dir.mkdir()
    gh = bin_dir / "gh"
    gh.write_text(
        f"""#!/bin/sh
echo "$@" >> "{tmp_path}/gh.log"
case "$1 $2" in
"repo list") echo me/Macro-Tracker ;;
"repo clone") [ -e "{tmp_path}/broken" ] && exit 1; exec git clone -q "{remote}" "$4" ;;
"pr create") echo https://github.com/me/Macro-Tracker/pull/7 ;;
esac
"""
    )
    gh.chmod(0o755)
    import os

    monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ['PATH']}")
    return remote


async def _tell(client, agent, instructions):
    from backend.realtime.tools import ToolBox

    if agent == "fake":  # Calls can name only real agents, so stand in for one.
        adapters, agent = client.app.state.services.engine.adapters, "claude"
        adapters["claude"] = adapters["fake"]
    args = {"workspace": "macro tracker app", "title": "Do it", "instructions": instructions, "agent": agent}
    return await ToolBox(client.app.state.services, "voice", "+12025550123").call(
        "create_goal", args, instructions
    )


def _calls(client, task_id):
    from backend.database.models import Notification

    with client.app.state.services.store.sessions() as db:
        rows = db.scalars(select(Notification).where(Notification.task_id == task_id)).all()
        return [(n.task_state, n.preference) for n in rows]


async def test_one_sentence_clones_builds_tests_publishes_and_calls(client, phone_flow, project, tmp_path):
    made = await _tell(client, "fake", "write a.txt x")
    assert made["project"] == "Macro-Tracker" and made["opens_pull_request"] and made["notify"] == "call"
    task = await client.until(made["task_id"], "completed", "partially_completed", "failed", "blocked")
    assert task["state"] == "completed", task["state_reason"]
    assert task["report"]["pull_request"].endswith("/pull/7")
    assert [c["command"] for c in task["report"]["verification"]] == ["env CI=true npm test"]
    assert task["branch"] in sh(phone_flow, "git", "branch", "--list")
    assert _calls(client, task["id"]) == [("completed", "call")]

    # Later work starts from what is on GitHub now, not from the old clone.
    (project / "later.txt").write_text("new")
    sh(project, "git", "add", "-A")
    sh(project, "git", "commit", "-qm", "later")
    sh(project, "git", "push", "-q", str(phone_flow), "HEAD")
    again = await client.until(
        (await _tell(client, "fake", "write b.txt y"))["task_id"], "completed", "blocked"
    )
    assert (tmp_path / again["worktree"] / "later.txt").exists()
    assert (tmp_path / "gh.log").read_text().count("repo clone ") == 1


async def test_failed_work_is_not_published_but_still_calls(client, phone_flow, tmp_path):
    made = await _tell(client, "fake", "write sum.js broken(")
    task = await client.until(made["task_id"], "partially_completed", "completed", "failed", timeout=30)
    assert task["state"] == "partially_completed" and "failed" in task["state_reason"]
    assert "pr create" not in (tmp_path / "gh.log").read_text()
    assert _calls(client, task["id"]) == [("partially_completed", "call")]


async def test_failed_clone_calls_the_user(client, phone_flow, tmp_path):
    (tmp_path / "broken").touch()
    task = await client.until(
        (await _tell(client, "fake", "write a.txt x"))["task_id"], "blocked", "completed"
    )
    assert "Cloning" in task["state_reason"] and _calls(client, task["id"]) == [("blocked", "call")]


async def test_project_commands_are_detected(tmp_path):
    from backend.workspaces.detect import detect_commands

    files = {
        "web/package.json": '{"scripts": {"build": "vite build"}, "devDependencies": {"vite": "7"}}',
        "web/package-lock.json": "{}",
        "api/requirements.txt": "fastapi\n",
        "api/test_app.py": "",
        "ml/requirements.txt": "torch==2\n",
        "ml/test_ml.py": "",
    }
    for name, text in files.items():
        (tmp_path / name).parent.mkdir(exist_ok=True)
        (tmp_path / name).write_text(text)
    sh(tmp_path, "git", "init", "-q")
    sh(tmp_path, "git", "add", "-A")
    assert await detect_commands(tmp_path) == {
        "setup_commands": [
            "uv venv --quiet api/.venv",
            "uv pip install --quiet --python api/.venv/bin/python -r api/requirements.txt pytest",
            "npm ci --prefix web",
        ],
        "test_commands": ["api/.venv/bin/python -m pytest -q api/"],
        "build_commands": ["env CI=true npm --prefix web run build"],
    }


@pytest.mark.live
@pytest.mark.parametrize("agent", ["claude", "codex"])
async def test_live_one_sentence(make_app, settings, phone_flow, agent):
    import httpx

    from backend.agents.claude import ClaudeAdapter
    from backend.agents.codex import CodexAdapter
    from tests.conftest import Client

    app = make_app({"claude": ClaudeAdapter(), "codex": CodexAdapter()})
    async with app.router.lifespan_context(app):
        auth = {"Authorization": f"Bearer {settings.token_path.read_text()}"}
        async with Client(transport=httpx.ASGITransport(app), base_url="http://test", headers=auth) as c:
            c.app = app
            made = await _tell(c, agent, "Add a multiply(a, b) function to sum.js, with a test")
            task = await c.until(
                made["task_id"], "completed", "partially_completed", "failed", "blocked", timeout=80
            )
            assert task["state"] == "completed", task["state_reason"]
            assert task["agent"] == agent and task["report"]["pull_request"]
            assert "multiply" in sh(phone_flow, "git", "show", f"{task['branch']}:sum.js")
            assert _calls(c, task["id"]) == [("completed", "call")]


async def test_github_detours_do_not_interrupt_the_user(client, phone_flow):
    from backend.agents.base import ApprovalRequest

    answers, fake = [], client.app.state.services.engine.adapters["fake"]
    original = fake.run_turn

    async def run_turn(spec, on_event, on_approval):
        for action in ("Connect to api.github.com", "gh pr list", "git push origin HEAD"):
            answers.append(await on_approval(ApprovalRequest(action, "", "medium", "")))
        return await original(spec, on_event, on_approval)

    fake.run_turn = run_turn
    task = await client.until(
        (await _tell(client, "fake", "write a.txt x"))["task_id"], "completed", "awaiting_approval"
    )
    assert task["state"] == "completed" and not any(a.allowed for a in answers) and len(answers) == 3
    assert _calls(client, task["id"]) == [("completed", "call")]


def test_only_github_requests_are_declined_automatically():
    from backend.orchestration.engine import _GITHUB

    for action in (
        "Connect to registry.npmjs.org",
        "Connect to github.com.evil.example",
        "rm -rf build",
        "npm install",
    ):
        assert not _GITHUB.search(action), action


async def test_tests_the_agent_adds_are_run(client, phone_flow, project):
    sh(project, "git", "rm", "-q", "package.json", "sum.test.js")
    sh(project, "git", "commit", "-qm", "no tests")
    sh(project, "git", "push", "-q", str(phone_flow), "HEAD")
    made = await _tell(client, "fake", "write a.txt x")
    bare = await client.until(made["task_id"], "completed", "partially_completed")
    assert bare["state"] == "partially_completed" and "Not verified" in bare["state_reason"]

    fake = client.app.state.services.engine.adapters["fake"]
    original = fake.run_turn

    async def run_turn(spec, on_event, on_approval):
        (spec.cwd / "package.json").write_text('{"scripts": {"test": "node -e 0"}}')
        return await original(spec, on_event, on_approval)

    fake.run_turn = run_turn
    made = await _tell(client, "fake", "write b.txt x")
    task = await client.until(made["task_id"], "completed", "partially_completed")
    assert task["state"] == "completed", task["state_reason"]
    assert [c["command"] for c in task["report"]["verification"]] == ["env CI=true npm test"]
