#!/usr/bin/env bash
# Put the agent on your cloud server and keep it running 24/7. Run it on your LAPTOP, from the repo folder.
#
#   bash scripts/deploy.sh USER@IP KEYFILE        first time. KEYFILE = the private key the cloud website downloaded,
#                                                 e.g. ~/Downloads/key.pem or C:\Users\me\Downloads\key.pem (WSL)
#   bash scripts/deploy.sh                        again later (remembers the server in .server_host / .server_key)
#   bash scripts/deploy.sh status | logs | trail | restart | stop | start | ssh | update | test-ssh
#
#   update   = copy new code only (not .env / login) and restart
#   --stop-local    stop an agent running on this laptop first (only ONE copy may run)
#   --skip-checks   don't run the offline tests before deploying (not recommended)
#
# Two checks: before (check.py predeploy, laptop) and after (check.py postdeploy, server).
# It never prints secrets. .env and secrets/ go only over the encrypted SSH connection to YOUR server.
set -uo pipefail
cd "$(dirname "$0")/.." || exit 1
ROOT=$(pwd)
ok()   { printf '\033[32mOK  \033[0m %s\n' "$*"; }
warn() { printf '\033[33mWARN\033[0m %s\n' "$*"; }
fail() { printf '\033[31mFAIL\033[0m %s\n' "$*"; echo "DEPLOY FAILED"; exit 1; }

CMD=deploy; STOP_LOCAL=0; SKIP=0; ARGS=()
for a in "$@"; do
  case "$a" in
    --stop-local) STOP_LOCAL=1;; --skip-checks) SKIP=1;;
    status|logs|trail|restart|stop|start|ssh|update|test-ssh|deploy) CMD=$a;;
    *) ARGS+=("$a");;
  esac
done
# ---- the key file the cloud gave you (AWS .pem, Azure _key.pem, Oracle .key): keep a safe copy in ~/.ssh
is_private_key() { head -c 200 "$1" 2>/dev/null | grep -q "PRIVATE KEY"; }   # reads only the header line, prints nothing
safe_key() {   # copy KEY into ~/.ssh with permissions 600 (Windows drives can't do 600); echo the new path
  local src="$1" dst
  mkdir -p "$HOME/.ssh" && chmod 700 "$HOME/.ssh"
  case "$src" in "$HOME/.ssh/"*) chmod 600 "$src"; echo "$src"; return;; esac
  dst="$HOME/.ssh/tg-agent-server.${src##*.}"
  if [ -f "$dst" ] && ! cmp -s "$src" "$dst"; then dst="$HOME/.ssh/tg-agent-server-$(date +%Y%m%d-%H%M%S).${src##*.}"; fi
  cp "$src" "$dst" && chmod 600 "$dst" && echo "$dst"
}
to_unix_path() {   # accept a Windows path as pasted: C:\Users\me\Downloads\key.pem -> /mnt/c/Users/me/Downloads/key.pem
  local p="${1%\"}"; p="${p#\"}"; p="${p%\'}"; p="${p#\'}"
  if [[ "$p" =~ ^[A-Za-z]:[\\/] ]]; then
    if command -v wslpath >/dev/null; then p=$(wslpath -u "$p"); else
      local d; d=$(echo "${p:0:1}" | tr 'A-Z' 'a-z'); p="/mnt/$d/${p:3}"; p="${p//\\//}"; fi
  fi
  echo "${p/#\~/$HOME}"
}

HOST="${ARGS[0]:-${TG_AGENT_HOST:-$(cat .server_host 2>/dev/null)}}"
KEY="${ARGS[1]:-${TG_AGENT_KEY:-$(cat .server_key 2>/dev/null)}}"
[ -n "$KEY" ] && KEY=$(to_unix_path "$KEY")
[ -n "$HOST" ] || fail "say which server: bash scripts/deploy.sh USER@IP KEYFILE   (USER is ubuntu / azureuser / opc ..., see deploy/README.md)"
[[ "$HOST" == *@* ]] || fail "'$HOST' must look like USER@IP, e.g. ubuntu@1.2.3.4"
SSH_OPTS=(-o ConnectTimeout=15 -o ServerAliveInterval=20 -o StrictHostKeyChecking=accept-new -o BatchMode=yes)
if [ -n "$KEY" ]; then
  [ -f "$KEY" ] || fail "key file not found: $KEY   (check the path of the file the cloud downloaded; Windows: right-click it -> Copy as path)"
  is_private_key "$KEY" || fail "$KEY is not a private key. Use the PRIVATE key file the cloud downloaded (not the .pub)"
  KEY=$(safe_key "$KEY") || fail "could not copy the key into ~/.ssh"
  SSH_OPTS+=(-i "$KEY")
fi
S() { ssh "${SSH_OPTS[@]}" "$HOST" "$@"; }

case "$CMD" in
  status)  S 'systemctl is-active tg-agent; uptime -p; free -m | sed -n 2p; tail -5 tg-agent/logs/run.out'; exit;;
  logs)    S 'tail -n 50 -f tg-agent/logs/run.out'; exit;;
  trail)   S 'tail -n 40 tg-agent/logs/trail.log'; exit;;
  restart|stop|start) S "sudo systemctl $CMD tg-agent; systemctl is-active tg-agent"; exit;;
  ssh)     ssh "${SSH_OPTS[@]/BatchMode=yes/BatchMode=no}" "$HOST"; exit;;
