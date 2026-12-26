"""Clone one of the user's GitHub repositories, by name, and register it as a workspace."""

from __future__ import annotations

import asyncio
import difflib
import re
import shutil
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.database.models import Autonomy, Workspace
from backend.git import repo
from backend.orchestration.store import Store
from backend.security.process import run_command


class CloneError(ValueError):
    """A problem worth explaining to the caller."""


def _squash(text: str) -> str:
    return "".join(c for c in text.casefold() if c.isalnum())


async def list_repositories(cwd: Path) -> dict[str, str]:
    """The signed-in user's own repositories, most recently pushed first, as name -> owner/name."""
    argv = ["gh", "repo", "list", "--limit", "1000", "--json", "nameWithOwner", "-q", ".[].nameWithOwner"]
    result = await run_command(argv, cwd, 30)
    if not result.ok:
        raise CloneError("GitHub is unavailable or not signed in on the server.")
    lines = [n for n in result.output.splitlines() if re.fullmatch(r"[\w-]+/(?!\.)[\w.-]+", n)]
    return {line.split("/")[1]: line for line in lines}


async def find_repository(said: str, cwd: Path) -> str:
    """Match a spoken or typed name to exactly one repository the signed-in user owns."""
    every = await list_repositories(cwd)
    said = said.split("/")[-1]
    bare = re.sub(r"^\s*(?:the|my)\s+|\s+(?:app|repo|repository|project)\s*$", "", said, flags=re.I)
    # The full name goes first, in case a repository really is called "my app".
    want = next((w for w in (_squash(said), _squash(bare)) if w in map(_squash, every)), _squash(bare))
    if not want:
        raise CloneError("Which repository?")
    found = [n for n in every if _squash(n) == want]
    # A partial match is offered back rather than cloned, because it may not be the one the user meant.
    close = found or [n for n in every if want in _squash(n)]
    if len(found) == 1:
        return every[found[0]]
    if not close:
        by_key = {_squash(n): n for n in every}
        close = [by_key[k] for k in difflib.get_close_matches(want, by_key, 3, 0.5)]
    if close:
        raise CloneError("Nothing was cloned. Did you mean: " + ", ".join(sorted(close)[:5]) + "?")
    raise CloneError("No GitHub repository of yours has that name.")


def register(db: Session, root: Path, full_name: str) -> Workspace:
    """Add a repository as a workspace, whether or not it is cloned yet. A task clones it when it starts."""
    path = str(root / full_name.split("/")[1])
    ws = db.scalar(select(Workspace).where(Workspace.path == path))
    if not ws:
        # The user asks for these by phone, so the work is finished, pushed, and reported without the desktop app.
        ws = Workspace(path=path, name=Path(path).name, is_git=True, autonomy=Autonomy.EXTENDED)
        db.add(ws)
    ws.repository, ws.archived = full_name, False
    db.flush()
    return ws


async def clone(store: Store, root: Path, full_name: str) -> str:
    """Clone `owner/name` into `root` and register it. Returns the workspace name. Safe to repeat."""
    name = full_name.split("/")[1]
    path, partial = root / name, root / f".{name}.cloning"
    if not path.exists():
        shutil.rmtree(partial, ignore_errors=True)
        try:
            result = await run_command(["gh", "repo", "clone", full_name, str(partial)], root, 900)
            if not result.ok:
                raise CloneError(f"Cloning {name} failed. Nothing was added.")
            with (partial / ".git/info/exclude").open("a") as f:
                f.write("\nnode_modules/\n.venv/\n__pycache__/\n.pytest_cache/\n")
            partial.rename(path)
        finally:
            shutil.rmtree(partial, ignore_errors=True)
    elif not await repo.is_repo_root(path):
        raise CloneError(f"A folder named {name} already exists there and is not a Git repository.")
    branch = await repo.default_branch(path)
    try:
        with store.tx() as db:
            ws = register(db, root, full_name)
            ws.default_branch = ws.default_branch or branch
            return ws.name
    except IntegrityError:
        raise CloneError(f"Another project is already called {name}.") from None


def start_clone(jobs: dict[str, asyncio.Task], store: Store, root: Path, full_name: str) -> asyncio.Task:
    """Join the clone already running for this repository, or start one."""
    job = jobs.get(full_name)
    if not job or job.done():
        job = jobs[full_name] = asyncio.create_task(clone(store, root, full_name))
        job.add_done_callback(lambda j: j.cancelled() or j.exception())  # Reported to whoever asks next.
    return job
