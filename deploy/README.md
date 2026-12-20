# Put your agent online 24/7 (free)

Your laptop sleeps; P2 questions come at any hour. So the agent must live on a small computer in the cloud that never
turns off. This folder shows how, in plain steps, on 4 free platforms. You can let an AI coding agent do it for you
(it only asks you for permission and a few details), or do it yourself with one command.

## Before you start (on your laptop)

1. You typed your keys and logged in to Telegram on the keys page (`python scripts/keys.py`).
2. Ideally you ran `python agent.py` once and the bot answered `/test_agent` with **Correct**. Then stop it (Ctrl+C).
3. You have a terminal with `bash` and `ssh`: Linux, macOS, or Windows with **WSL** (Microsoft Store → Ubuntu).
4. **Check 1 of 2:** `python scripts/check.py predeploy` ends with **PRE-DEPLOY OK**. It checks the agent isn't
   running on the laptop, your keys, that the Telegram login really works, that the LLMs answer, and every offline
   test. Each FAIL line says what to fix.

## Pick a platform

| Platform | Cost for you | Card needed? | Good for | Page |
|---|---|---|---|---|
| **Azure for Students** | Free (student credit + free small VM) | **No**, just your college email | Students without a card | [azure-students.md](azure-students.md) |
| **Oracle Cloud Always Free** | Free forever | Yes, only to verify (not charged) | Long-term, biggest free machine | [oracle.md](oracle.md) |
| **Google Cloud (e2-micro)** | Free forever in 3 US regions | Yes, only to verify | Simple and reliable | [google-cloud.md](google-cloud.md) |
| **AWS (Free plan)** | Free credits for about 6 months | Yes, only to verify | If you already use AWS | [aws.md](aws.md) |

Free offers change. If a page here doesn't match what you see, follow the cloud's own words for the same thing
(the names below are the important part: Ubuntu 22.04/24.04, the free machine size, SSH key).

None of these needs any open port except SSH (22): the agent only makes outgoing connections to Telegram and the LLMs.

## The 3 steps (same on every platform)

1. **Create the server** on your platform's page (5 minutes of clicking). While creating it, the website gives
   you a **key file to download** (AWS `tg-agent.pem`, Azure `tg-agent.pem`, Oracle `ssh-key-....key`). It is like
   the house key of your server: keep it, never share it or paste what is inside it. (Google is the exception:
   see its page.)
2. Write down 3 things: the server's **public IP**, the **user name** (`ubuntu` on Oracle/AWS, `azureuser` on
   Azure, `tgagent` on Google), and **where the key file downloaded** (Windows: right-click it in Downloads →
   **Copy as path**).
3. **Deploy** from the repo folder on your laptop:
   ```bash
   bash scripts/deploy.sh ubuntu@1.2.3.4 ~/Downloads/tg-agent.pem
   # Windows path is fine too:  bash scripts/deploy.sh ubuntu@1.2.3.4 "C:\Users\you\Downloads\tg-agent.pem"
   ```
   The first time, it copies the key into `~/.ssh` with safe permissions and remembers it, so later commands need
   no path. It runs **check 1** again first, and **check 2 of 2** (`python scripts/check.py postdeploy`) at the end:
   on the server it proves the agent runs, starts after a reboot, restarts after a crash, is logged in to Telegram,
   has the same keys as your laptop (locked), the LLMs answer from the server, and only port 22 is open.
   You can run check 2 any time later too.
   It checks your laptop, copies the agent and your login over the encrypted SSH connection, installs everything,
   starts the agent as a service that restarts by itself and after reboots, and checks that it really runs.
   It ends with `DONE` or with a `FAIL` line that says what to do.

Then in Telegram, in your status group, send `!status`. The agent answers from the cloud.

## Let an AI do it

Give your AI coding agent (Claude Code, Gemini CLI, Codex, Copilot agent, Aider, Cline, OpenCode ...) the prompt in
[`../prompts/12_deploy.txt`](../prompts/12_deploy.txt) (or `python scripts/check.py prompt deploy`). It will:
ask which platform, check your laptop, tell you exactly what to click (or run the cloud's command-line tool after
**you** log in), run `deploy.sh`, fix problems, and prove the agent survives a reboot. You only approve steps and give
the IP and the path of the downloaded key file. You never paste passwords, card numbers, Telegram codes or API keys into the chat.

## Every day after that

```bash
bash scripts/deploy.sh status     # running? last log lines
bash scripts/deploy.sh trail      # what it did (one line per action)
bash scripts/deploy.sh logs       # live log (Ctrl+C to leave)
bash scripts/deploy.sh update     # you changed the code: copy it and restart (keeps .env and login)
bash scripts/deploy.sh restart | stop | start | ssh
```
From Telegram: `!status`, `!trail`, `!pause`, `!resume`, `!stop`.

**Never run `python agent.py` on your laptop while the server copy runs.** One Telegram login = one running copy.

## If something fails

| You see | What it means | Fix |
|---|---|---|
| `Permission denied (publickey)` | wrong user name or key | Oracle/AWS Ubuntu: `ubuntu`; Azure: `azureuser`; Google: the name at the end of your key (`tgagent`). Key: the private file, not `.pub` |
| `cannot reach ... on port 22` | VM off, wrong IP, or SSH blocked | Use the **public** IP; VM must be "Running"; allow SSH (22) in the firewall / security group / network security group |
| `key file permissions are not 600` | key on a Windows drive (`/mnt/c/...`) | `cp /mnt/c/Users/you/Downloads/key.pem ~/.ssh/ && chmod 600 ~/.ssh/key.pem` |
| `not Ubuntu/Debian` | wrong image | Delete the VM, create it again with **Ubuntu 22.04 or 24.04** |
| `sandbox does not work` | very unusual kernel | Use the Ubuntu image of the platform (not a "container" or "app" service) |
| `Telegram session is not logged in` | login expired or never made | On the laptop: `python scripts/keys.py` (section 4, log in again), then `bash scripts/deploy.sh` again |
| `could not reach Telegram` | outgoing internet blocked | Make sure the VM has a public IP / internet gateway (default settings do) |
| `offline tests fail on this laptop` | the agent has a bug | `python scripts/check.py all`, fix, then deploy |
| `the agent is RUNNING on this laptop` | two copies would fight | Stop it (Ctrl+C) or add `--stop-local` |
| `Out of capacity` (Oracle) | no free Arm machines right now | Pick the AMD **VM.Standard.E2.1.Micro** shape instead, or try again later |
| the agent works but answers nothing | it is paused or no task came | `!status` in Telegram; `bash scripts/deploy.sh trail` |

## When P2 is over

Delete what you made so nothing is ever charged and your Telegram login no longer sits on a server:
the VM **and** its disk (each platform page says where), then revoke the GitHub token and any API keys you created.
