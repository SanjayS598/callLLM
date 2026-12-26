"""Clone one of the user's GitHub repositories, by name, and register it as a workspace."""

from __future__ import annotations

import asyncio
import difflib
import re
import shutil
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from backend.database.models import Workspace
from backend.git import repo
from backend.orchestration.store import Store
from backend.security.process import run_command


class CloneError(ValueError):
    """A problem worth explaining to the caller."""


def _squash(text: str) -> str:
    return "".join(c for c in text.casefold() if c.isalnum())


async def find_repository(said: str, cwd: Path) -> str:
    """Match a spoken or typed name to exactly one repository the signed-in user owns."""
    argv = ["gh", "repo", "list", "--limit", "1000", "--json", "nameWithOwner", "-q", ".[].nameWithOwner"]
    result = await run_command(argv, cwd, 30)
    if not result.ok:
        raise CloneError("GitHub is unavailable or not signed in on the server.")
    every = {
        line.split("/")[1]: line
        for line in result.output.splitlines()
        if re.fullmatch(r"[\w-]+/(?!\.)[\w.-]+", line)
    }
    want = _squash(
        re.sub(r"^\s*(?:the|my)\s+|\s+(?:repo|repository|project)\s*$", "", said.split("/")[-1], flags=re.I)
    )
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
            partial.rename(path)
        finally:
            shutil.rmtree(partial, ignore_errors=True)
    elif not await repo.is_repo_root(path):
        raise CloneError(f"A folder named {name} already exists there and is not a Git repository.")
    branch = await repo.default_branch(path)
    try:
        with store.tx() as db:
            ws = db.scalar(select(Workspace).where(Workspace.path == str(path)))
            if not ws:
                ws = Workspace(path=str(path), name=name, is_git=True, default_branch=branch)
                db.add(ws)
            ws.archived = False
            db.flush()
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
