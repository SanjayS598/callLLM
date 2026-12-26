"""Work out how to install and test a project from its files, when the user has not said how."""

from __future__ import annotations

import json
import re
from pathlib import Path

from backend.git import repo

# Installing these for every task would take gigabytes, so such projects need commands chosen by the user.
_HEAVY = re.compile(r"\b(torch|tensorflow|jax|nvidia|cuda|vllm)", re.I)
_LOCKS = {
    "package-lock.json": ["npm", "ci"],
    "pnpm-lock.yaml": ["npx", "--yes", "pnpm@10", "install", "--frozen-lockfile"],
    "yarn.lock": ["npx", "--yes", "yarn@1", "install", "--frozen-lockfile"],
}


async def detect_commands(root: Path) -> dict[str, list[str]]:
    """Look in the project's top folder and those directly inside it."""
    files = set(
        (await repo.git(root, "ls-files", "--cached", "--others", "--exclude-standard", "-z")).split("\0")
    ) - {""}
    found: dict[str, list[str]] = {"setup_commands": [], "test_commands": [], "build_commands": []}
    folders = {""} | {f.split("/")[0] + "/" for f in files if f.count("/") >= 1}
    for folder in sorted(f for f in folders if re.fullmatch(r"([\w-][\w.-]*/)?", f)):
        if f"{folder}package.json" in files:
            _node(root, folder, files, found)
        tests = [
            f for f in files if f.startswith(folder) and re.search(r"(^|/)(test_[^/]*|[^/]*_test)\.py$", f)
        ]
        if tests:
            _python(root, folder, files, found)
    return found


def _node(root: Path, folder: str, files: set[str], found: dict[str, list[str]]) -> None:
    try:
        package = json.loads((root / folder / "package.json").read_text())
        scripts = package.get("scripts") or {}
        needs = {**(package.get("dependencies") or {}), **(package.get("devDependencies") or {})}
    except (OSError, ValueError, AttributeError, TypeError):
        return
    test = "test" in scripts and "no test specified" not in str(scripts["test"])
    if not test and "build" not in scripts:
        return
    if needs:
        command = next((c for lock, c in _LOCKS.items() if folder + lock in files), None)
        command = command or ["npm", "install", "--no-package-lock"]
        where = [{"npm": "--prefix", "npx": "--dir"}[command[0]], folder.rstrip("/")] if folder else []
        if where and "yarn@1" in command:
            where[0] = "--cwd"
        found["setup_commands"].append(" ".join([*command, *where]))
    at = f" --prefix {folder.rstrip('/')}" if folder else ""
    if test:
        found["test_commands"].append(f"env CI=true npm{at} test")
    if "build" in scripts:
        found["build_commands"].append(f"env CI=true npm{at} run build")


def _python(root: Path, folder: str, files: set[str], found: dict[str, list[str]]) -> None:
    requirements, project = f"{folder}requirements.txt", f"{folder}pyproject.toml"
    listed = [f for f in (requirements, project) if f in files]
    if not listed or any(_HEAVY.search((root / f).read_text(errors="replace")) for f in listed):
        return
    source = f"-r {requirements}" if requirements in listed else f"-e ./{folder}"
    python = f"{folder}.venv/bin/python"
    found["setup_commands"] += [
        f"uv venv --quiet {folder}.venv",
        f"uv pip install --quiet --python {python} {source} pytest",
    ]
    found["test_commands"].append(f"{python} -m pytest -q {folder or '.'}")
