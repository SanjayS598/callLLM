from __future__ import annotations

import asyncio
import json
import shutil
from typing import Any

from backend.agents.base import (
    AgentAdapter,
    AgentEvent,
    AgentStatus,
    ApprovalRequest,
    Decision,
    OnApproval,
    OnEvent,
    TurnResult,
    TurnSpec,
    classify_error,
)
from backend.approvals.policy import Risk, classify_command, classify_file_change
from backend.security.process import run_command, spawn, terminate

# Sandboxed commands can write only to the task's directory and have no network, so they need no approval.
# A command that needs more is retried outside the sandbox, which does ask. Without a sandbox, Claude won't start.
_SANDBOX = json.dumps(
    {
        "sandbox": {
            "enabled": True,
            "failIfUnavailable": True,
            "autoAllowBashIfSandboxed": True,
            "allowUnsandboxedCommands": True,
        }
    }
)
_READ_TOOLS = ["Read", "Grep", "Glob"]
_WRITE_TOOLS = [*_READ_TOOLS, "Edit", "Write", "NotebookEdit", "Bash", "AskUserQuestion"]


class ClaudeAdapter(AgentAdapter):
    """Claude Code in print mode, speaking stream-json in both directions."""

    name = "claude"

    def __init__(self, binary: str = "claude"):
        self.binary = binary

    async def detect(self) -> AgentStatus:
        if not shutil.which(self.binary):
            return AgentStatus(self.name, False, detail="Claude Code is not installed.")
        version, auth = await asyncio.gather(
            run_command([self.binary, "--version"], "/", 20),
            run_command([self.binary, "auth", "status"], "/", 20),
        )
        try:
            text = auth.output
            logged_in = bool(json.loads(text[text.index("{") : text.rindex("}") + 1]).get("loggedIn"))
        except ValueError:
            logged_in = None
        detail = {True: "", False: "Run `claude` and sign in.", None: "Could not read the sign-in status."}
        return AgentStatus(
            self.name,
            version.ok,
            version.output.strip().splitlines()[0] if version.ok else None,
            logged_in,
            detail[logged_in],
            ["resume", "approvals", "clarifications", "cancel"],
        )

    def _argv(self, spec: TurnSpec) -> list[str]:
        read_only = spec.autonomy == "read_only"
        argv = [
            self.binary, "-p", "--verbose",
            "--input-format", "stream-json",
            "--output-format", "stream-json",
            "--permission-prompt-tool", "stdio",
            "--permission-mode", "manual" if read_only else "acceptEdits",
            # Settings files can hold hooks and permission rules, so load none of them.
            "--setting-sources", "",
            "--settings",
            _SANDBOX,
            "--strict-mcp-config",
            "--tools", ",".join(_READ_TOOLS if read_only else _WRITE_TOOLS),
        ]  # fmt: skip
        if spec.allowed_commands and not read_only:
            argv += ["--allowedTools", *(f"Bash({c})" for c in spec.allowed_commands)]
        if spec.model:
            argv += ["--model", spec.model]
        if spec.session_id:
            argv += ["--resume", spec.session_id]
        return argv

    async def run_turn(self, spec: TurnSpec, on_event: OnEvent, on_approval: OnApproval) -> TurnResult:
        pipe = asyncio.subprocess.PIPE
        proc = await spawn(self._argv(spec), spec.cwd, stdin=pipe, stdout=pipe, stderr=pipe)
        write_lock = asyncio.Lock()
        pending: set[asyncio.Task] = set()
        errors = asyncio.create_task(proc.stderr.read())
        result = TurnResult(False, session_id=spec.session_id)

        async def send(message: dict[str, Any]) -> None:
            async with write_lock:
                proc.stdin.write(json.dumps(message).encode() + b"\n")
                await proc.stdin.drain()

        async def answer(request_id: str, request: dict[str, Any]) -> None:
            reply = await _decide(request, spec, on_approval)
            await send(
                {
                    "type": "control_response",
                    "response": {"subtype": "success", "request_id": request_id, "response": reply},
                }
            )

        try:
            await send(
                {"type": "control_request", "request_id": "init", "request": {"subtype": "initialize"}}
            )
            await send({"type": "user", "message": {"role": "user", "content": spec.prompt}})
            finished = False
            async for line in proc.stdout:
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                kind = msg.get("type")
                if kind == "system" and msg.get("subtype") == "init":
                    result.session_id = msg["session_id"]
                    on_event(
                        AgentEvent("session", "Agent session started", {"session_id": result.session_id})
                    )
                elif kind == "control_request":
                    request = msg.get("request", {})
                    if request.get("subtype") == "can_use_tool":
                        job = asyncio.create_task(answer(msg["request_id"], request))
                        pending.add(job)
                        job.add_done_callback(pending.discard)
                    else:
                        await send(
                            {
                                "type": "control_response",
                                "response": {
                                    "subtype": "error",
                                    "request_id": msg.get("request_id"),
                                    "error": "unsupported request",
                                },
                            }
                        )
                elif kind in ("assistant", "user"):
                    _emit_content(msg, on_event)
                elif kind == "result":
                    finished = True
                    text = msg.get("result") or "; ".join(map(str, msg.get("errors") or []))
                    result.ok = msg.get("subtype") == "success" and not msg.get("is_error")
                    result.final_text = text if result.ok else ""
                    result.error = "" if result.ok else (text or msg.get("subtype", "unknown error"))
                    on_event(AgentEvent("usage", "Turn finished", {"usage": msg.get("usage", {})}))
                    break
            if not finished:
                await proc.wait()
                stderr = (await errors).decode(errors="replace").strip()
                result.error = stderr[-1000:] or f"Claude Code exited early (code {proc.returncode})."
            if result.error:
                result.error_kind = classify_error(result.error)
            return result
        except (BrokenPipeError, ConnectionResetError):
            stderr = (await errors).decode(errors="replace").strip()
            result.error = stderr[-1000:] or "Claude Code closed its input unexpectedly."
            result.error_kind = classify_error(result.error)
            return result
        finally:
            for job in pending:
                job.cancel()
            await terminate(proc)
            errors.cancel()


