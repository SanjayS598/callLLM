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
    OnApproval,
    OnEvent,
    TurnResult,
    TurnSpec,
    classify_error,
)
from backend.approvals.policy import Risk, classify_command
from backend.security.process import run_command, spawn, terminate


class CodexAdapter(AgentAdapter):
    """Codex through `codex app-server`, which is JSON-RPC over stdio."""

    name = "codex"

    def __init__(self, binary: str = "codex"):
        self.binary = binary

    async def detect(self) -> AgentStatus:
        if not shutil.which(self.binary):
            return AgentStatus(self.name, False, detail="Codex is not installed.")
        version, auth = await asyncio.gather(
            run_command([self.binary, "--version"], "/", 20),
            run_command([self.binary, "login", "status"], "/", 20),
        )
        return AgentStatus(
            self.name,
            version.ok,
            version.output.strip().splitlines()[-1] if version.ok else None,
            auth.ok,
            "" if auth.ok else "Run `codex login`.",
            ["resume", "approvals", "clarifications", "cancel"],
        )

    async def run_turn(self, spec: TurnSpec, on_event: OnEvent, on_approval: OnApproval) -> TurnResult:
        pipe = asyncio.subprocess.PIPE
        proc = await spawn([self.binary, "app-server"], spec.cwd, stdin=pipe, stdout=pipe, stderr=pipe)
        write_lock = asyncio.Lock()
        pending: set[asyncio.Task] = set()
        errors = asyncio.create_task(proc.stderr.read())
        result = TurnResult(False, session_id=spec.session_id)

        async def send(message: dict[str, Any]) -> None:
            async with write_lock:
                proc.stdin.write(json.dumps(message).encode() + b"\n")
                await proc.stdin.drain()

        async def answer(msg: dict[str, Any]) -> None:
            reply = await _decide(msg["method"], msg.get("params", {}), spec, on_approval)
            if reply is None:
                await send(
                    {"id": msg["id"], "error": {"code": -32601, "message": "Not supported by CallLLM"}}
                )
            else:
                await send({"id": msg["id"], "result": reply})

        def open_thread() -> dict[str, Any]:
            params = {
                "cwd": str(spec.cwd),
                "approvalPolicy": "on-request",
                "approvalsReviewer": "user",
                "sandbox": "read-only" if spec.autonomy == "read_only" else "workspace-write",
            }
            if spec.model:
                params["model"] = spec.model
            if spec.session_id:
                return {"id": 2, "method": "thread/resume", "params": {**params, "threadId": spec.session_id}}
            return {"id": 2, "method": "thread/start", "params": params}

        try:
            info = {"name": "callllm", "title": "CallLLM", "version": "0.1.0"}
            await send({"id": 1, "method": "initialize", "params": {"clientInfo": info}})
            async for line in proc.stdout:
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                method = msg.get("method")
                if method and "id" in msg:
                    job = asyncio.create_task(answer(msg))
                    pending.add(job)
                    job.add_done_callback(pending.discard)
                elif not method:
                    if "error" in msg:
                        result.error = str(msg["error"].get("message", msg["error"]))
                        break
                    if msg.get("id") == 1:
                        await send({"method": "initialized"})
                        await send(open_thread())
                    elif msg.get("id") == 2:
                        result.session_id = msg["result"]["thread"]["id"]
                        on_event(
                            AgentEvent("session", "Agent session started", {"session_id": result.session_id})
                        )
                        turn = {
                            "threadId": result.session_id,
                            "input": [{"type": "text", "text": spec.prompt}],
                        }
                        await send({"id": 3, "method": "turn/start", "params": turn})
                elif method in ("item/started", "item/completed"):
                    text = _emit_item(method, msg["params"]["item"], on_event)
                    if text:
                        result.final_text = text
                elif method == "thread/tokenUsage/updated":
                    on_event(AgentEvent("usage", "Token usage", msg["params"].get("tokenUsage", {})))
                elif method == "error":
                    detail = msg["params"].get("error", {}).get("message", "unknown error")
                    on_event(AgentEvent("error", detail))
                elif method == "turn/completed":
                    turn = msg["params"]["turn"]
                    result.ok = turn["status"] == "completed"
                    if not result.ok:
                        err = turn.get("error") or {}
                        info = err.get("codexErrorInfo")
                        result.error = f"{err.get('message', 'Turn ' + turn['status'])} {info or ''}".strip()
                    break
            else:
                await proc.wait()
                stderr = (await errors).decode(errors="replace").strip()
                result.error = stderr[-1000:] or f"Codex exited early (code {proc.returncode})."
        except (BrokenPipeError, ConnectionResetError):
            stderr = (await errors).decode(errors="replace").strip()
            result.error = stderr[-1000:] or "Codex closed its input unexpectedly."
        finally:
            for job in pending:
                job.cancel()
            await terminate(proc)
            errors.cancel()
        if result.error:
            result.error_kind = classify_error(result.error)
        return result


async def _decide(
    method: str, params: dict[str, Any], spec: TurnSpec, on_approval: OnApproval
) -> dict[str, Any] | None:
    if method == "item/tool/requestUserInput":
        answers = {}
        for q in params.get("questions", []):
            if q.get("isSecret"):
                return None  # Secrets must never travel through CallLLM.
            options = ", ".join(o["label"] for o in q.get("options") or [])
            ask = ApprovalRequest(
                q["question"], f"Options: {options}" if options else "", "low", "", "clarification"
            )
            decision = await on_approval(ask)
            text = decision.answer if decision.allowed else "No answer. Use your best judgment."
            answers[q["id"]] = {"answers": [text or ""]}
        return {"answers": answers}
    if method == "item/permissions/requestApproval":
        return {"permissions": {}}  # Never widen the sandbox for a whole session.
    if method == "item/commandExecution/requestApproval":
        command = params.get("command") or "Network access"
        risk = (
            classify_command(command) if params.get("command") else Risk("high", "Requests network access.")
        )
        action = command
    elif method == "item/fileChange/requestApproval":
        action = f"Write files under {params.get('grantRoot') or 'a protected location'}"
        risk = Risk("high", "Changes files outside the agent's sandbox.")
    else:
        return None
    if spec.autonomy == "read_only":
        return {"decision": "decline"}
    decision = await on_approval(ApprovalRequest(action, params.get("reason") or "", risk.level, risk.detail))
    return {"decision": "accept" if decision.allowed else "decline"}


def _emit_item(method: str, item: dict[str, Any], on_event: OnEvent) -> str | None:
    kind, done = item.get("type"), method == "item/completed"
    if kind == "agentMessage" and done:
        on_event(AgentEvent("message", item.get("text", "")))
        return item.get("text")
    if kind == "commandExecution":
        if not done:
            on_event(AgentEvent("tool", item.get("command", "")[:500], {"tool": "command"}))
        else:
            code = item.get("exitCode")
            output = (item.get("aggregatedOutput") or "")[-4000:]
            on_event(
                AgentEvent("tool_result", f"Command exited {code}", {"output": output, "is_error": code != 0})
            )
    elif kind == "fileChange" and done:
        paths = [c.get("path", "") for c in item.get("changes", [])]
        on_event(AgentEvent("tool", f"Edited {', '.join(paths)}"[:500], {"tool": "edit", "paths": paths}))
    return None
