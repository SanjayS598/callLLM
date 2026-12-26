from __future__ import annotations

import asyncio
import os
import signal
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

# Only these reach agents and project commands, so backend credentials never do.
_ENV_ALLOWLIST = (
    "PATH", "HOME", "USER", "LOGNAME", "SHELL", "LANG", "LC_ALL", "LC_CTYPE", "TERM", "TMPDIR", "TZ",
    "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME", "XDG_RUNTIME_DIR",
    "CLAUDE_CONFIG_DIR", "CODEX_HOME", "NVM_DIR", "JAVA_HOME", "GOPATH", "CARGO_HOME", "RUSTUP_HOME",
)  # fmt: skip

STREAM_LIMIT = 32 * 1024 * 1024


def child_env() -> dict[str, str]:
    return {k: os.environ[k] for k in _ENV_ALLOWLIST if k in os.environ}


async def spawn(argv: Sequence[str], cwd: Path | str, **kwargs) -> asyncio.subprocess.Process:
    """Start a command without a shell, in its own process group."""
    return await asyncio.create_subprocess_exec(
        *argv, cwd=str(cwd), env=child_env(), start_new_session=True, limit=STREAM_LIMIT, **kwargs
    )


async def terminate(proc: asyncio.subprocess.Process, grace: float = 5) -> None:
    """Stop the whole process group, including grandchildren that outlive the leader."""
    if proc.returncode is None:
        _signal(proc, signal.SIGTERM)
        try:
            await asyncio.wait_for(proc.wait(), grace)
        except TimeoutError:
            pass
    _signal(proc, signal.SIGKILL)
    await proc.wait()


def _signal(proc: asyncio.subprocess.Process, sig: signal.Signals) -> None:
    try:
        os.killpg(proc.pid, sig)
    except (ProcessLookupError, PermissionError):
        pass


@dataclass
class CommandResult:
    exit_code: int | None
    output: str
    timed_out: bool = False

    @property
    def ok(self) -> bool:
        return self.exit_code == 0


async def run_command(argv: Sequence[str], cwd: Path | str, timeout: float = 60) -> CommandResult:
    try:
        proc = await spawn(
            argv,
            cwd,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
    except OSError as exc:
        return CommandResult(None, f"could not start {argv[0]}: {exc}")
    out = bytearray()

    async def pump() -> None:
        while chunk := await proc.stdout.read(65536):
            out.extend(chunk)
            if len(out) > 8_000_000:
                del out[:-4_000_000]
        await proc.wait()

    timed_out = False
    try:
        await asyncio.wait_for(pump(), timeout)
    except TimeoutError:
        timed_out = True
    finally:
        await terminate(proc)
    return CommandResult(None if timed_out else proc.returncode, out.decode(errors="replace"), timed_out)
