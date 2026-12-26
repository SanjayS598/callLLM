# CallLLM

Call your computer, give it a task, and get a call back when it's done. CallLLM lets you control Claude Code
and Codex on an always-on Linux machine by phone, SMS, or a desktop app connected over Tailscale.

## Status

Built: the execution engine, private API, SMS, Realtime voice, desktop app, and Linux installer.

Tested with real Claude Code and Codex, and against fake Twilio and OpenAI servers. **Not yet tested** with real
Twilio or OpenAI accounts, or installed on the target Linux machine.

To install, see [Setup](docs/SETUP.md). For decisions, see the
[design](docs/superpowers/specs/2026-12-25-callllm-design.md).

## Development

```sh
uv sync
CALLLLM_DEV_MODE=1 uv run callllm serve   # adds a clearly labelled fake agent
uv run callllm ingress                    # public Twilio relay, a separate process
uv run callllm token                      # API token for clients
uv run pytest -n 4                        # fake agent, real Git and processes
uv run pytest -n 3 -m live                # real agent CLIs; uses your subscription quota
cd apps/desktop && npm ci && npm run dev    # the interface in a browser, at http://localhost:1420
```
