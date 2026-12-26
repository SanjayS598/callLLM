from __future__ import annotations

import asyncio
import os
import shutil
import signal
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

# Only these reach agents and project commands, so backend credentials never do.
_ENV_ALLOWLIST = (
    "PATH", "HOME", "USER", "LOGNAME", "SHELL", "LANG", "LC_ALL", "LC_CTYPE", "TERM", "TMPDIR", "TZ",
    "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME", "XDG_RUNTIME_DIR",
    "CLAUDE_CONFIG_DIR", "CODEX_HOME", "NVM_DIR", "JAVA_HOME", "GOPATH", "CARGO_HOME", "RUSTUP_HOME",
)  # fmt: skip

_isolation: list[str] = []


class IsolationUnavailable(RuntimeError):
    pass


def isolate_children(hidden: Sequence[Path], visible: Sequence[Path]) -> None:
    """Hide directories, and every outside process, from all commands started after this.

    Agents and project commands share the server's user, so file permissions alone cannot keep a hostile
    repository away from its credentials.
    """
    argv = ["bwrap", "--dev-bind", "/", "/", "--unshare-pid", "--proc", "/proc", "--die-with-parent"]
    for path in hidden:
        argv += ["--tmpfs", str(path.resolve())]
    for path in visible:
        argv += ["--bind", str(path.resolve()), str(path.resolve())]
    argv.append("--")
    try:
        check = subprocess.run([*argv, "true"], capture_output=True, text=True, timeout=10)
    except OSError as exc:
        raise IsolationUnavailable(
            "Install bubblewrap: agents cannot be kept away from credentials without it."
        ) from exc
    if check.returncode:
        raise IsolationUnavailable(
            f"bubblewrap cannot isolate agents: {check.stderr.strip()}. See docs/SETUP.md."
        )
    _isolation[:] = argv


STREAM_LIMIT = 32 * 1024 * 1024


def child_env() -> dict[str, str]:
    return {k: os.environ[k] for k in _ENV_ALLOWLIST if k in os.environ}


async def spawn(
    argv: Sequence[str], cwd: Path | str, extra_env: dict[str, str] | None = None, **kwargs
) -> asyncio.subprocess.Process:
    """Start a command without a shell, in its own process group."""
    return await asyncio.create_subprocess_exec(
        *_isolation,
        *argv,
        cwd=str(cwd),
        env=child_env() | (extra_env or {}),
        start_new_session=True,
        limit=STREAM_LIMIT,
        **kwargs,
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


async def run_command(
    argv: Sequence[str], cwd: Path | str, timeout: float = 60, extra_env: dict[str, str] | None = None
) -> CommandResult:
    if not shutil.which(argv[0]) and not (Path(cwd) / argv[0]).exists():
        return CommandResult(None, f"could not start {argv[0]}: command not found")
    pipe, null = asyncio.subprocess.PIPE, asyncio.subprocess.DEVNULL
    try:
        proc = await spawn(argv, cwd, extra_env, stdin=null, stdout=pipe, stderr=asyncio.subprocess.STDOUT)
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