async def _decide(request: dict[str, Any], spec: TurnSpec, on_approval: OnApproval) -> dict[str, Any]:
    tool, args = request.get("tool_name", ""), request.get("input", {})
    if spec.autonomy == "read_only":
        return {"behavior": "deny", "message": "This task is read-only."}
    if tool == "AskUserQuestion":
        answers = {}
        for q in args.get("questions", []):
            options = ", ".join(o.get("label", "") for o in q.get("options", []))
            ask = ApprovalRequest(
                q["question"], f"Options: {options}" if options else "", "low", "", "clarification"
            )
            decision = await on_approval(ask)
            if not decision.allowed:
                return {"behavior": "deny", "message": "The user did not answer. Use your best judgment."}
            answers[q["question"]] = decision.answer or ""
        return {"behavior": "allow", "updatedInput": {**args, "answers": answers}}
    if tool == "Bash" and not args.get("dangerouslyDisableSandbox"):
        # Claude asks about syntax it cannot analyze even when the command is confined, and _SANDBOX guarantees
        # that it is. Network access and leaving the sandbox arrive as separate requests, which do reach the user.
        return {"behavior": "allow", "updatedInput": args}
    if tool == "Bash":
        action, risk = args.get("command", ""), classify_command(args.get("command", ""))
    elif tool in ("Edit", "Write", "NotebookEdit"):
        path = args.get("file_path") or args.get("notebook_path")
        action, risk = f"{tool} {path}", classify_file_change(path, spec.cwd)
    elif tool == "SandboxNetworkAccess":
        action, risk = (
            f"Connect to {args.get('host')}",
            Risk("medium", "Sends or receives data over the internet."),
        )
    else:
        action, risk = (
            f"{tool} {json.dumps(args)[:500]}",
            Risk("medium", "Uses a tool that needs permission."),
        )
    reason = request.get("description") or args.get("description") or ""
    decision: Decision = await on_approval(ApprovalRequest(action, reason, risk.level, risk.detail))
    if decision.allowed:
        return {"behavior": "allow", "updatedInput": args}
    return {
        "behavior": "deny",
        "message": decision.answer or "The user denied this. Find another way or stop.",
    }


def _emit_content(msg: dict[str, Any], on_event: OnEvent) -> None:
    content = msg.get("message", {}).get("content")
    if not isinstance(content, list):
        return
    for block in content:
        kind = block.get("type")
        if kind == "text" and msg["type"] == "assistant":
            on_event(AgentEvent("message", block["text"]))
        elif kind == "tool_use":
            args = block.get("input", {})
            target = args.get("command") or args.get("file_path") or args.get("pattern") or ""
            on_event(AgentEvent("tool", f"{block['name']} {target}".strip()[:500], {"tool": block["name"]}))
        elif kind == "tool_result":
            body = block.get("content")
            if isinstance(body, list):
                body = "\n".join(b.get("text", "") for b in body if isinstance(b, dict))
            failed = bool(block.get("is_error"))
            on_event(AgentEvent("tool_result", "Tool failed" if failed else "Tool finished", {"output": str(body or "")[-4000:], "is_error": failed}))  # fmt: skip
