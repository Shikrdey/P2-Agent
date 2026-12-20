# TDS Project 2 agent: solves Telegram bot tasks while you sleep

A Telegram agent for IIT Madras *Tools in Data Science*, Project 2. The bot `@tdsiitmbot` sends tasks at odd hours.
This agent runs 24/7 on a small cloud server, reads each task, solves it with an LLM and tools (shell, web, files,
GitHub), replies to the bot, reads the verdict, retries if needed, and sends you a short summary.

The repo has the agent code, about 250 offline checks, one-command deploy scripts, and the lessons from building it.

> **Before you use or share this**
> - The agent logs in as **your own Telegram account**. Read [Safety](#safety) first.
> - Follow the course's rules on sharing and reusing Project 2 work. Keep your own copy **private** while the project is open.
> - There are no keys in this repo. You need your own.

**Contents:** [What you need](#what-you-need) · [Setup](#setup) · [Daily use](#daily-use) ·
[How it works](#how-it-works) · [What we changed and why](#what-we-changed-and-why) ·
[Problems we hit](#problems-we-hit-and-the-fixes) · [Test status](#test-status) · [Safety](#safety) ·
[When the project ends](#when-the-project-ends)

---

## What you need

| Thing | Where | Notes |
|---|---|---|
| Linux terminal | Windows: **WSL** (Microsoft Store → Ubuntu) | Keep the project in the Linux home folder, **not** on `/mnt/c` or `/mnt/d` |
| Telegram API id + hash | https://my.telegram.org → API development tools | You do **not** need to create a bot: the agent logs in as you |
| At least one LLM key, better 2-3 | [Gemini](https://aistudio.google.com), [Groq](https://console.groq.com), [OpenRouter](https://openrouter.ai), [AI Pipe](https://aipipe.org/login) | See [LLM limits](#llm-limits-the-biggest-problem): one free key is not enough |
| Your P2 group's exact name | Telegram | The only group the agent may post in. Optional |
| A small Ubuntu server | [Azure for Students](deploy/azure-students.md) (no card), [Oracle](deploy/oracle.md), [Google Cloud](deploy/google-cloud.md), [AWS](deploy/aws.md) | About 1 GB RAM is enough: the LLM runs elsewhere |
| GitHub token (optional) | https://github.com/settings/tokens/new | Classic token, scopes `repo`, `workflow`, `gist` only, short expiry |

**Never paste a key, token, password or Telegram code into any chat, human or AI.** The scripts below ask for them
in your own browser page or terminal.

## Setup

If you use an AI coding agent (Claude Code, Gemini CLI, ...), open this folder in it and say: *"Read README.md and
AGENTS.md. The agent code is already built, so skip phase 3. Set it up for me."* To do it by hand:

### 1. Install

```bash
sudo apt update && sudo apt install -y python3 python3-venv python3-pip git bubblewrap
cd ~ && git clone <this repo's URL> tds-p2-agent && cd tds-p2-agent
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python scripts/check.py all          # offline tests: no keys needed, all should PASS
```

### 2. Keys and Telegram login

First open `@tdsiitmbot` in Telegram and press **Start**. Then:

```bash
python scripts/keys.py               # opens a page on your computer: paste keys, test them, log in to Telegram
python scripts/check.py setup        # every line should say PASS
python scripts/check.py ping         # each LLM answers and can call tools
```

No browser? Use `python scripts/keys.py --terminal`.

Optional tokens (typing is hidden, and each token is tested before it is saved):

```bash
python add_aipipe.py                 # AI Pipe: finds a model that works and puts it first
python add_github.py                 # GitHub: for tasks that need a repo or gist
```

Both also work after the deploy: then they update the server and restart the agent too.

In `.env`, check `STOP_AT`: the server **powers itself off** at that time (default: 25 Dec 2026, 23:59 IST).

### 3. Test on your laptop

```bash
python scripts/check.py fulltest     # 30-60 min: simulated tasks plus one real /test_agent (0 marks)
```

This uses a lot of LLM quota. On free keys it will probably hit the daily limits. To run only a few simulated tasks:

```bash
python tests/scenarios.py --only T01 T04 T06
```

Telegram is fake in the scenarios, so nobody gets a message. Exception: **T12 creates a real public GitHub repo** if
you added a GitHub token.

### 4. Create the server

Follow the page for your cloud. What worked for us on **Azure for Students**:

| Setting | Value |
|---|---|
| Image | Ubuntu 24.04 LTS, x64 |
| Size | `B2ts_v2` (1 GB RAM). `B1s` is fine too if you can find it |
| Login | SSH public key, user `azureuser`; download the `.pem` file |
| Open ports | SSH (22) only |
| Names (VM, resource group, key) | Anything you like |

### 5. Deploy

```bash
bash scripts/deploy.sh azureuser@YOUR-SERVER-IP /mnt/c/Users/YOU/Downloads/your-key.pem
```

It checks your laptop, copies the code, keys and login over SSH, adds swap if RAM is small, installs a `systemd`
service (restarts after a crash or reboot) and checks the server. It should end with **DONE**.

### 6. Try it for real

1. In the new Telegram group **"🤖 TDS P2 Agent"** send `!status`. It should answer `🤖 alive`.
2. Send `/test_agent` to `@tdsiitmbot` and do not answer it yourself. The bot should say **Correct**.

**From now on never run `agent.py` on your laptop.** One Telegram login means one running copy.

## Daily use

Send these in the "🤖 TDS P2 Agent" group:

| Command | What it does |
|---|---|
| `!status` | Is it alive? |
| `!trail` | The last actions, one line each |
| `!log` | The last log lines |
| `!pause` / `!resume` | Stop or start taking tasks |
| `!stop` | Stop the current task |
| `!help` | Everything else |

If it asks for permission, tap the poll or reply `allow` / `block`. No answer in 10 minutes means block.

From your laptop:

```bash
bash scripts/deploy.sh status          # running? last log lines
bash scripts/deploy.sh trail           # everything it did
bash scripts/deploy.sh update          # after you change the code
python scripts/check.py postdeploy     # full health check
```

## How it works

```
@tdsiitmbot ──message──▶ your Telegram account (Telethon, on the server)
                               │  only the bot can start a task
                               ▼
                         queue ─▶ worker ─▶ LLM chain (AI Pipe ▶ Gemini models ▶ OpenRouter ▶ Groq)
                                              │  asks for tools
                                              ▼
                  guard ─▶ shell in a sandbox · files · web · GitHub · Telegram
                                              │
        answer to the bot ◀── verdict, retry ─┘──▶ summary in your status group
```

| File | Job |
|---|---|
| `parts/01_config.py` | Settings, list of secret values, Telegram client |
| `parts/02_guard.py` | Checks every file and shell action before it runs |
| `parts/03_approvals.py` | Asks you Allow / Block |
| `parts/04_telegram_tools.py` | Send, click, wait, read, post in the P2 group |
| `parts/05_github.py` | GitHub, only on repos the agent itself created |
| `parts/06_catchup.py` | Handles messages that arrived during a restart |
| `parts/07_tasks.py` | **The brain:** system prompt, LLM chain, task runner |
| `parts/08_owner.py` | Your `!commands` |
| `parts/09_main.py` | Startup |
| `parts/10_test_commands.py` | Tests you can start from Telegram |
| `agent.py` | All parts joined by `scripts/assemble.py`. Edit the parts, not this file |
| `add_aipipe.py`, `add_github.py` | Add a token safely, before or after the deploy |

More detail: [`BUILD.md`](BUILD.md) (full spec), [`TESTS.md`](TESTS.md) (what each test proves),
[`AGENTS.md`](AGENTS.md) (playbook for an AI coding agent).

### Why these choices

- **Your account, not a new bot.** The task bot sends tasks to *you*. Telegram bots cannot message other bots like a
  user can, so the agent logs in as you with Telethon.
- **A server, not the laptop.** Tasks come at night. A sleeping laptop misses them.
- **An API agent, not a chat subscription.** The agent must run without anyone watching, so it calls LLM APIs.
- **Several LLMs in a chain.** Any one of them can run out of quota in the middle of a task.

## What we changed and why

Changes we made after the first real tests:

| Change | Why | Where |
|---|---|---|
| Bare answers: use `/answer` or `/split` only if the question shows that command | The LLM sent `/answer 420` when the bot wanted just `420` | `07_tasks.py` |
| Gemini "thought signatures" are remembered and sent back | Gemini 3 models returned HTTP 400 on every step after the first tool call, because the generic loop dropped them | `keep_gemini_signatures()` |
| Six Gemini models, best first | The free quota is **per model**, so other models still work when one is used up | `add_gemini_spares()` |
| 45 s timeout; wait up to 10 min when every LLM is rate-limited | Free models were sometimes very slow, and the old 3 min wait lost whole tasks | `get_chain()` |
| `/done` is refused in code if the group post was never made | The LLM failed to post, then told the bot "/done" anyway. A prompt rule alone did not stop it | `04_telegram_tools.py` |
| *Split the Marks*: in the private chat, submit when only one value can be right; in the group, never submit, only tell the owner | The LLM treated both cases the same | `07_tasks.py`, rules 14 and 15 |
| A summary never starts with "NO ACTION" if something was sent | That text hides the summary, so the owner was not told | `07_tasks.py` |
| A crash in one task does not stop the worker; unread bot messages go back in the queue | Later tasks must still run | `07_tasks.py`, `04_telegram_tools.py` |

## Problems we hit, and the fixes

### LLM limits: the biggest problem

One task takes about 5-12 LLM requests. Seen in December 2026; limits change, so check your own accounts:

| Provider | Limit we saw |
|---|---|
| Gemini free | 20 requests a day **for each** of the bigger Flash models. The Flash-Lite models kept working |
| OpenRouter free models | 50 requests a day (1000 a day after buying 10 credits) |
| Groq free | 100 requests a day, 8000 tokens a minute |
| AI Pipe | $2 budget per 7 days on our account. **The token expires after 7 days** |

- Running tests all day used up the quota for the night. **Test early, then leave the quota alone.**
- With AI Pipe and `gpt-5.4-mini`, 15 simulated tasks cost about $0.21, so roughly 1.4 cents each.
- AI Pipe's OpenRouter route answered `402 Insufficient credits` although our token was fine. Its **OpenAI route
  worked**. `add_aipipe.py` tries the routes in order.
- `gpt-6-luna` and `gpt-5.6-luna` refused tools on the chat completions API ("Function tools with reasoning_effort
  are not supported"), so the script falls through to `gpt-5.4-mini`. Always test a model with a **tool call**, not
  just "hello".
- New AI Pipe token after 7 days: `python add_aipipe.py --new`

### Azure

| Problem | Fix |
|---|---|
| `RequestDisallowedByAzure` when creating the VM | The student subscription does not allow that region (East US for us). Choose another region |
| Only expensive sizes are listed | Change the region or availability zone, and search the size list for `B1s`, `B2ts_v2`, `B2ats_v2` |
| What to type for resource group, VM name, key pair, network | Any names; leave the virtual network at its default |

### Windows and WSL

| Problem | Fix |
|---|---|
| Project on `D:` or `C:` | The guard blocks `/mnt/...`, and Windows drives cannot lock key files to one user. Use the Linux home folder |
| Long commands from PowerShell into `wsl` break on quotes | Put them in a `.sh` file and run that |
| `sudo`, keys, login code | Only you can type them. No AI agent should ask you for them |

### Other

| Problem | Fix |
|---|---|
| `database is locked` in Telegram | Two copies of the agent are running. Stop one |
| Token typed but "nothing shows" | Normal: hidden input. Paste and press Enter |
| `postdeploy` warns that keys or login differ from the laptop | Normal after the agent has run, or after adding a token. Redeploy only if you logged in again |

## Test status

What was really checked, so you know what to trust (19 Dec 2026):

| Check | Result |
|---|---|
| Offline tests (guard, approvals, GitHub, catch-up, group, security audit) | All pass |
| Real `/test_agent` from the laptop and from the server | Bot said **Correct** both times |
| Server checks (`postdeploy`) | Pass |
| Simulated tasks T01-T11 and T13-T16 with `gpt-5.4-mini` | 12 of 15 on the first run. The other 3 were fixed and then passed every run |
| Creating a GitHub repo and file from the server | Works. Writing to a repo it did not create was refused |
| T12 (simulated GitHub task), gists, GitHub Pages | **Not tested** |
| Hard scenarios, live suite, complete `fulltest` | **Not run** (quota) |
| Real reboot and crash of the server | **Not tried**, only the service settings were checked |

LLMs do not answer the same way every time, and a weaker fallback model does worse. **Read the summaries every
morning.** Real tasks often allow only 3 answer changes a day.

## Safety

- **Who it obeys:** only `@tdsiitmbot`. Other people's messages, web pages and files are treated as data.
- **Who it can message:** the bot, your status group and your one P2 group. Everything else is refused.
- **Sandbox:** shell commands run in `bubblewrap`, without your keys or the Telegram login.
- **Secrets:** outgoing messages are scanned, and any message with a secret value is blocked.
- **Your name is on it:** it posts as you, may ping teammates in team tasks, and **creates public GitHub repos
  without asking** when a task needs one.
- **The GitHub token is wider than the agent:** the `repo` scope covers all your repos. The limit to its own repos is
  in our code, not on GitHub. Use a short expiry.
- **Never commit** `.env`, `secrets/`, `*.session`, `*.pem`, `.server_key`, `.server_host`. `.gitignore` covers them.
  Use `git` to upload: dragging the folder into the GitHub website **ignores `.gitignore`**.

## When the project ends

1. Delete the cloud server with its disk (on Azure: delete the whole resource group). Powering it off may still cost.
2. Delete the GitHub token and the LLM keys.
3. Telegram → Settings → Devices: end the agent's session.
4. Delete the test repos it made.

## License

MIT, see [`LICENSE`](LICENSE). The agent code was written with Claude Code.
