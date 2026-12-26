#!/usr/bin/env bash
# Install or update CallLLM on a systemd Linux machine. Run from a checkout: sudo deployment/install.sh
set -euo pipefail

[ "$(id -u)" = 0 ] || { echo "Run this with sudo."; exit 1; }
[ "$(ps -p 1 -o comm=)" = systemd ] || { echo "systemd is not running. On WSL, see docs/SETUP.md first."; exit 1; }
for tool in git bwrap socat; do
  command -v "$tool" >/dev/null || { echo "Install the packages first: apt install git bubblewrap socat"; exit 1; }
done
source_dir="$(cd "$(dirname "$0")/.." && pwd)"

getent group callllm-ingress >/dev/null || groupadd --system callllm-ingress
id callllm-ingress >/dev/null 2>&1 || useradd --system --gid callllm-ingress --no-create-home --shell /usr/sbin/nologin callllm-ingress
# The agents run as this user, so it has a real home for their sign-ins and your projects.
id callllm >/dev/null 2>&1 || useradd --create-home --shell /bin/bash callllm
usermod -aG callllm-ingress callllm

install -d -o callllm -g callllm -m 0700 /var/lib/callllm
# New files inherit the group, which gives the relay read access to this directory only.
install -d -o callllm -g callllm-ingress -m 2750 /var/lib/callllm-ingress
sudo -u callllm mkdir -p /home/callllm/projects /home/callllm/worktrees
install -d -m 0755 /etc/callllm /opt/callllm

if [ ! -e /etc/callllm/callllm.env ]; then
  cat > /etc/callllm/callllm.env <<'ENV'
CALLLLM_DATA_DIR=/var/lib/callllm
CALLLLM_INGRESS_DIR=/var/lib/callllm-ingress
CALLLLM_WORKTREE_DIR=/home/callllm/worktrees
CALLLLM_ALLOWED_ROOTS=["/home/callllm/projects"]
PATH=/home/callllm/.local/bin:/usr/local/bin:/usr/bin:/bin
ENV
  chmod 0644 /etc/callllm/callllm.env
fi

command -v uv >/dev/null || { echo "Install uv in /usr/local/bin first; see docs/SETUP.md."; exit 1; }
wheel_dir="$(mktemp -d)"
trap 'rm -rf "$wheel_dir"' EXIT
export UV_PYTHON_INSTALL_DIR=/opt/callllm/python
(cd "$source_dir" && uv build --quiet --wheel --out-dir "$wheel_dir" && uv export --quiet --frozen --no-dev --no-emit-project --output-file "$wheel_dir/requirements.txt" >/dev/null)
[ -x /opt/callllm/.venv/bin/python ] || uv venv --quiet --python 3.12 /opt/callllm/.venv
uv pip install --quiet --python /opt/callllm/.venv/bin/python --require-hashes -r "$wheel_dir/requirements.txt"
uv pip install --quiet --python /opt/callllm/.venv/bin/python --no-deps --reinstall "$wheel_dir"/callllm-*.whl

install -m 0644 "$source_dir"/deployment/callllm.service "$source_dir"/deployment/callllm-ingress.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable callllm callllm-ingress
systemctl restart callllm callllm-ingress

for _ in $(seq 30); do
  curl -fsS http://127.0.0.1:8787/healthz >/dev/null 2>&1 && { echo "CallLLM is running."; exit 0; }
  sleep 0.5
done
echo "CallLLM did not start. See: journalctl -u callllm -n 50"
exit 1
