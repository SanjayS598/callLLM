from __future__ import annotations

import shlex
from datetime import datetime
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field


def _command(value: str) -> str:
    """Commands run without a shell, so reject syntax that would silently not work."""
    lexer = shlex.shlex(value, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    try:
        tokens = list(lexer)
    except ValueError as exc:
        raise ValueError(f"Cannot parse command: {exc}") from None
    if not tokens or any(set(t) <= set("();<>|&") for t in tokens):
        raise ValueError("Use one plain command per entry, without pipes, redirects, or &&.")
    return value.strip()


Command = Annotated[str, Field(min_length=1, max_length=1000), AfterValidator(_command)]
AgentName = Literal["claude", "codex", "fake"]
AutonomyLevel = Literal["read_only", "developer", "autonomous", "extended"]
Notify = Literal["call", "sms", "both", "desktop", "none", "failures", "digest"]


class In(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class WorkspaceFields(In):
    name: str = Field(min_length=1, max_length=120)
    aliases: list[Annotated[str, Field(min_length=1, max_length=120)]] = []
    allow_non_git: bool = False
    default_branch: str | None = Field(None, max_length=200, pattern=r"^[^-\s][^\s]*$")
    preferred_agent: AgentName = "claude"
    preferred_model: str | None = Field(None, max_length=100, pattern=r"^[^-\s][^\s]*$")
    instructions: str = Field("", max_length=20_000)
    setup_commands: list[Command] = []
    build_commands: list[Command] = []
    test_commands: list[Command] = []
    lint_commands: list[Command] = []
    autonomy: AutonomyLevel = "developer"
    notification: Notify = "desktop"


class WorkspaceCreate(WorkspaceFields):
    path: str


class WorkspaceUpdate(WorkspaceFields):
    name: str | None = Field(None, min_length=1, max_length=120)


class Out(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class WorkspaceOut(Out):
    id: int
    name: str
    path: str
    aliases: list[str]
    is_git: bool
    allow_non_git: bool
    default_branch: str | None
    preferred_agent: str
    preferred_model: str | None
    instructions: str
    setup_commands: list[str]
    build_commands: list[str]
    test_commands: list[str]
    lint_commands: list[str]
    autonomy: str
    notification: str


class GoalCreate(In):
    workspace_id: int
    title: str = Field(min_length=1, max_length=200)
    instructions: str = Field(min_length=1, max_length=50_000)
    acceptance_criteria: list[str] = Field([], max_length=50)
    constraints: list[str] = Field([], max_length=50)
    agent: AgentName | None = None
    model: str | None = Field(None, max_length=100, pattern=r"^[^-\s][^\s]*$")
    autonomy: AutonomyLevel | None = None
    notification: Notify | None = None
    reviewer: AgentName | None = None
    depends_on: int | None = None
    priority: int = Field(0, ge=-100, le=100)
    max_runtime_s: int | None = Field(None, ge=60, le=24 * 3600)
    max_retries: int = Field(2, ge=0, le=10)


class GoalOut(Out):
    id: int
    workspace_id: int
    title: str
    instructions: str
    acceptance_criteria: list[str]
    constraints: list[str]
    source: str
    notification: str


class TaskOut(Out):
    id: int
    goal: GoalOut
    state: str
    state_reason: str
    agent: str
    model: str | None
    autonomy: str
    priority: int
    max_runtime_s: int
    max_retries: int
    attempt: int
    session_id: str | None
    reviewer: str | None
    depends_on: int | None
    not_before: datetime | None
    pull_request: str | None
    branch: str | None
    worktree: str | None
    report: dict | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


class ApprovalOut(Out):
    id: int
    task_id: int
    kind: str
    action: str
    reason: str
    risk: str
    risk_detail: str
    status: str
    answer: str | None
    decided_via: str | None
    expires_at: datetime
    created_at: datetime
    decided_at: datetime | None


class VerificationOut(Out):
    id: int
    attempt: int
    kind: str
    command: str
    exit_code: int | None
    passed: bool
    duration_s: float
    output: str


class ScheduleIn(In):
    goal: GoalCreate
    days: list[Annotated[int, Field(ge=0, le=6)]] = Field(min_length=1, max_length=7)
    at: str = Field(pattern=r"^([01]\d|2[0-3]):[0-5]\d$")


class ScheduleOut(Out):
    id: int
    goal: dict
    days: list[int]
    at: str
    next_run_at: datetime


class PublishIn(In):
    pull_request: bool = False


class DecisionIn(In):
    allow: bool
    answer: str | None = Field(None, max_length=5000)


class InstructionIn(In):
    text: str = Field(min_length=1, max_length=20_000)


class PriorityIn(In):
    priority: int = Field(ge=-100, le=100)


class SwitchIn(In):
    on: bool


class LimitsIn(In):
    max_concurrent_agents: int = Field(ge=1, le=8)
