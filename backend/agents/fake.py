from __future__ import annotations

import asyncio

from backend.agents.base import AgentAdapter, AgentEvent, AgentStatus, ApprovalRequest, TurnResult
from backend.approvals.policy import classify_command


class FakeAdapter(AgentAdapter):
    """Development only: follows directives in the prompt. No model is involved.

    Lines it understands: `write <file> <text>`, `ask <question>`, `run <command>` (requests
    approval but never runs it), `sleep <seconds>`, `fail <message>`.
    """

    name = "fake"

    async def detect(self) -> AgentStatus:
        return AgentStatus(
            self.name, True, "fake", True, "Simulated agent for development.", ["resume"], fake=True
        )

    async def run_turn(self, spec, on_event, on_approval) -> TurnResult:
        session = spec.session_id or "fake-session"
        on_event(AgentEvent("session", "[FAKE] session started", {"session_id": session}))
        if "VERDICT: APPROVE or VERDICT: CHANGES" in spec.prompt:
            verdict = "CHANGES" if "+needs-review" in spec.prompt else "APPROVE"
            return TurnResult(True, f"[FAKE] review\nVERDICT: {verdict}", session)
        if (
            spec.prompt.startswith("An independent reviewer")
            and "stubborn" not in (spec.cwd / "a.txt").read_text()
        ):
            (spec.cwd / "a.txt").write_text("reviewed\n")
            return TurnResult(True, "[FAKE] addressed the review", session)
        for line in spec.prompt.splitlines():
            verb, _, rest = line.strip().partition(" ")
            if verb == "write" and spec.autonomy != "read_only":
                name, _, text = rest.partition(" ")
                (spec.cwd / name).write_text(text + "\n")
                on_event(AgentEvent("tool", f"[FAKE] wrote {name}"))
            elif verb == "ask":
                reply = await on_approval(ApprovalRequest(rest, "", "low", "", "clarification"))
                on_event(AgentEvent("message", f"[FAKE] answer: {reply.answer}"))
            elif verb == "run":
                risk = classify_command(rest)
                reply = await on_approval(ApprovalRequest(rest, "", risk.level, risk.detail))
                on_event(AgentEvent("message", f"[FAKE] {'approved' if reply.allowed else 'denied'}: {rest}"))
            elif verb == "sleep":
                await asyncio.sleep(float(rest))
            elif verb == "fail":
                return TurnResult(False, session_id=session, error=rest, error_kind="other")
        return TurnResult(True, "[FAKE] finished", session)
