from __future__ import annotations

import re
import shutil
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path

from backend.security.process import run_command


class GitError(RuntimeError):
    pass


async def git(cwd: Path | str, *args: str, timeout: float = 60, env: dict[str, str] | None = None) -> str:
    # Hooks are disabled because an agent may have edited them, and these run unsandboxed.
    argv = ["git", "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false", *args]
    result = await run_command(argv, cwd, timeout, env)
    if not result.ok:
        raise GitError(f"git {args[0]} failed: {result.output.strip()[-500:] or 'timed out'}")
    return result.output


async def is_repo_root(path: Path) -> bool:
    try:
        return Path((await git(path, "rev-parse", "--show-toplevel")).strip()).resolve() == path.resolve()
    except GitError:
        return False


async def default_branch(path: Path) -> str | None:
    try:
        ref = (await git(path, "symbolic-ref", "--short", "refs/remotes/origin/HEAD")).strip()
        return ref.removeprefix("origin/")
    except GitError:
        pass
    try:
        return (await git(path, "symbolic-ref", "--short", "HEAD")).strip()
    except GitError:
        return None


async def status(path: Path) -> dict:
    lines = (await git(path, "status", "--porcelain=v1", "--branch")).splitlines()
    return {"branch": lines[0].removeprefix("## ") if lines else "", "changes": lines[1:]}


def branch_name(task_id: int, title: str) -> str:
    slug = "-".join(re.sub(r"[^a-z0-9]+", " ", title.lower()).split())[:40].strip("-")
    return f"callllm/task-{task_id}-{slug or 'work'}"


async def add_worktree(repo: Path, target: Path, branch: str, base: str) -> str:
    """Create an isolated checkout. The user's checkout and its changes stay as they are."""
    base_sha = (await git(repo, "rev-parse", "--verify", f"{base}^{{commit}}")).strip()
    target.parent.mkdir(parents=True, exist_ok=True)
    await git(repo, "worktree", "add", "-b", branch, "--", str(target), base_sha, timeout=300)
    return base_sha


@asynccontextmanager
async def _private_index(worktree: Path):
    """Stage everything in a throwaway copy of the index, leaving the agent's own staging alone."""
    index = worktree / (await git(worktree, "rev-parse", "--git-path", "index")).strip()
    with tempfile.TemporaryDirectory(prefix="callllm-index-") as folder:
        copy = Path(folder) / "index"
        if index.exists():
            shutil.copyfile(index, copy)
        env = {"GIT_INDEX_FILE": str(copy)}
        await git(worktree, "add", "-A", env=env)
        yield env


async def changed_files(worktree: Path, base_sha: str) -> list[dict]:
    """Everything changed since the task began, whether or not it is committed."""
    async with _private_index(worktree) as env:
        raw = await git(
            worktree, "diff", "--cached", "--name-status", "--no-renames", "-z", base_sha, env=env
        )
    parts = raw.split("\0")
    names = {"A": "created", "M": "modified", "D": "deleted", "T": "modified"}
    pairs = zip(parts[::2], parts[1::2], strict=False)
    return [{"path": path, "change": names.get(code, code)} for code, path in pairs if path]


async def diff(worktree: Path, base_sha: str, limit: int = 400_000) -> str:
    async with _private_index(worktree) as env:
        text = await git(worktree, "diff", "--cached", "--no-ext-diff", "--no-textconv", base_sha, env=env)
    return text if len(text) <= limit else text[:limit] + "\n[diff truncated]\n"


async def untracked(worktree: Path) -> set[str]:
    return set((await git(worktree, "ls-files", "--others", "--exclude-standard", "-z")).split("\0")) - {""}


async def remove_new_untracked(worktree: Path, before: set[str]) -> None:
    """Delete files that verification left behind, so they are not mistaken for the agent's work."""
    for name in await untracked(worktree) - before:
        path = worktree / name
        path.unlink(missing_ok=True)
        for parent in path.parents:
            if parent == worktree or any(parent.iterdir()):
                break
            parent.rmdir()


async def commit_all(worktree: Path, message: str) -> str | None:
    """Commit outstanding work and return the new sha, or None when there is nothing to commit."""
    await git(worktree, "add", "-A")
    if not (await git(worktree, "diff", "--cached", "--name-only")).strip():
        return None
    identity: list[str] = []
    try:
        await git(worktree, "config", "user.email")
    except GitError:
        identity = ["-c", "user.name=CallLLM", "-c", "user.email=callllm@localhost"]
    await git(worktree, *identity, "commit", "--no-gpg-sign", "-m", message)
    return (await git(worktree, "rev-parse", "HEAD")).strip()


async def remove_worktree(repo: Path, worktree: Path, branch: str) -> None:
    """Discard a task's isolated changes. Only call this after explicit authorization."""
    if not branch.startswith("callllm/task-"):
        raise GitError("Refusing to delete a branch CallLLM did not create.")
    await git(repo, "worktree", "remove", "--force", "--", str(worktree))
    await git(repo, "branch", "-D", "--", branch)
