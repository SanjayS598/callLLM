from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

# What each channel can prove about the user, against what each risk level needs.
_ASSURANCE = {"sms": 0, "voice": 1, "dashboard": 2}
_REQUIRED = {"low": 0, "medium": 1, "high": 2}

_HIGH = [
    (r"\brm\s+(-\w*\s+)*-\w*[rf]|\bfind\b.*-delete|\bshred\b|\bmkfs|\bdd\s+.*of=", "deletes files"),
    (r"\bgit\s+(\S+\s+)*(push|reset\s+--hard|clean|filter-branch|merge|rebase)\b", "changes shared or existing Git state"),
    (r"\b(sudo|su|doas|chown|systemctl|launchctl|crontab)\b", "changes the system"),
    (r"\b(curl|wget)\b.*\|\s*\S*(sh|bash|zsh|python\d*|node)\b", "runs downloaded code"),
    (r"\b(deploy|publish|release|terraform|kubectl|helm|vercel|netlify|flyctl|aws|gcloud|az)\b", "may affect external services"),
    (r"\b(migrate|migration|db:\S+|psql|mysql|mongosh?|redis-cli|dropdb|alembic|prisma)\b", "may change a database"),
    (r"(\.env\b|\.ssh|\.aws|\.netrc|credentials|secret|token|passw)", "may touch credentials"),
    (r"\b(gh|ssh|scp|rsync)\b", "contacts another service or machine"),
]  # fmt: skip
_INSTALL = re.compile(
    r"^(npm (install|i|ci|add)|pnpm (install|add)|yarn( add| install)?|uv (add|sync)|pip3? install|"
    r"poetry (add|install)|cargo add|go get|bundle install)( [\w@./^~=<>\[\]-]+)*$"
)
_SHELL_WRAP = re.compile(r"^(?:/\S+/)?(?:ba|z|da)?sh -l?c (['\"])(.*)\1$", re.S)


@dataclass(frozen=True)
class Risk:
    level: str
    detail: str


def classify_command(command: str) -> Risk:
    command = command.strip()
    if m := _SHELL_WRAP.match(command):
        command = m.group(2).strip()
    for pattern, why in _HIGH:
        if re.search(pattern, command, re.I | re.S):
            return Risk("high", f"This command {why}.")
    if _INSTALL.match(command):
        return Risk("low", "Installs a project dependency, which can run the package's install scripts.")
    return Risk("medium", "Runs a command outside the agent's automatic permissions.")


def classify_file_change(path: str | None, root: Path) -> Risk:
    if path:
        target = (root / path).resolve()
        if target.is_relative_to(root.resolve()) and ".git" not in target.parts:
            return Risk("medium", "Changes a file in the task's working directory.")
    return Risk("high", "Changes files outside the task's working directory.")


def channel_may_decide(channel: str, risk: str) -> bool:
    return _ASSURANCE.get(channel, -1) >= _REQUIRED.get(risk, 2)
