from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass
class AgentStatus:
    name: str
    installed: bool
    version: str | None = None
    authenticated: bool | None = None
    detail: str = ""
    capabilities: list[str] = field(default_factory=list)
    fake: bool = False


@dataclass
class AgentEvent:
    kind: str  # session | message | tool | tool_result | usage | error
    summary: str
    data: dict[str, Any] = field(default_factory=dict)


@dataclass
class ApprovalRequest:
    action: str
    reason: str
    risk: str
    risk_detail: str
    kind: str = "approval"  # or "clarification"


@dataclass
class Decision:
    allowed: bool
    answer: str | None = None


@dataclass
class TurnSpec:
    prompt: str
    cwd: Path
    autonomy: str
    model: str | None = None
    session_id: str | None = None
    allowed_commands: list[str] = field(default_factory=list)


@dataclass
class TurnResult:
    ok: bool
    final_text: str = ""
    session_id: str | None = None
    error: str = ""
    error_kind: str = ""  # auth | usage_limit | other


OnEvent = Callable[[AgentEvent], None]
OnApproval = Callable[[ApprovalRequest], Awaitable[Decision]]


class AgentAdapter(ABC):
    """One coding agent. Cancelling run_turn must stop the agent's processes."""

    name: str

    @abstractmethod
    async def detect(self) -> AgentStatus: ...

    @abstractmethod
    async def run_turn(self, spec: TurnSpec, on_event: OnEvent, on_approval: OnApproval) -> TurnResult: ...


def classify_error(text: str) -> str:
    low = text.lower()
    if any(
        s in low for s in ("unauthorized", "not logged in", "/login", "authentication", "401", "oauth token")
    ):
        return "auth"
    if any(
        s in low for s in ("usage limit", "rate limit", "usagelimit", "ratelimit", "hit your limit", "429")
    ):
        return "usage_limit"
    return "other"
