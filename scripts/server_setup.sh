#!/usr/bin/env bash
# Runs ON the cloud server (Ubuntu/Debian). Installs everything and starts the agent as a service that
# restarts by itself and survives reboots. Safe to run again any time (it only fixes what is missing).
#
#   bash ~/tg-agent/scripts/server_setup.sh          # scripts/deploy.sh runs this for you
#
# Every step prints OK / FIX / FAIL. On FAIL it stops and says what to do.
set -uo pipefail
APP="${APP_DIR:-$HOME/tg-agent}"
SVC=tg-agent
ok()   { printf '\033[32mOK  \033[0m %s\n' "$*"; }
fix()  { printf '\033[33mFIX \033[0m %s\n' "$*"; }
fail() { printf '\033[31mFAIL\033[0m %s\n' "$*"; echo "SETUP FAILED"; exit 1; }
run()  { "$@" >/tmp/tg-setup.log 2>&1 || { tail -20 /tmp/tg-setup.log; fail "command failed: $*"; }; }
APT="sudo DEBIAN_FRONTEND=noninteractive apt-get -o DPkg::Lock::Timeout=900 -y -q"

# ---------------------------------------------------------------- 0. basics
[ "$(id -u)" = 0 ] && fail "run this as the normal login user (ubuntu, azureuser, opc ...), not root"
sudo -n true 2>/dev/null || fail "this user needs passwordless sudo (cloud images have it by default; use the default login user)"
[ -f "$APP/agent.py" ] || fail "$APP/agent.py not found: copy the code first (scripts/deploy.sh does it)"
[ -f "$APP/.env" ] || fail "$APP/.env not found: copy it from your laptop (scripts/deploy.sh does it)"
[ -f "$APP/secrets/tg.session" ] || fail "$APP/secrets/tg.session not found: log in on your laptop first (python scripts/keys.py, section 4), then deploy"
command -v apt-get >/dev/null || fail "this server is not Ubuntu/Debian. Create the VM again with an UBUNTU 22.04 or 24.04 image"
ok "user $(whoami), app folder $APP"

if command -v cloud-init >/dev/null; then
  timeout 900 cloud-init status --wait >/dev/null 2>&1 || true      # first boot: let the cloud finish its own setup
fi
ok "first-boot setup finished"

# ---------------------------------------------------------------- 1. packages
run $APT update
run $APT install python3 python3-venv python3-pip git bubblewrap socat curl jq unzip ca-certificates tzdata logrotate
PYV=$(python3 -c 'import sys; print("%d.%d" % sys.version_info[:2])')
python3 -c 'import sys; sys.exit(sys.version_info < (3, 10))' || fail "Python $PYV is too old (need 3.10+): use an Ubuntu 22.04 or 24.04 image"
ok "packages installed (Python $PYV)"

# ---------------------------------------------------------------- 2. swap (1 GB machines need it)
MEM_MB=$(awk '/MemTotal/ {print int($2/1024)}' /proc/meminfo)
SWAP_MB=$(awk '/SwapTotal/ {print int($2/1024)}' /proc/meminfo)
if [ "$MEM_MB" -lt 3000 ] && [ "$SWAP_MB" -lt 1500 ]; then
  if [ ! -f /swapfile ]; then
    sudo fallocate -l 2G /swapfile 2>/dev/null || sudo dd if=/dev/zero of=/swapfile bs=1M count=2048 status=none
    sudo chmod 600 /swapfile && run sudo mkswap /swapfile
  fi
  sudo swapon /swapfile 2>/dev/null || true
  grep -q '^/swapfile ' /etc/fstab || echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab >/dev/null
  fix "added 2 GB swap (RAM is ${MEM_MB} MB)"
else
  ok "memory ${MEM_MB} MB RAM + ${SWAP_MB} MB swap"
fi

# ---------------------------------------------------------------- 3. time zone (STOP_AT and logs are India time)
sudo timedatectl set-timezone Asia/Kolkata 2>/dev/null || sudo ln -sf /usr/share/zoneinfo/Asia/Kolkata /etc/localtime
ok "time zone Asia/Kolkata ($(date '+%Y-%m-%d %H:%M'))"

# ---------------------------------------------------------------- 4. sandbox (bubblewrap)
bw_test() { bwrap --ro-bind / / --dev /dev --proc /proc --unshare-pid --die-with-parent true >/dev/null 2>&1; }
if ! bw_test; then
  if [ -f /etc/apparmor.d/bwrap-userns-restrict ]; then          # Ubuntu 24.04+ blocks it via AppArmor
    sudo mkdir -p /etc/apparmor.d/disable
    sudo ln -sf /etc/apparmor.d/bwrap-userns-restrict /etc/apparmor.d/disable/
    sudo apparmor_parser -R /etc/apparmor.d/bwrap-userns-restrict 2>/dev/null || true
  fi
  if ! bw_test && [ "$(sysctl -n kernel.apparmor_restrict_unprivileged_userns 2>/dev/null)" = 1 ]; then
    echo 'kernel.apparmor_restrict_unprivileged_userns=0' | sudo tee /etc/sysctl.d/60-tg-agent-bwrap.conf >/dev/null
    sudo sysctl -q -p /etc/sysctl.d/60-tg-agent-bwrap.conf
  fi
  if ! bw_test && [ "$(sysctl -n kernel.unprivileged_userns_clone 2>/dev/null)" = 0 ]; then
    echo 'kernel.unprivileged_userns_clone=1' | sudo tee /etc/sysctl.d/61-tg-agent-userns.conf >/dev/null
    sudo sysctl -q -p /etc/sysctl.d/61-tg-agent-userns.conf
  fi
  bw_test || fail "the bubblewrap sandbox does not work on this server. Use an Ubuntu 22.04/24.04 VM image (not a container service)"
  fix "sandbox unblocked (AppArmor/user namespaces)"
