# Setup

Steps marked **You** need your accounts or a decision. Everything else can be scripted.

## 1. Linux server

CallLLM needs systemd, `apt install git bubblewrap socat`, and [uv](https://docs.astral.sh/uv/) in `/usr/local/bin`.

**WSL only.** If your distribution already runs other things, give CallLLM its own, which has systemd on already:
`wsl --install Ubuntu-24.04 --name CallLLM --no-launch`. Otherwise, put this in `/etc/wsl.conf`, then run `wsl --shutdown` in Windows:

```ini
[boot]
systemd=true
```

WSL stops when nothing uses it. In Windows Task Scheduler, add a task that runs at startup, whether or not you are
signed in: `wsl.exe -d <distribution> --exec sleep infinity`. Also stop Windows from sleeping.

**Ubuntu 24.04 or later, not WSL.** AppArmor may stop bubblewrap. If so, follow Claude Code's
[AppArmor steps](https://code.claude.com/docs/en/sandbox-troubleshooting#apparmor-restriction-stops-bubblewrap).

Then, from a checkout on the server:

```sh
sudo deployment/install.sh
```

This creates two users. `callllm` runs the server and the agents, and `callllm-ingress` runs the public relay, which can
read only its own two files. Agents and project commands run in a bubblewrap sandbox that hides CallLLM's data and
credentials, and the server refuses to start without it. Your own account's files and SSH keys stay out of the agents' reach. Run it again to update.

## 2. Coding agents

**You:** the agents use your subscriptions through their own sign-in.

```sh
sudo -iu callllm
curl -fsSL https://claude.ai/install.sh | bash
claude            # sign in, then exit
npm install -g --prefix ~/.local @openai/codex
codex login --device-auth
```

Then run `gh auth login` and `gh auth setup-git`. CallLLM clones your GitHub repositories when you name them by phone.
Put anything else in `/home/callllm/projects`. Node 20 or later is needed for most JavaScript projects. Work moves between machines through Git.

## 3. Tailscale

```sh
tailscale serve --bg --https=8787 http://127.0.0.1:8787    # private: your tailnet only
tailscale funnel --bg --https=8443 http://127.0.0.1:8788   # public: the Twilio relay only
```

Run `tailscale serve status` first: these commands replace whatever already uses the same port. With WSL, run them in
Windows. On Linux, add `sudo`.

**Never funnel port 8787.** That is the management server.

**You:** the first run may print a link to enable HTTPS and Funnel for your tailnet.

## 4. Desktop app

```sh
cd apps/desktop && npm ci && npm run tauri build
```

If the repository is in an iCloud-synced folder, set `CARGO_TARGET_DIR` and `UV_PROJECT_ENVIRONMENT` to folders outside it.

Open the app and enter `https://<machine>.<tailnet>.ts.net:8787` and the token printed by:

```sh
sudo -u callllm env CALLLLM_DATA_DIR=/var/lib/callllm /opt/callllm/.venv/bin/callllm token
```

## 5. Phone

**You:**

1. Create a [Twilio](https://www.twilio.com) account and buy a US number with voice and SMS.
2. Register for A2P 10DLC, which US carriers require for texts even to yourself. Without a business tax ID, use the Sole
   Proprietor path. Approval can take days. Calls work without it.
3. Create an [OpenAI API](https://platform.openai.com) key with billing. A ChatGPT plan does not cover this.
4. In the app's Settings, enter the credentials, your phone number, the Twilio number, a PIN, and the public address
   `https://<machine>.<tailnet>.ts.net:8443`.
5. In the Twilio console, set the number's webhooks, all as HTTP POST:
   - A call comes in: `<public address>/twilio/voice`
   - Call status changes: `<public address>/twilio/voice-status`
   - A message comes in: `<public address>/twilio/sms`
6. Turn on "Allow real calls and texts".

## Operations

- Logs: `journalctl -u callllm -u callllm-ingress -f`. journald rotates them.
- Data: `/var/lib/callllm`. Back up `callllm.db` with `sqlite3 callllm.db ".backup copy.db"`.
- After a restart, unfinished tasks show as interrupted. Resume continues the agent's saved session.
