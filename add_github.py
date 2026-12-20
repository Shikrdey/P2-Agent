"""Add your GitHub token to the agent on the server. Run it yourself in a terminal:  .venv/bin/python add_github.py

The token is typed hidden, checked with GitHub, saved in .env on this computer (readable only by you). If you have
already deployed, it is also copied to your server over SSH and the agent is restarted. The token is never printed. The Telegram login is not touched.
"""
import getpass
import os
import re
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
from keys import test_github, write_env  # noqa: E402

ENV = os.path.join(ROOT, ".env")


def read(name):
    return open(os.path.join(ROOT, name)).read().strip()


def main():
    print("\nPaste your GitHub token (classic, starts with ghp_) and press Enter.")
    print("Nothing will show while you paste: that is normal. Right-click or Ctrl+V pastes.\n")
    for _ in range(5):
        token = getpass.getpass("GitHub token: ").strip()
        if not re.fullmatch(r"ghp_[A-Za-z0-9]{20,}", token):
            print("That does not look like a classic token (ghp_...). Copy it again.\n")
            continue
        good, msg, login = test_github(token)
        print(("OK: " if good else "FAILED: ") + msg)
        if good and login:
            if "missing scopes" in msg:
                print("Tick repo, workflow and gist on the token page, then paste the new token.\n")
                continue
            break
        print()
    else:
        sys.exit("No working token. Run this again when you have one.")
    write_env(ENV, {"GITHUB_TOKEN": token, "GITHUB_LOGIN": login})
    if not os.path.exists(os.path.join(ROOT, ".server_host")):
        print(f"\nDONE: saved on this computer for GitHub user {login}. No server yet: deploy copies it.")
        return
    print("Saved on this computer. Sending it to your server...")
    ssh = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", "-i", read(".server_key"), read(".server_host")]
    # only these two lines change on the server: STATUS_CHAT / P2_GROUP written there by the agent must stay
    remote = ("cd ~/tg-agent && umask 077 && grep -vE '^GITHUB_(TOKEN|LOGIN)=' .env > .env.new && cat >> .env.new "
              "&& mv .env.new .env && chmod 600 .env && sudo systemctl restart tg-agent && echo SERVER_OK")
    p = subprocess.run(ssh + [remote], input=f"GITHUB_TOKEN={token}\nGITHUB_LOGIN={login}\n",
                       capture_output=True, text=True, timeout=90)
    if "SERVER_OK" not in p.stdout:
        sys.exit("Could not update the server: " + p.stderr.strip()[-200:])
    for _ in range(20):
        time.sleep(3)
        p = subprocess.run(ssh + ["tail -n 12 ~/tg-agent/logs/run.out"], capture_output=True, text=True, timeout=30)
        if f"github: {login}" in p.stdout and "agent up as" in p.stdout:
            print(f"\nDONE: the agent on the server is running and connected to GitHub as {login}.")
            return
    sys.exit("The token is on the server, but the agent did not confirm within a minute. Look at: bash scripts/deploy.sh logs")


if __name__ == "__main__":
    main()
