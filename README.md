# CallLLM

Call your computer, give it a task, and get a call back when it's done. CallLLM lets you control Claude Code
and Codex on an always-on Linux machine by phone, SMS, or a desktop app connected over Tailscale.

## Status

Phase 1, the execution engine and private API, is in place. SMS, voice, the desktop app, and deployment are
still to come. See the [design](docs/superpowers/specs/2026-12-25-callllm-design.md).

## Development

```sh
uv sync
CALLLLM_DEV_MODE=1 uv run callllm serve   # adds a clearly labelled fake agent
uv run callllm token                      # API token for clients
uv run pytest -n 4                        # fake agent, real Git and processes
uv run pytest -n 3 -m live                # real agent CLIs; uses your subscription quota
```