fi
ok "sandbox works"

# ---------------------------------------------------------------- 5. Python environment
cd "$APP" || fail "cannot enter $APP"
[ -x .venv/bin/python ] || run python3 -m venv .venv
run .venv/bin/pip install -q --upgrade pip
run .venv/bin/pip install -q -r requirements.txt
CHAIN=$(grep -E '^LLM_CHAIN=' .env | tail -1 | cut -d= -f2- | tr -d " \"'" | tr 'A-Z' 'a-z')
case "$CHAIN" in claude-sdk*|claude,*|claude) run .venv/bin/pip install -q claude-agent-sdk; ok "Claude Agent SDK installed";; esac
ok "Python packages installed"

# ---------------------------------------------------------------- 6. files and permissions
mkdir -p logs/tasks workspace secrets
chmod 600 .env; chmod 700 secrets; chmod 600 secrets/* 2>/dev/null || true
ok "secrets readable by this user only"

# ---------------------------------------------------------------- 7. pre-flight: code imports, Telegram login valid
sudo systemctl stop "$SVC" 2>/dev/null || true            # the session file may only be used by one process
AGENT_TEST=1 .venv/bin/python -c "import agent" >/tmp/tg-setup.log 2>&1 || { tail -15 /tmp/tg-setup.log; fail "agent.py does not start: fix it on your laptop (python scripts/check.py all), then deploy again"; }
ok "agent.py imports"
LOGIN=$(.venv/bin/python - <<'PY' 2>&1
import asyncio, os
from dotenv import dotenv_values
from telethon import TelegramClient
v = dotenv_values(".env")
async def main():
    c = TelegramClient("secrets/tg", int(v.get("TG_API_ID") or 0), v.get("TG_API_HASH") or "")
    await c.connect()
    ok = await c.is_user_authorized()
    me = await c.get_me() if ok else None
    await c.disconnect()
    print("AUTH_OK @" + (me.username or me.first_name) if ok else "AUTH_NO")
asyncio.run(main())
PY
)
case "$LOGIN" in
  *AUTH_OK*) ok "Telegram login works (${LOGIN##*AUTH_OK })";;
  *AUTH_NO*) fail "the Telegram session is not logged in. On your laptop: python scripts/keys.py (section 4, Telegram login), then deploy again";;
  *) echo "$LOGIN" | tail -5; fail "could not reach Telegram from this server (network/firewall: outbound internet must be open)";;
esac

# ---------------------------------------------------------------- 8. service: always on
sudo tee /etc/systemd/system/$SVC.service >/dev/null <<UNIT
[Unit]
Description=TDS P2 Telegram agent
After=network-online.target
Wants=network-online.target
StartLimitIntervalSec=0

[Service]
User=$(whoami)
WorkingDirectory=$APP
Environment=PYTHONUNBUFFERED=1
ExecStart=$APP/.venv/bin/python agent.py
Restart=always
RestartSec=10
StandardOutput=append:$APP/logs/run.out
StandardError=append:$APP/logs/run.out

[Install]
WantedBy=multi-user.target
UNIT
# !shutdown from Telegram may power the server off (and nothing else)
echo "$(whoami) ALL=(root) NOPASSWD: /usr/bin/systemctl poweroff, /bin/systemctl poweroff" | sudo tee /tmp/tg-agent-sudo >/dev/null
sudo visudo -cf /tmp/tg-agent-sudo >/dev/null && sudo install -m 440 /tmp/tg-agent-sudo /etc/sudoers.d/tg-agent-poweroff
# keep logs small
sudo tee /etc/logrotate.d/tg-agent >/dev/null <<ROT
$APP/logs/*.out $APP/logs/*.log {
  weekly
  rotate 4
  compress
  missingok
  notifempty
  copytruncate
}
ROT
run sudo systemctl daemon-reload
run sudo systemctl enable "$SVC"
START_LINE=$(wc -l < logs/run.out 2>/dev/null || echo 0)
run sudo systemctl restart "$SVC"
ok "service installed: starts on boot, restarts 10 s after any crash, never gives up"

# ---------------------------------------------------------------- 9. verify it really runs
for i in $(seq 1 45); do
  sleep 2
  NEW=$(tail -n +"$((START_LINE + 1))" logs/run.out 2>/dev/null)
  if echo "$NEW" | grep -q "agent up as"; then break; fi
  if ! systemctl is-active --quiet "$SVC" && [ "$i" -gt 5 ]; then break; fi
done
NEW=$(tail -n +"$((START_LINE + 1))" logs/run.out 2>/dev/null)
if echo "$NEW" | grep -q "agent up as"; then
  ok "$(echo "$NEW" | grep "agent up as" | tail -1 | sed 's/^.*INFO //')"
  echo "$NEW" | grep -q "catch-up" && ok "$(echo "$NEW" | grep "catch-up" | tail -1 | sed 's/^.*INFO //')"
  echo "DEPLOY OK"
else
  echo "---- last log lines ----"; echo "$NEW" | tail -25
  fail "the agent did not start. The lines above say why (see deploy/README.md 'If something fails')"
fi