esac

# ---------------------------------------------------------------- 1. can we reach the server?
echo "== 1. connect to $HOST"
for i in $(seq 1 12); do
  OUT=$(S 'echo CONNECTED' 2>&1) && break
  case "$OUT" in
    *"Permission denied"*) fail "the server refused the key. Check the user name (ubuntu / azureuser / opc) and the key file. deploy/README.md 'If something fails'";;
    *"Could not resolve"*) fail "'${HOST#*@}' is not a valid address: copy the PUBLIC IP from the cloud console";;
  esac
  [ "$i" = 1 ] && warn "no answer yet (a new VM takes 1-3 minutes to boot). Retrying for up to 3 minutes..."
  sleep 15
done
echo "$OUT" | grep -q CONNECTED || fail "cannot reach $HOST on port 22. Is the VM running? Is the IP the PUBLIC one? Does the firewall/security group allow SSH (port 22)?
      $(echo "$OUT" | tail -2)"
ok "SSH works"
[ "$CMD" = test-ssh ] && { echo "$HOST" > .server_host; [ -n "$KEY" ] && echo "$KEY" > .server_key; exit 0; }

# ---------------------------------------------------------------- 2. local checks
echo "== 2. check 1 of 2: is this laptop ready? (python scripts/check.py predeploy)"
[ -f agent.py ] || fail "agent.py not found. Build it first (AGENTS.md phase 3), or run this from the repo folder"
[ -f requirements.txt ] || fail "requirements.txt missing"
if [ "$CMD" = deploy ]; then
  [ -f .env ] || fail "no keys yet: python scripts/keys.py (a page opens; type your keys there), then deploy again"
  [ -f secrets/tg.session ] || fail "not logged in to Telegram yet: python scripts/keys.py (section 4, Telegram login), then deploy again"
fi
PY=python3; [ -x .venv/bin/python ] && PY=.venv/bin/python
LOCAL=$(pgrep -f "python[0-9.]* .*agent\.py" | while read -r p; do [ "$(readlink -f /proc/$p/cwd 2>/dev/null)" = "$ROOT" ] && echo "$p"; done)
if [ -n "$LOCAL" ]; then
  if [ "$STOP_LOCAL" = 1 ]; then kill $LOCAL; sleep 3; ok "stopped the agent running on this laptop"
  else fail "the agent is RUNNING on this laptop. Only one copy may run with one Telegram login. Stop it (Ctrl+C) or add --stop-local"; fi
fi
if [ "$SKIP" = 0 ]; then
  if [ "$CMD" = deploy ]; then $PY scripts/check.py predeploy 2>&1 | tee /tmp/tg-deploy-check.log
  else $PY scripts/check.py all 2>&1 | tee /tmp/tg-deploy-check.log; fi
  [ "${PIPESTATUS[0]}" = 0 ] || fail "check 1 of 2 failed on this laptop: fix the FAIL lines above, then run this again"
fi
ok "laptop ready"

# ---------------------------------------------------------------- 3. copy
echo "== 3. copy files to the server"
tar czf - --exclude=./.env --exclude=./secrets --exclude=./.venv --exclude=./logs --exclude=./workspace --exclude=./.git \
    --exclude='*.pem' --exclude=./.server_host --exclude=./.server_key --exclude=./.live_server_ok --exclude='__pycache__' . \
  | S 'mkdir -p ~/tg-agent && tar xzf - -C ~/tg-agent' || fail "copying the code failed"
ok "code copied"
if [ "$CMD" = deploy ]; then
  tar czf - .env secrets | S 'cd ~/tg-agent && umask 077 && tar xzf - && chmod 600 .env && chmod 700 secrets && chmod 600 secrets/*' \
    || fail "copying .env and the login failed"
  ok ".env and Telegram login copied (encrypted SSH, readable only by you on the server)"
fi

# ---------------------------------------------------------------- 4. install + start + verify (on the server)
echo "== 4. set up the server (first time: 3-8 minutes)"
S 'bash ~/tg-agent/scripts/server_setup.sh' 2>&1 | tee /tmp/tg-deploy-remote.log
grep -q "DEPLOY OK" /tmp/tg-deploy-remote.log || fail "server setup did not finish. The FAIL line above says why"

echo "$HOST" > .server_host; [ -n "$KEY" ] && echo "$KEY" > .server_key

rm -f .live_server_ok   # a new deploy needs a new live test through Telegram
# ---------------------------------------------------------------- 5. check 2 of 2: does it really work on the server?
echo "== 5. check 2 of 2: does it really work on the server? (python scripts/check.py postdeploy)"
sleep 5
$PY scripts/check.py postdeploy || fail "check 2 of 2 failed: the FAIL lines above say what to fix, then run this again (it is safe to repeat)"
echo
ok "DONE. The agent runs 24/7 on $HOST (it restarts by itself and after reboots)."
echo "     In Telegram, open your status group and send:  !status"
echo "     Then the real test through Telegram:  python scripts/check.py livetest   (you send /test_agent to the bot)"
echo "     From this laptop:  bash scripts/deploy.sh status | logs | trail"
echo "     Do NOT start agent.py on this laptop any more (one Telegram login = one running copy)."
