"""The doctor: checks your setup and each build stage, and writes the exact prompt to paste into your LLM.

    python scripts/check.py next         # what is the ONE next step? (AI agents: run this whenever unsure)
    python scripts/check.py predeploy    # check 1 of 2: is the laptop ready for the cloud? (deploy.sh runs it)
    python scripts/check.py postdeploy   # check 2 of 2: does the server copy really work? (deploy.sh runs it)
    python scripts/check.py fulltest     # laptop, AUTOMATIC (nothing for you to do): offline tests + a real /test_agent
                                         #   + 16 scenarios + 17 hard + live suite. 30-60 min, uses the LLMs
    python scripts/check.py livetest     # server copy: YOU send /test_agent in Telegram, it waits for "Correct"
                                         #   (--laptop: automatic on the laptop, it sends /test_agent itself)
    python scripts/check.py servertests  # read the results of !alltests / !selftest you ran in Telegram on the server
    python scripts/check.py prompt 1     # print the full prompt for stage 1 (copy it into DeepSeek, Gemini, ...)
    python scripts/check.py 1            # after saving the answer as parts/01_config.py: check stage 1
    python scripts/check.py 2 ... 10     # one stage at a time (each also re-checks the earlier ones)
    python scripts/check.py all          # every offline test (no LLM needed)
    python scripts/check.py 7 --llm      # also run 3 real tasks with your LLM against a fake bot
    python scripts/check.py setup        # Python, packages, sandbox, .env, .gitignore
    python scripts/check.py ping         # each LLM in LLM_CHAIN: does it answer, can it call tools?
    python scripts/check.py prompt deploy   # the prompt that lets an AI coding agent put it on a free cloud server

When a stage fails, a ready FIX PROMPT is printed and saved in logs/prompts/fix_<stage>.txt: paste it into the same
LLM, save its answer over the part file, and run the check again. Secrets are never printed.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import textwrap
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "scripts"))
from assemble import assemble  # noqa: E402

PARTS = {1: "01_config", 2: "02_guard", 3: "03_approvals", 4: "04_telegram_tools", 5: "05_github",
         6: "06_catchup", 7: "07_tasks", 8: "08_owner", 9: "09_main", 10: "10_test_commands"}
PROMPTS = os.path.join(ROOT, "prompts")
OUT = os.path.join(ROOT, "logs", "prompts")
G, R, Y, B, N = ("\033[32m", "\033[31m", "\033[33m", "\033[1m", "\033[0m") if sys.stdout.isatty() else ("",) * 5

# ---------------------------------------------------------------- interface: names each stage must define
F, A, S, L, D, Q, T = "func", "async", "str", "list", "dict", "queue", "tool"
SPEC = {
    1: [("ROOT", S), ("SECRETS", S), ("ENV_FILE", S), ("WORK", S), ("LOGS", S), ("TRAIL", S), ("MODEL", S),
        ("MAX_TURNS", "int"), ("TASK_TIMEOUT", "int"), ("APPROVAL_TIMEOUT", "int"), ("SECRET_VALUES", L),
        ("BLOCKED_PATTERNS", L), ("PROTECTED", L), ("CREDENTIAL_PATHS", L), ("USE_SDK", "bool"), ("LLM_ENV", D),
        ("client", "any"), ("inbox", Q), ("state", D), ("current_task_dir", D), ("trail", F),
        ("touches_protected", F), ("leaks_secret", F), ("ok", F), ("describe", A), ("tool", "any")],
    2: [("guard", A), ("outside_paths", F), ("inside_allowed", F), ("_harmless", F), ("_deny", F), ("OWNER_SAID_NO", S)],
    3: [("approvals", D), ("ask_owner", A), ("owner_choice", A), ("answer_approval", F), ("answer_choice", F),
        ("_find_request", F), ("_open_request", A), ("_post_poll", A), ("SKIP_OPT", S), ("ALLOW_OPT", S)],
    4: [("_send", A), ("_resolve_chat", A), ("t_send_to_bot", T), ("t_send_file_to_bot", T), ("t_click", T),
        ("t_wait", T), ("t_bot_hist", T), ("t_other", T), ("t_question", T), ("t_notify", T), ("SAVED_RE", "any"),
        ("teammates", A), ("t_read_group", T), ("t_send_to_group", T), ("t_wait_group", T), ("t_schedule", T),
        ("t_cancel", T), ("followups", L), ("FollowUp", "any"), ("_queue_followup", F), ("group_inbox", Q)],
    5: [("_gh", F), ("gh", A), ("gh_login", A), ("t_github", T), ("TG_TOOLS", L), ("created_by_agent", F),
        ("schedule_cleanup", F), ("gh_cleanup", A), ("remember_created", F)],
    6: [("MARK_FILE", S), ("load_mark", F), ("save_mark", F), ("accept", F), ("sweep", A), ("sweeper", A),
        ("seen_keys", "set"), ("seen_ids", "set"), ("caught_up_ids", "set"), ("on_group_message", A),
        ("sweep_group", A), ("load_group_mark", F), ("save_group_mark", F), ("group_seen", "set"),
        ("group_test", A), ("followup_loop", A)],
    7: [("SYSTEM_PROMPT", S), ("solve", A), ("solve_chain", A), ("run_task", A), ("worker", A), ("from_bot", F),
        ("on_message", A), ("trail_tool", F), ("get_chain", F), ("guard_for_loop", A)],
    8: [("stale", F), ("on_owner_command", A), ("on_owner_reply", A), ("power_off", A), ("auto_stop", A)],
    9: [("save_env", F), ("get_status_chat", A), ("main", A)],
    10: [("run_suite", A), ("run_named_suites", A), ("run_selftest", A), ("run_test_command", A)],
}
TOOL_NAMES = ["send_to_bot", "send_file_to_bot", "click_button", "wait_for_bot", "read_bot_history",
              "request_other_telegram_action", "ask_owner_question", "github_action", "notify_owner",
              "read_group", "send_to_group", "wait_for_group", "schedule_followup", "cancel_followups"]

PRELUDE = textwrap.dedent("""
    import asyncio, inspect, json, os, sys, datetime as dt
    sys.path.insert(0, %r)
    os.environ["AGENT_TEST"] = "1"
    RES = []
    def check(name, cond, detail=""):
        RES.append(bool(cond))
        print(("PASS  " if cond else "FAIL  ") + name + ("" if cond or not detail else "   [" + str(detail)[:300] + "]"), flush=True)
    import agent
""") % ROOT

# ---------------------------------------------------------------- behaviour checks per stage (run in a subprocess)
BEHAVIOUR = {
    1: """
import re as _re
check("1.ok() returns the tool-result shape", agent.ok("x") == {"content": [{"type": "text", "text": "x"}]})
agent.trail("TEST", "a\\n  b")
last = open(agent.TRAIL).read().splitlines()[-1]
check("1.trail() writes 'YYYY-mm-dd HH:MM:SS  KIND(12) text'", _re.fullmatch(r"\\d{4}-\\d\\d-\\d\\d \\d\\d:\\d\\d:\\d\\d  TEST         a b", last), last)
check("1.touches_protected(secrets/x) is True", agent.touches_protected(os.path.join(agent.SECRETS, "x")))
check("1.touches_protected(workspace/x) is False", not agent.touches_protected(os.path.join(agent.WORK, "x")))
check("1.touches_protected(None) is False", agent.touches_protected(None) is False)
agent.SECRET_VALUES.append("s3cr3t-value-123")
check("1.leaks_secret finds a secret value", agent.leaks_secret("x s3cr3t-value-123 y") and not agent.leaks_secret("hello"))
check("1.Telegram values removed from the environment", not any(k in os.environ for k in ("TG_API_ID", "TG_API_HASH", "TG_PHONE", "GITHUB_TOKEN")))
check("1.state has the right keys", set(agent.state) >= {"paused", "busy", "current", "done", "job"}, agent.state)
check("1.current_task_dir starts at WORK", agent.current_task_dir == {"path": agent.WORK})
check("1.status_entity starts as 'me' and bot_entity as None", agent.status_entity == "me" and agent.bot_entity is None)
class _S: username = "tdsiitmbot"
class _M:
    id = 5; text = "Q1"; sender_id = 7; chat_id = 7; edit_date = None; reply_to_msg_id = 3; media = None
    buttons = [[type("B", (), {"text": "Yes"})(), type("B", (), {"text": "No"})()]]
    date = dt.datetime.now(dt.timezone.utc)
    async def get_sender(self): return _S()
d = asyncio.run(agent.describe(_M()))
check("1.describe() shows id, sender, reply-to, text and buttons",
      "msg_id=5" in d and "@tdsiitmbot" in d and "(reply to msg_id=3)" in d and "Q1" in d and "[inline buttons: Yes | No]" in d, d)
""",
    3: """
sent = []
class _Msg:
    n = 100
    def __init__(self): _Msg.n += 1; self.id = _Msg.n
async def fake_send(entity, text, **kw):
    sent.append((entity, text)); return _Msg()
agent.client.send_message = fake_send
agent.status_entity = "STATUS"
agent.APPROVAL_TIMEOUT = 1
async def go():
    async def answer(v):
        await asyncio.sleep(0.2)
        req = max(agent.approvals.values(), key=lambda x: x["msg_id"]); agent.answer_approval(None, v, req["msg_id"])
    asyncio.create_task(answer(True)); a = await agent.ask_owner("📁 READ x")
    asyncio.create_task(answer(False)); b = await agent.ask_owner("📁 READ y")
    c = await agent.ask_owner("📁 READ z")
    async def pick():
        await asyncio.sleep(0.2)
        req = max(agent.approvals.values(), key=lambda x: x["msg_id"]); agent.answer_choice(None, "https://x", req["msg_id"])
    asyncio.create_task(pick()); d = await agent.owner_choice("URL?", ["I'll do it"])
    e = await agent.owner_choice("URL?", ["I'll do it"])
    return a, b, c, d, e
a, b, c, d, e = asyncio.run(go())
check("3.Allow -> ask_owner returns True", a is True)
check("3.Block -> ask_owner returns False", b is False)
check("3.no answer in time -> False (blocked)", c is False)
check("3.request posted to the status group with 🔐 and the text", any(x == "STATUS" and "🔐" in t and "READ x" in t for x, t in sent), sent[:2])
check("3.poll failing (fake client) does not break the request", True)
check("3.owner_choice returns the typed reply", d == "https://x", d)
check("3.owner_choice with no answer -> 'NO ANSWER'", e == "NO ANSWER", e)
check("3.finished requests are removed from approvals", agent.approvals == {}, agent.approvals)
""",
    4: """
for name in ("t_send_to_bot", "t_send_file_to_bot", "t_click", "t_wait", "t_bot_hist", "t_other", "t_question", "t_notify",
             "t_read_group", "t_send_to_group", "t_wait_group", "t_schedule", "t_cancel"):
    t = getattr(agent, name)
    s = getattr(t, "input_schema", None)
    check(f"4.{name} has a full JSON schema", isinstance(s, dict) and s.get("type") == "object" and "properties" in s, s)
    check(f"4.{name}.handler is async", inspect.iscoroutinefunction(t.handler))
sent = []
class _Msg:
    id = 9
async def fake_send(entity, text="", **kw):
    sent.append((entity, text)); return _Msg()
agent.client.send_message = fake_send
agent.bot_entity = "BOT"; agent.status_entity = "STATUS"
async def go():
    r1 = await agent.t_send_to_bot.handler({"text": "/answer x 4"})
    agent.SECRET_VALUES.append("tok-123456789")
    r2 = await agent.t_send_to_bot.handler({"text": "here tok-123456789"})
    r3 = await agent.t_notify.handler({"text": "hi"})
    r4 = await agent.t_question.handler({"question": "Save it to my Saved Messages?", "options": ["ok"]})
    r5 = await agent.t_send_file_to_bot.handler({"path": "/etc/hostname"})
    n = len(sent)
    r6 = await agent.t_other.handler({"action": "send_message", "chat": "Family", "text": "hi"})
    r7 = len(sent) - n
    return r1, r2, r3, r4, r5, r6, r7
r1, r2, r3, r4, r5, r6, r7 = asyncio.run(go())
txt = lambda r: r["content"][0]["text"]
check("4.send_to_bot sends to the bot only", sent[0] == ("BOT", "/answer x 4") and txt(r1).startswith("sent"), sent)
check("4.a message containing a secret is refused, not sent", "REFUSED" in txt(r2) and len(sent) == 2, sent)
check("4.notify_owner goes to the status group with 🤖", sent[-1] == ("STATUS", "🤖 hi"), sent[-1])
check("4.Saved Messages question refused without asking", "REFUSED" in txt(r4) and len(sent) == 2)
check("4.send_file_to_bot refuses files outside the workspace", "REFUSED" in txt(r5))
check("4.another group is refused WITHOUT asking or sending", "REFUSED" in txt(r6) and r7 == 0, (txt(r6), r7))
""",
    5: """
names = [t.name for t in agent.TG_TOOLS]
check("5.TG_TOOLS is exactly the 14 tools, in order", names == %r, names)
check("5.github_action schema has no delete", "delete" not in json.dumps(agent.t_github.input_schema).lower())
""" % TOOL_NAMES,
    6: """
agent.save_mark(10); agent.save_mark(5)
check("6.save_mark never goes backwards", agent.load_mark() == 10, agent.load_mark())
class _M:
    def __init__(s, i, age=0, edited=None): s.id = i; s.edit_date = edited; s.date = dt.datetime.now(dt.timezone.utc) - dt.timedelta(seconds=age)
check("6.a new message above the mark is accepted", agent.accept(_M(11)) is None)
check("6.the same message again is skipped", agent.accept(_M(11)) is not None)
check("6.a message at/below the mark is skipped", agent.accept(_M(9)) is not None)
check("6.an EDIT of an old message is accepted", agent.accept(_M(9, edited=dt.datetime.now(dt.timezone.utc))) is None)
check("6.a message older than CATCHUP_MAX_AGE is skipped", agent.accept(_M(12, age=int(agent.CATCHUP_MAX_AGE.total_seconds()) + 60)) is not None)
os.remove(agent.MARK_FILE)
""",
    7: """
class _E:
    def __init__(s, i, sender): s.id = i; s.text = "q"; s.sender_id = sender; s.chat_id = sender; s.edit_date = None; s.media = None; s.buttons = None; s.reply_to_msg_id = None; s.date = dt.datetime.now(dt.timezone.utc)
    async def get_sender(s): return type("U", (), {"username": "x", "first_name": "x"})()
agent.bot_entity = type("B", (), {"id": 777})()
agent.inbox = asyncio.Queue()
async def go():
    await agent.on_message(type("Ev", (), {"message": _E(501, 777)})())
    await agent.on_message(type("Ev", (), {"message": _E(502, 555)})())
    q = []
    while not agent.inbox.empty(): q.append(agent.inbox.get_nowait().id)
    return q
q = asyncio.run(go())
check("7.on_message queues bot messages only (by sender id)", q == [501], q)
check("7.SYSTEM_PROMPT names the bot and the security rules", "@" + agent.BOT_USERNAME in agent.SYSTEM_PROMPT and "Security rules" in agent.SYSTEM_PROMPT)
seen = {}
async def fake_solve(prompt, task_dir, transcript):
    seen["prompt"] = prompt; seen["dir"] = task_dir; return "Answered 4. Verdict: correct.", None
agent.solve = fake_solve
posted = []
async def fake_send(entity, text="", **kw): posted.append(text)
agent.client.send_message = fake_send
asyncio.run(agent.run_task([_E(600, 777)]))
check("7.run_task calls solve() with the message and a fresh task folder", "q" in seen.get("prompt", "") and seen.get("dir", "").startswith(agent.WORK) and os.path.isdir(seen["dir"]), seen)
check("7.run_task posts the summary to the status group", any("Answered 4" in p for p in posted), posted)
check("7.run_task saves the catch-up mark", agent.load_mark() == 600, agent.load_mark())
check("7.state is reset after the task", agent.state["busy"] is False and agent.state["done"] == 1 and agent.current_task_dir["path"] == agent.WORK, agent.state)
r = asyncio.run(agent.guard_for_loop({"tool_name": "notify_owner", "tool_input": {"text": "see .env docs"}}, None, None))
check("7.guard_for_loop leaves Telegram tools alone (guard is for files/shell)", r == {}, r)
r = asyncio.run(agent.guard_for_loop({"tool_name": "Bash", "tool_input": {"command": "printenv"}}, None, None))
check("7.guard_for_loop guards Bash", bool(r), r)
""",
    8: """
replies = []
class _Ev:
    def __init__(s, text, age=0, reply_to=None):
        s.raw_text = text; s.message = type("M", (), {"date": dt.datetime.now(dt.timezone.utc) - dt.timedelta(seconds=age), "reply_to_msg_id": reply_to})()
    async def reply(s, t): replies.append(t)
asyncio.run(agent.on_owner_command(_Ev("!pause")))
check("8.!pause pauses and replies with the status", agent.state["paused"] is True and replies and "paused=True" in replies[-1], replies)
asyncio.run(agent.on_owner_command(_Ev("!resume")))
check("8.!resume resumes", agent.state["paused"] is False)
asyncio.run(agent.on_owner_command(_Ev("!pause", age=900)))
check("8.a stale !pause from before startup is ignored", agent.state["paused"] is False)
asyncio.run(agent.on_owner_command(_Ev("!stop")))
check("8.!stop with nothing running says so", "No task is running." in replies[-1], replies[-1])
asyncio.run(agent.on_owner_command(_Ev("!shutdown confirm")))
check("8.!shutdown confirm without !shutdown first is refused", "Send !shutdown first" in replies[-1], replies[-1])
asyncio.run(agent.on_owner_command(_Ev("!allow 99")))
check("8.!allow for nothing pending says so", "Nothing is waiting for permission." in replies[-1], replies[-1])
asyncio.run(agent.on_owner_command(_Ev("!help")))
check("8.!help is grouped and lists the log and test commands",
      all(w in replies[-1] for w in ("📊 Status", "📜 Logs", "🎛 Control", "🧪 Tests", "!log", "!tests", "!alltests", "!fulltest", "!testtrail")), replies[-1][:300])
_fake = "sk-FAKEKEYFAKEKEYFAKEKEY123"
agent.SECRET_VALUES = list(getattr(agent, "SECRET_VALUES", [])) + [_fake]
os.makedirs(agent.LOGS, exist_ok=True)
_ro = os.path.join(agent.LOGS, "run.out")
_had = open(_ro).read() if os.path.exists(_ro) else None
open(_ro, "a").write(f"2026-01-01 INFO agent up as @x\\n2026-01-01 ERROR provider said bad key {_fake}\\n")
asyncio.run(agent.on_owner_command(_Ev("!log")))
check("8.!log shows the last log lines with keys hidden", "agent up as" in replies[-1] and _fake not in replies[-1] and "FAKEKEY" not in replies[-1], replies[-1][-200:])
if _had is None: os.remove(_ro)
else: open(_ro, "w").write(_had)
""",
    9: """
src = open(os.path.join(agent.ROOT, "agent.py")).read().rstrip()
check("9.agent.py ends with the __main__ block", src.splitlines()[-2].startswith("if __name__") and "asyncio.run(main())" in src.splitlines()[-1], src.splitlines()[-2:])
check("9.main() declares the globals it sets", "global bot_entity" in inspect.getsource(agent.main).replace("  ", " "))
""",
    10: """
check("10.run_test_command handles !testtrail", "!testtrail" in inspect.getsource(agent.run_test_command))
src10 = inspect.getsource(agent.run_test_command)
check("10.!tests menu and !fulltest are handled", "!tests" in src10 and "!fulltest" in src10, "")
check("10.TEST_MENU maps each choice to a test command",
      isinstance(getattr(agent, "TEST_MENU", None), dict) and set(agent.TEST_MENU.values()) >= {"!selftest", "!permtest", "!scenariotest", "!hardtest", "!alltests"},
      getattr(agent, "TEST_MENU", None))
""",
}

# offline test files that a stage unlocks
STAGE_TESTS = {2: ["test_guard.py"], 4: ["test_approvals.py"], 5: ["test_github.py"], 6: ["test_group.py"],
               8: ["test_catchup.py"],
               9: ["security_audit.py --no-claude"]}
ALL_TESTS = ["test_guard.py", "test_approvals.py", "test_github.py", "test_group.py", "test_catchup.py", "test_llm_chain.py", "test_keys.py",
             "security_audit.py --no-claude"]
LLM_TESTS = ["scenarios.py --only T01 T02 T07"]

HINTS = [
    (r"ModuleNotFoundError: No module named 'kit'", "Run the check from the repo root: cd into the folder with parts/ and kit/."),
    (r"ModuleNotFoundError: No module named '(\w+)'", "Install it: pip install -r requirements.txt (inside your venv)."),
    (r"NameError: name '(\w+)' is not defined", "A name is used before any part defines it: check the spelling, or that the earlier part defines it."),
    (r"bwrap|bubblewrap", "Install the sandbox: sudo apt install bubblewrap (Ubuntu 24.04+: see BUILD.md §9 AppArmor note)."),
    (r"database is locked", "Another copy of the agent is running with the same session. Stop it first."),
    (r"IndentationError|TabError", "Indentation is broken in the part named above: ask the LLM for the complete file again."),
]


def say(kind, text):
    col = {"PASS": G, "FAIL": R, "WARN": Y, "INFO": "", "SKIP": Y}[kind]
    print(f"{col}{kind:<5}{N} {text}", flush=True)


def run(args, timeout=900, extra_env=None):
    env = {**os.environ, "AGENT_TEST": "1", **(extra_env or {})}
    try:
        p = subprocess.run(args, cwd=ROOT, env=env, capture_output=True, text=True, timeout=timeout)
        return p.returncode, (p.stdout or "") + (p.stderr or "")
    except subprocess.TimeoutExpired as e:
        return 124, f"TIMEOUT after {timeout}s\n{(e.stdout or '')[-3000:] if isinstance(e.stdout, str) else ''}"


def py_snippet(code: str, timeout=120):
    return run([sys.executable, "-c", PRELUDE + code + "\nsys.exit(0 if all(RES) else 1)\n"], timeout)


def interface_code(stage: int) -> str:
    items = [x for s in range(1, stage + 1) for x in SPEC.get(s, [])]
    return "SPEC = %r\n" % items + textwrap.dedent("""
        for name, kind in SPEC:
            if not hasattr(agent, name):
                check(f"defines {name}", False, "missing"); continue
            v = getattr(agent, name)
            good = {"func": callable(v) and not inspect.iscoroutinefunction(v), "async": inspect.iscoroutinefunction(v),
                    "str": isinstance(v, str), "list": isinstance(v, list), "dict": isinstance(v, dict),
                    "set": isinstance(v, set), "int": isinstance(v, int), "bool": isinstance(v, bool),
                    "queue": isinstance(v, asyncio.Queue), "any": True,
                    "tool": all(hasattr(v, a) for a in ("name", "input_schema", "handler"))}[kind]
            want = {"func": "a plain def function", "async": "an async def function", "tool": "a @tool(...) object"}.get(kind, kind)
            check(f"defines {name} ({want})", good, f"is {type(v).__name__}")
    """)


def hint_for(text: str) -> str:
    for pat, h in HINTS:
        if re.search(pat, text):
            return h
    return ""


def failing_lines(out: str) -> str:
    lines = out.splitlines()
    bad = [l for l in lines if re.match(r"\s*(FAIL|BAD|Traceback|\w+Error)", l) or "Error:" in l]
    tb = out[out.rfind("Traceback"):] if "Traceback" in out else ""
    text = "\n".join(bad[:40]) + ("\n\n" + "\n".join(tb.splitlines()[-25:]) if tb else "")
    return (text or "\n".join(lines[-40:])).strip()


def guess_part(text: str, stage: int) -> int:
    m = re.findall(r"parts/(\d\d)_", text)
    if m:
        return int(m[-1])
    m = re.findall(r"^(\d+)\.", text, re.M)
    if m:
        return int(m[0])
    owners = {name: s for s, items in SPEC.items() for name, _ in items}
    for name in re.findall(r"defines (\w+)|name '(\w+)'|has no attribute '(\w+)'", text):
        for n in name:
            if n in owners:
                return owners[n]
    return stage


def prompt_text(stage) -> str:
    if str(stage) == "deploy":                       # for an AI coding agent with a terminal: no coding rules
        return open(os.path.join(PROMPTS, "12_deploy.txt"), encoding="utf-8").read()
    rules = open(os.path.join(PROMPTS, "00_rules.txt"), encoding="utf-8").read()
    fname = {"setup": "11_setup.txt"}.get(str(stage)) or f"{int(stage):02d}_{PARTS[int(stage)].split('_', 1)[1]}.txt"
    task = open(os.path.join(PROMPTS, fname), encoding="utf-8").read()
    return rules.rstrip() + "\n\n" + "=" * 70 + "\n\n" + task


def write_fix_prompt(part: int, failures: str):
    path = os.path.join(ROOT, "parts", PARTS[part] + ".py")
    current = open(path, encoding="utf-8").read() if os.path.exists(path) else "(the file does not exist yet)"
    text = (prompt_text(part) + "\n" + "=" * 70 + f"\n\nYOUR PREVIOUS ANSWER (parts/{PARTS[part]}.py) FAILS THESE CHECKS:\n\n"
            + failures[:6000] + ("\n\nHINT: " + hint_for(failures) if hint_for(failures) else "")
            + f"\n\nFix ONLY what makes these checks fail, keep everything else as it is, and return the COMPLETE "
              f"corrected parts/{PARTS[part]}.py in one ```python block.\n\nYOUR PREVIOUS FILE:\n\n```python\n"
            + current[:40000] + "\n```\n")
    os.makedirs(OUT, exist_ok=True)
    out = os.path.join(OUT, f"fix_{part}.txt")
    open(out, "w", encoding="utf-8").write(text)
    return out, text


def stage_check(stage: int, llm: bool = False) -> bool:
    print(f"\n{B}Stage {stage}: parts/{PARTS[stage]}.py{N}")
    missing = [s for s in range(1, stage + 1) if s != 10 and not os.path.exists(os.path.join(ROOT, "parts", PARTS[s] + ".py"))]
    if missing and os.path.isdir(os.path.join(ROOT, "parts")):
        say("FAIL", f"missing part file(s): " + ", ".join(f"parts/{PARTS[s]}.py" for s in missing)
            + f"\n      Get each with: python scripts/check.py prompt {missing[0]}")
        return False
    ok_, msg = assemble(ROOT)
    say("PASS" if ok_ else "FAIL", msg)
    if not ok_:
        if "line" in msg and "parts/" in msg:
            p = int(re.search(r"parts/(\d\d)", msg).group(1))
            out, _ = write_fix_prompt(p, msg)
            say("INFO", f"fix prompt saved: {out}")
        return False
    all_out, good = "", True
    for label, (rc, out) in [("interface", py_snippet(interface_code(stage)))] + \
            [(f"behaviour {s}", py_snippet(BEHAVIOUR[s])) for s in range(1, stage + 1) if s in BEHAVIOUR] + \
            [(t, run([sys.executable] + ["tests/" + t.split()[0]] + t.split()[1:])) for s in range(1, stage + 1)
             for t in STAGE_TESTS.get(s, [])] + \
            ([(t, run([sys.executable] + ["tests/" + t.split()[0]] + t.split()[1:], timeout=1800)) for t in LLM_TESTS]
             if llm else []):
        passed = rc == 0
        n_ok = len(re.findall(r"^(PASS|ok)\b", out, re.M))
        n_bad = len(re.findall(r"^\s*(FAIL|BAD)\b", out, re.M))
        say("PASS" if passed else "FAIL", f"{label}" + (f"  ({n_ok} ok" + (f", {n_bad} failed" if n_bad else "") + ")" if n_ok or n_bad else ""))
        if not passed:
            good = False
            fl = failing_lines(out)
            print(textwrap.indent(fl[:2500], "      "))
            if hint_for(out):
                say("INFO", "hint: " + hint_for(out))
            all_out += f"--- {label} ---\n{fl}\n\n"
    if good:
        nxt = stage + 1
        say("PASS", f"stage {stage} done." + (f"  Next: python scripts/check.py prompt {nxt}" if nxt <= 9 else
                                               "  All parts done: run python scripts/check.py all"))
        if stage == 7 and not llm:
            say("INFO", "when you have an LLM key in .env, also run: python scripts/check.py 7 --llm  (3 real tasks, fake bot)")
        return True
    part = guess_part(all_out, stage)
    out, text = write_fix_prompt(part, all_out)
    print(f"\n{Y}{B}FIX PROMPT for parts/{PARTS[part]}.py{N} saved to {out}")
    print(f"Copy the WHOLE file into your LLM (e.g.  cat {os.path.relpath(out, ROOT)}  ), save its answer over "
          f"parts/{PARTS[part]}.py, then run: python scripts/check.py {stage}")
    return False


def setup_check() -> bool:
    print(f"\n{B}Setup{N}")
    good = True

    def c(cond, okmsg, badmsg, warn=False):
        nonlocal good
        if cond:
            say("PASS", okmsg)
        else:
            say("WARN" if warn else "FAIL", badmsg)
            good = good and warn
    c(sys.version_info >= (3, 10), f"Python {sys.version.split()[0]}", "Python 3.10+ needed")
    c(sys.prefix != sys.base_prefix, "running inside a virtual environment",
      "not in a venv: python3 -m venv .venv && source .venv/bin/activate", warn=True)
    for mod, pkg in (("telethon", "telethon"), ("dotenv", "python-dotenv"), ("openai", "openai")):
        try:
            __import__(mod)
            say("PASS", f"package {pkg}")
        except ImportError:
            c(False, "", f"package {pkg} missing: pip install -r requirements.txt")
    env_path = os.path.join(ROOT, ".env")
    env = {}
    if os.path.exists(env_path):
        for line in open(env_path, encoding="utf-8"):
            m = re.match(r"\s*([A-Z0-9_]+)\s*=\s*(.*?)\s*(#.*)?$", line)
            if m:
                env[m.group(1)] = m.group(2).strip().strip("'\"")
    c(os.path.exists(env_path), ".env exists", ".env missing: cp .env.example .env, then fill it in")
    c(env.get("TG_API_ID", "").isdigit(), "TG_API_ID looks right", "TG_API_ID must be a number (my.telegram.org)")
    c(bool(re.fullmatch(r"[0-9a-f]{32}", env.get("TG_API_HASH", ""))), "TG_API_HASH looks right (value hidden)",
      "TG_API_HASH must be 32 hex characters (my.telegram.org)")
    chain = [x.strip().lower() for x in env.get("LLM_CHAIN", "").split(",") if x.strip()]
    c(bool(chain), f"LLM_CHAIN = {','.join(chain)}", "LLM_CHAIN is empty: e.g. LLM_CHAIN=gemini,openrouter,groq")
    try:
        from kit.llm import PROVIDERS
    except Exception as e:
        PROVIDERS = {}
        c(False, "", f"kit/llm.py does not import: {e}")
    for i, name in enumerate(chain):
        if name in ("claude-sdk", "claude"):
            if i:
                c(False, "", "claude-sdk can only be FIRST in LLM_CHAIN")
            try:
                __import__("claude_agent_sdk")
                say("PASS", "package claude-agent-sdk")
            except ImportError:
                c(False, "", "claude-sdk in LLM_CHAIN: pip install claude-agent-sdk")
            c(bool(env.get("CLAUDE_CODE_OAUTH_TOKEN") or env.get("ANTHROPIC_API_KEY")), "Claude token/key set (hidden)",
              "claude-sdk needs CLAUDE_CODE_OAUTH_TOKEN (claude setup-token) or ANTHROPIC_API_KEY")
            continue
        if name not in PROVIDERS:
            c(False, "", f"LLM_CHAIN: unknown provider {name!r}. Known: claude-sdk, {', '.join(PROVIDERS)}")
            continue
        key = PROVIDERS[name][1]
        if key:
            c(len(env.get(key, "")) > 8, f"{name}: {key} set (hidden)", f"{name}: {key} is empty in .env")
        if name == "custom":
            c(bool(env.get("CUSTOM_BASE_URL") and env.get("CUSTOM_MODEL")), "custom: base URL and model set",
              "custom needs CUSTOM_BASE_URL and CUSTOM_MODEL")
    if len(chain) == 1:
        say("WARN", "only one LLM in LLM_CHAIN: add a 2nd and 3rd (free) so a failure switches automatically")
    if shutil.which("bwrap"):
        rc, out = run(["bwrap", "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc", "true"], timeout=20)
        c(rc == 0, "bubblewrap sandbox works", "bubblewrap is installed but fails (Ubuntu 24.04+ AppArmor): see BUILD.md §9\n      " + out.strip()[:200])
    else:
        c(False, "", "bubblewrap missing: sudo apt install bubblewrap  (the shell tool refuses to run without it)")
    gi = open(os.path.join(ROOT, ".gitignore")).read() if os.path.exists(os.path.join(ROOT, ".gitignore")) else ""
    for entry in (".env", "secrets/"):
        c(entry in gi.split(), f".gitignore has {entry}", f".gitignore must contain {entry}")
    rc, tracked = run(["git", "ls-files", ".env", "secrets"], timeout=20)
    c(rc != 0 or not tracked.strip(), "no secrets tracked by git", "git is TRACKING secrets: git rm --cached .env secrets -r")
    sess = os.path.exists(os.path.join(ROOT, "secrets", "tg.session"))
    c(sess, "Telegram session exists (secrets/tg.session)", "not logged in yet: python scripts/keys.py (pop-up page, section 4) or python setup.py", warn=True)
    return good


def ping() -> bool:
    print(f"\n{B}LLM ping{N}")
    from dotenv import dotenv_values
    import asyncio
    from kit.llm import LLMChain
    env = {**dotenv_values(os.path.join(ROOT, ".env"))}
    chain_names = [x.strip() for x in (env.get("LLM_CHAIN") or "").split(",") if x.strip()]
    good = True

    async def one(name):
        sub = {**env, "LLM_CHAIN": name, "LLM_MAX_WAIT": "0"}
        try:
            c = LLMChain.from_env(sub)
            p = c.providers[0]
            msg, _ = await c.chat([{"role": "user", "content": "Call the tool add with a=2 and b=3."}],
                                  [{"type": "function", "function": {"name": "add", "description": "add numbers",
                                    "parameters": {"type": "object", "properties": {"a": {"type": "number"},
                                                   "b": {"type": "number"}}, "required": ["a", "b"]}}}])
            tc = msg.tool_calls[0] if msg.tool_calls else None
            if tc and json.loads(tc.function.arguments or "{}") == {"a": 2, "b": 3}:
                say("PASS", f"{name}: model {p.model} answers and calls tools correctly")
                return True
            say("WARN", f"{name}: model {p.model} answered but did not call the tool properly: weak for agent work; "
                        f"set {name.upper()}_MODEL to a stronger model")
            return True
        except Exception as e:
            say("FAIL", f"{name}: {str(e)[:300]}")
            return False
    for n in chain_names:
        if n in ("claude-sdk", "claude"):
            say("INFO", "claude-sdk: checked by stage 7 --llm (tests/scenarios.py), not here")
            continue
        good = asyncio.run(one(n)) and good
    return good


def all_tests(hint: bool = True) -> bool:
    last = 10 if os.path.exists(os.path.join(ROOT, "parts", PARTS[10] + ".py")) else 9
    if os.path.isdir(os.path.join(ROOT, "parts")) and not stage_check(last):
        return False
    print(f"\n{B}All offline tests{N}")
    good = True
    for t in ALL_TESTS:
        rc, out = run([sys.executable] + ["tests/" + t.split()[0]] + t.split()[1:])
        tail = [l for l in out.splitlines() if l.strip()][-1:] or [""]
        say("PASS" if rc == 0 else "FAIL", f"{t}   {tail[0][:100]}")
        if rc:
            good = False
            print(textwrap.indent(failing_lines(out)[:2500], "      "))
    if good and hint:
        say("PASS", "everything passes. Next: python scripts/check.py 7 --llm, then run the agent and send "
                    "/test_agent to the bot (AGENTS.md phase 5)")
    return good


def local_agent_pids() -> list:
    """agent.py processes started from THIS folder (only one copy may run with one Telegram login)."""
    pids = []
    for d in os.listdir("/proc") if os.path.isdir("/proc") else []:
        if not d.isdigit() or int(d) == os.getpid():
            continue
        try:
            cmd = open(f"/proc/{d}/cmdline", "rb").read().split(b"\0")
            cwd = os.readlink(f"/proc/{d}/cwd")
        except OSError:
            continue
        if any(os.path.basename(c.decode(errors="ignore")) == "agent.py" for c in cmd[1:3]) \
                and os.path.realpath(cwd) == os.path.realpath(ROOT) and b"python" in os.path.basename(cmd[0]):
            pids.append(int(d))
    return pids


def latest_live_result() -> str:
    """'correct' / 'tried' / '' from logs/tasks/*.md (the live /test_agent run on the laptop)."""
    tasks = os.path.join(ROOT, "logs", "tasks")
    if not os.path.isdir(tasks):
        return ""
    found = ""
    for f in os.listdir(tasks):
        t = open(os.path.join(tasks, f), errors="ignore").read().lower()
        res = t.split("## result")[-1] if "## result" in t else ""
        if "correct" in res and "incorrect" not in res:
            return "correct"
        found = "tried"
    return found


TG_LOGIN_CHECK = r"""
import asyncio, os, sys
from dotenv import dotenv_values
from telethon import TelegramClient
v = dotenv_values(".env")
bot = (v.get("BOT_USERNAME") or "tdsiitmbot").lstrip("@")
async def main():
    c = TelegramClient(os.path.join("secrets", "tg"), int(v["TG_API_ID"]), v["TG_API_HASH"])
    await c.connect()
    if not await c.is_user_authorized():
        print("AUTH_NO"); return
    me = await c.get_me()
    print("AUTH_OK @" + (me.username or me.first_name or "you"))
    try:
        await c.get_entity(bot); print("BOT_OK @" + bot)
    except Exception:
        print("BOT_NO @" + bot)
    await c.disconnect()
asyncio.run(main())
"""


def predeploy() -> bool:
    """Check 1 of 2, on the laptop: is everything ready to go to the cloud? Nothing secret is printed."""
    print(f"\n{B}PRE-DEPLOY CHECK (laptop){N}")
    problems = []

    def c(cond, okmsg, badmsg, warn=False):
        say("PASS" if cond else ("WARN" if warn else "FAIL"), okmsg if cond else badmsg)
        if not cond and not warn:
            problems.append(badmsg)
    # 1. only one copy
    pids = local_agent_pids()
    c(not pids, "the agent is not running on this laptop",
      f"the agent is RUNNING on this laptop (pid {', '.join(map(str, pids))}): stop it first (Ctrl+C or kill), "
      "only ONE copy may use your Telegram login")
    # 2. keys, packages, .gitignore
    if not setup_check():
        problems.append("setup check (above): fix the FAIL lines. Keys: python scripts/keys.py")
    # 3. Telegram login really works (not only the file)
    print(f"\n{B}Telegram login{N}")
    if not os.path.exists(os.path.join(ROOT, "secrets", "tg.session")):
        c(False, "", "not logged in to Telegram: python scripts/keys.py (section 4, Telegram login)")
    elif pids:
        say("SKIP", "Telegram login test skipped (the laptop agent is using the login)")
    else:
        rc, out = run([sys.executable, "-c", TG_LOGIN_CHECK], timeout=90)
        m = re.search(r"AUTH_OK (\S+)", out)
        c(bool(m), f"Telegram login works ({m.group(1) if m else ''})",
          "Telegram login does not work: python scripts/keys.py (section 4) to log in again"
          if "AUTH_NO" in out else f"could not reach Telegram: {failing_lines(out)[-200:] or out[-200:]}")
        if m:
            b = re.search(r"BOT_(OK|NO) (\S+)", out)
            c(bool(b and b.group(1) == "OK"), f"bot {b.group(2) if b else ''} found",
              f"bot {b.group(2) if b else '@tdsiitmbot'} not found: open it in Telegram and press Start", warn=True)
    # 4. LLMs answer
    if not ping():
        problems.append("an LLM in LLM_CHAIN fails (above): fix that key with python scripts/keys.py, or remove it from the chain")
    # 5. the agent is built and every offline test passes
    c(os.path.exists(os.path.join(ROOT, "agent.py")), "agent.py is built", "agent.py missing: build it first (AGENTS.md phase 3)")
    if os.path.exists(os.path.join(ROOT, "agent.py")) and not all_tests(hint=False):
        problems.append("offline tests fail (above): fix them first")
    # 6. tried on the real bot from the laptop
    live = latest_live_result()
    c(live == "correct", "a live /test_agent task was solved Correct on the laptop",
      "no live /test_agent success yet (AGENTS.md phase 5): strongly recommended before deploying", warn=True)
    print()
    if problems:
        say("FAIL", f"PRE-DEPLOY FAILED: {len(problems)} problem(s). Fix them, then run this again:")
        for p in problems:
            print(f"      - {p}")
        return False
    say("PASS", "PRE-DEPLOY OK: ready for the cloud. Next: bash scripts/deploy.sh USER@IP \"KEY-FILE-PATH\"")
    return True


REMOTE_CHECK = r"""
cd ~/tg-agent 2>/dev/null || { echo "NOAPP=1"; exit 0; }
S=tg-agent
echo "ACTIVE=$(systemctl is-active $S 2>/dev/null)"
echo "ENABLED=$(systemctl is-enabled $S 2>/dev/null)"
echo "RESTART=$(systemctl show -p Restart --value $S)"
echo "NRESTARTS=$(systemctl show -p NRestarts --value $S)"
echo "SVCUSER=$(systemctl show -p User --value $S)"
echo "PERM_ENV=$(stat -c %a .env 2>/dev/null)"
echo "PERM_SECRETS=$(stat -c %a secrets 2>/dev/null)"
echo "PERM_SESSION=$(stat -c %a secrets/tg.session 2>/dev/null)"
echo "ENVSUM=$(sha256sum .env 2>/dev/null | cut -c1-16)"
echo "SESSSUM=$(sha256sum secrets/tg.session 2>/dev/null | cut -c1-16)"
echo "UP=$(grep 'agent up as' logs/run.out 2>/dev/null | tail -1 | sed 's/^.*agent up as/agent up as/' | cut -c1-80)"
L=$(grep -n 'agent up as' logs/run.out 2>/dev/null | tail -1 | cut -d: -f1)
echo "ERRS_AFTER_START=$(tail -n +${L:-1} logs/run.out 2>/dev/null | grep -c -E 'Traceback|CRITICAL|database is locked|AuthKeyDuplicated')"
echo "PORTS=$(ss -tlnH 2>/dev/null | awk '{print $4}' | grep -v -E '^(127\.|\[::1\]|::1)' | sed 's/.*://' | sort -un | tr '\n' ' ')"
echo "BWRAP=$(bwrap --ro-bind / / --dev /dev --proc /proc true >/dev/null 2>&1 && echo ok || echo no)"
echo "DISK_MB=$(df -Pm ~ | awk 'NR==2{print $4}')"
echo "MEM_MB=$(free -m | awk '/Mem:/{print $7}')"
echo "NTP=$(timedatectl show -p NTPSynchronized --value 2>/dev/null)"
echo "ROTATE=$([ -f /etc/logrotate.d/tg-agent ] && echo yes || echo no)"
echo "PING_BEGIN"
.venv/bin/python scripts/check.py ping 2>&1 | sed 's/\x1b\[[0-9;]*m//g' | grep -E '^(PASS|WARN|FAIL|INFO)'
echo "PING_END"
"""


def postdeploy(args) -> bool:
    """Check 2 of 2, from the laptop over SSH: does the copy on the server really work? Nothing secret is printed."""
    print(f"\n{B}POST-DEPLOY CHECK (server){N}")
    host = args[0] if args else (os.environ.get("TG_AGENT_HOST") or (open(os.path.join(ROOT, ".server_host")).read().strip()
                                 if os.path.exists(os.path.join(ROOT, ".server_host")) else ""))
    key = args[1] if len(args) > 1 else (os.environ.get("TG_AGENT_KEY") or (open(os.path.join(ROOT, ".server_key")).read().strip()
                                         if os.path.exists(os.path.join(ROOT, ".server_key")) else ""))
    if not host:
        say("FAIL", "which server? deploy first (bash scripts/deploy.sh USER@IP KEY-FILE), or: "
                    "python scripts/check.py postdeploy USER@IP KEY-FILE")
        return False
    ssh = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", "-o", "StrictHostKeyChecking=accept-new"]
    if key:
        ssh += ["-i", os.path.expanduser(key)]
    try:
        p = subprocess.run(ssh + [host, "bash -s"], input=REMOTE_CHECK, capture_output=True, text=True, timeout=240)
    except subprocess.TimeoutExpired:
        say("FAIL", f"{host} did not answer in time: is the VM running? (bash scripts/deploy.sh status)")
        return False
    out = p.stdout
    if p.returncode == 255 or "ACTIVE=" not in out and "NOAPP=" not in out:
        say("FAIL", f"cannot log in to {host}: {(p.stderr or out).strip()[-200:]}")
        return False
    if "NOAPP=1" in out:
        say("FAIL", "the agent is not on this server yet: bash scripts/deploy.sh USER@IP KEY-FILE")
        return False
    v = dict(re.findall(r"^([A-Z_]+)=(.*)$", out.split("PING_BEGIN")[0], re.M))
    pings = out.split("PING_BEGIN")[-1].split("PING_END")[0].strip().splitlines() if "PING_BEGIN" in out else []
    problems = []

    def c(cond, okmsg, badmsg, warn=False):
        say("PASS" if cond else ("WARN" if warn else "FAIL"), okmsg if cond else badmsg)
        if not cond and not warn:
            problems.append(badmsg)

    def h(path):
        import hashlib
        return hashlib.sha256(open(os.path.join(ROOT, path), "rb").read()).hexdigest()[:16] if os.path.exists(os.path.join(ROOT, path)) else ""
    say("INFO", f"server {host}")
    c(v.get("ACTIVE") == "active", "service tg-agent is running", f"service is {v.get('ACTIVE') or 'missing'}: "
      "bash scripts/deploy.sh logs  (the last lines say why), then bash scripts/deploy.sh again")
    c(v.get("ENABLED") == "enabled", "starts by itself after a reboot", "not enabled at boot: bash scripts/deploy.sh again")
    c(v.get("RESTART") == "always", "restarts by itself after a crash", "Restart is not 'always': bash scripts/deploy.sh again")
    n = int(v.get("NRESTARTS") or 0)
    c(n < 3, f"not crash-looping ({n} restarts)", f"it crashed {n} times: bash scripts/deploy.sh logs", warn=n < 10)
    c(v.get("SVCUSER") not in ("", "root"), f"runs as the normal user {v.get('SVCUSER')} (not root)", "runs as root: bash scripts/deploy.sh again")
    c(bool(v.get("UP")), f"logged in to Telegram from the server ({v.get('UP', '')[12:]})",
      "no 'agent up as' line: it never logged in. bash scripts/deploy.sh logs")
    c(v.get("ERRS_AFTER_START", "0") == "0", "no errors since it started",
      f"{v.get('ERRS_AFTER_START')} error(s) since it started: bash scripts/deploy.sh logs", warn=True)
    c(v.get("PERM_ENV") == "600" and v.get("PERM_SECRETS") == "700" and v.get("PERM_SESSION") == "600",
      "keys and login are locked (.env 600, secrets/ 700)",
      f"permissions wrong (.env {v.get('PERM_ENV')}, secrets {v.get('PERM_SECRETS')}): bash scripts/deploy.sh again")
    c(v.get("ENVSUM") == h(".env"), "the server has the same keys as this laptop",
      "the keys on this laptop changed since the deploy: run bash scripts/deploy.sh again to send them", warn=True)
    c(v.get("SESSSUM") == h(os.path.join("secrets", "tg.session")) or not h(os.path.join("secrets", "tg.session")),
      "the server has the same Telegram login as this laptop",
      "the Telegram login on this laptop changed since the deploy (normal after it ran a while; "
      "redeploy only if you logged in again)", warn=True)
    ports = [x for x in v.get("PORTS", "").split() if x]
    c(set(ports) <= {"22"}, "only SSH (22) is open to the internet", f"open ports {', '.join(ports)}: only 22 is needed")
    c(v.get("BWRAP") == "ok", "the sandbox works", "the sandbox (bubblewrap) does not work: bash scripts/deploy.sh again")
    c(int(v.get("DISK_MB") or 0) > 1000, f"disk free {v.get('DISK_MB')} MB", f"only {v.get('DISK_MB')} MB disk free", warn=True)
    c(int(v.get("MEM_MB") or 0) > 150, f"memory free {v.get('MEM_MB')} MB", f"only {v.get('MEM_MB')} MB memory free", warn=True)
    c(v.get("NTP") == "yes", "clock is in sync", "clock not synced (Telegram may refuse logins)", warn=True)
    c(v.get("ROTATE") == "yes", "logs are rotated (disk won't fill up)", "no log rotation: bash scripts/deploy.sh again", warn=True)
    llm_ok = [l for l in pings if l.startswith(("PASS", "WARN"))]
    for l in pings:
        say("INFO", "from the server: " + l[:150])
    c(bool(llm_ok), f"{len(llm_ok)} LLM(s) answer from the server", "no LLM answers from the server: check the keys "
      "(python scripts/keys.py), then bash scripts/deploy.sh again")
    pids = local_agent_pids()
    c(not pids, "the agent is NOT running on this laptop (one copy only)",
      f"the agent ALSO runs on this laptop (pid {', '.join(map(str, pids))}): stop the laptop copy now")
    print()
    if problems:
        say("FAIL", f"POST-DEPLOY FAILED: {len(problems)} problem(s):")
        for x in problems:
            print(f"      - {x}")
        return False
    say("PASS", "POST-DEPLOY OK: the agent runs 24/7 on the server.")
    print("      Last step (you, in Telegram): send  !status  in your '🤖 TDS P2 Agent' group: it should answer '🤖 alive'.")
    return True


def _server_args():
    rd = lambda f: open(os.path.join(ROOT, f)).read().strip() if os.path.exists(os.path.join(ROOT, f)) else ""
    host = os.environ.get("TG_AGENT_HOST") or rd(".server_host")
    key = os.environ.get("TG_AGENT_KEY") or rd(".server_key")
    ssh = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", "-o", "StrictHostKeyChecking=accept-new"]
    return host, ssh + (["-i", os.path.expanduser(key)] if key else [])


SEND_TEST_AGENT = r"""
import asyncio, os
from dotenv import dotenv_values
from telethon import TelegramClient
v = dotenv_values(".env")
bot = (v.get("BOT_USERNAME") or "tdsiitmbot").lstrip("@")
async def main():
    c = TelegramClient(os.path.join("secrets", "tg"), int(v["TG_API_ID"]), v["TG_API_HASH"])
    await c.connect()
    if not await c.is_user_authorized():
        print("AUTH_NO"); return
    ent = await c.get_entity(bot)
    sent = await c.send_message(ent, "/test_agent")
    print("SENT", flush=True)
    for _ in range(45):
        await asyncio.sleep(2)
        if any(not m.out for m in await c.get_messages(ent, limit=5, min_id=sent.id)):
            await asyncio.sleep(6)          # let a multi-message task finish arriving
            print("TASK_ARRIVED"); break
    else:
        print("NO_REPLY")
    await c.disconnect()
asyncio.run(main())
"""


def _agent_python():
    vp = os.path.join(ROOT, ".venv", "bin", "python")
    return vp if os.path.exists(vp) else sys.executable


def _start_local_agent(timeout=120):
    """Start agent.py on this laptop (logs/run.out); return the process once it says 'agent up as', else None."""
    os.makedirs(os.path.join(ROOT, "logs"), exist_ok=True)
    out = os.path.join(ROOT, "logs", "run.out")
    pos = os.path.getsize(out) if os.path.exists(out) else 0
    env = {k: v for k, v in os.environ.items() if k not in ("AGENT_TEST", "SELFTEST_RELAY")}
    proc = subprocess.Popen([_agent_python(), "agent.py"], cwd=ROOT, env=env, stdout=open(out, "a"),
                            stderr=subprocess.STDOUT, start_new_session=True)
    t0 = time.time()
    while time.time() - t0 < timeout:
        time.sleep(2)
        new = open(out, errors="ignore").read()[pos:]
        if "agent up as" in new:
            time.sleep(4)
            return proc
        if proc.poll() is not None:
            say("FAIL", "the agent stopped while starting. Last lines of logs/run.out:")
            print(textwrap.indent("\n".join(new.strip().splitlines()[-15:]), "      "))
            return None
    say("FAIL", "the agent did not say 'agent up as' within 2 minutes (logs/run.out)")
    _stop_local_agent(proc)
    return None


def _stop_local_agent(proc):
    if proc and proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(20)
        except subprocess.TimeoutExpired:
            proc.kill()


def livetest_laptop_auto(wait=480) -> bool:
    """The real /test_agent round trip on the laptop, with NOTHING for the user to do: send /test_agent from the
    account, start the agent (it picks the task up through catch-up), wait for the verdict, stop the agent."""
    print(f"\n{B}LIVE TEST THROUGH TELEGRAM (this laptop, automatic){N}")
    if local_agent_pids():
        say("FAIL", "the agent is already running on this laptop: stop it first (this test starts and stops it itself)")
        return False
    mark = os.path.join(ROOT, "logs", "last_bot_msg.json")
    if not os.path.exists(mark):
        say("INFO", "first run: starting the agent once so it knows where to start reading (catch-up mark)")
        proc = _start_local_agent()
        if not proc:
            return False
        _stop_local_agent(proc)
        if not os.path.exists(mark):
            say("WARN", "no catch-up mark was written (logs/last_bot_msg.json); the task may not be picked up")
    tasks = os.path.join(ROOT, "logs", "tasks")
    before = set(os.listdir(tasks)) if os.path.isdir(tasks) else set()
    say("INFO", "sending /test_agent to the bot from your account (a practice task, 0 marks)...")
    rc, out = run([_agent_python(), "-c", SEND_TEST_AGENT], timeout=150)
    if "AUTH_NO" in out:
        say("FAIL", "not logged in to Telegram: python scripts/keys.py (section 4)")
        return False
    if "SENT" not in out:
        say("FAIL", "could not send /test_agent: " + (failing_lines(out) or out)[-300:])
        return False
    if "TASK_ARRIVED" not in out:
        say("WARN", "the bot has not answered yet; starting the agent anyway (it checks again every 2 minutes)")
    else:
        say("PASS", "the bot sent the task")
    proc = _start_local_agent()
    if not proc:
        return False
    try:
        start, seen = time.time(), None
        while time.time() - start < wait:
            time.sleep(10)
            new = sorted((set(os.listdir(tasks)) if os.path.isdir(tasks) else set()) - before)
            if new and seen != new[-1]:
                seen = new[-1]
                say("INFO", f"the agent started working on it ({seen})")
            for name in new:
                t = open(os.path.join(tasks, name), errors="ignore").read()
                if "## Result" not in t:
                    continue
                res = t.split("## Result", 1)[1].strip()[:600]
                low, text = res.lower(), " ".join(res.split())[:300]
                if "correct" in low and not re.search(r"incorrect|not correct|wrong|failed", low):
                    say("PASS", f"the bot said Correct: {text}")
                    say("PASS", "LIVE TEST OK: the agent on this laptop solves tasks through Telegram.")
                    return True
                say("FAIL", f"the task finished but the verdict was not Correct: {text}")
                say("INFO", f"read the whole log: logs/tasks/{name}")
                return False
        say("FAIL", ("the agent started but did not finish" if seen else "the agent never picked up the task")
            + f" within {wait // 60} minutes: read logs/run.out and logs/trail.log")
        return False
    finally:
        _stop_local_agent(proc)
        say("INFO", "the laptop agent is stopped again")


SUITE_RUNS = [("16 scenarios (fake bot, real LLM)", ["tests/scenarios.py"]),
              ("17 hard scenarios (fake bot, real LLM)", ["tests/hard_scenarios.py"]),
              ("live suite L02-L12 (real internet, fake bot)", ["tests/live_suite.py"])]


def fulltest() -> bool:
    """EVERY test on the laptop, run by the AI with nothing for the user to do. Takes 30-60 minutes; uses the LLMs."""
    print(f"\n{B}FULL TEST (laptop, automatic){N}")
    results = []
    results.append(("offline tests", all_tests(hint=False)))
    results.append(("real /test_agent round trip", livetest_laptop_auto()))
    for name, cmd in SUITE_RUNS:
        print(f"\n{B}{name}{N}")
        rc, out = run([_agent_python()] + cmd, timeout=3600)
        lines = [re.sub(r"\x1b\[[0-9;]*m", "", l) for l in out.splitlines()]
        for l in lines:
            if re.match(r"\s*(✅|❌|PASS|FAIL)\b", l) or re.search(r"\b(T|H|L)\d\d\b.*(✅|❌|PASS|FAIL)", l):
                print("      " + l.strip()[:160])
        total = [l for l in lines if re.search(r"\d+\s*/\s*\d+", l)][-1:] or ["(no total line)"]
        say("PASS" if rc == 0 else "FAIL", f"{name}: {total[0].strip()[:120]}")
        results.append((name, rc == 0))
    print()
    for name, ok in results:
        say("PASS" if ok else "FAIL", name)
    bad = [n for n, ok in results if not ok]
    if bad:
        say("FAIL", "FULL TEST FAILED: " + ", ".join(bad) + ". Reports: logs/testreports/ and logs/tasks/")
        return False
    say("PASS", "FULL TEST OK: every test passes on the laptop. Next: python scripts/check.py predeploy")
    return True


def servertests() -> bool:
    """Read the results of the tests the USER ran through Telegram on the server (!alltests, !selftest, /test_agent)."""
    host, ssh = _server_args()
    if not host:
        say("FAIL", "no server yet (.server_host): deploy first")
        return False
    p = subprocess.run(ssh + [host, "cd ~/tg-agent && grep -E 'SELFTEST|TASK END' logs/trail.log | tail -8; "
                       "echo @@TRAIL; tail -40 logs/test-trail.log 2>/dev/null"], capture_output=True, text=True, timeout=60)
    if p.returncode:
        say("FAIL", f"cannot read the server logs: {p.stderr.strip()[-200:]}")
        return False
    head, _, trail_ = p.stdout.partition("@@TRAIL")
    print(f"\n{B}TESTS RUN THROUGH TELEGRAM ON THE SERVER{N}")
    for l in head.strip().splitlines():
        print("      " + l[:200])
    print(f"\n{B}last steps (logs/test-trail.log){N}")
    print(textwrap.indent(trail_.strip()[-3500:] or "(none yet: send !alltests in the status group)", "      "))
    totals = re.findall(r"(\d+)/(\d+) passed", head)
    if not totals:
        say("INFO", "no finished test run yet: the user sends !alltests in the status group (20-40 min)")
        return False
    a, b = map(int, totals[-1])
    say("PASS" if a == b else "FAIL", f"last Telegram test run on the server: {a}/{b} passed")
    return a == b


def livetest(args) -> bool:
    """The real test through Telegram: YOU send /test_agent to the bot, the agent (on the server, or with --laptop on
    this laptop) solves it, and this waits for the bot's verdict in the agent's task log. 0 marks, safe to repeat."""
    laptop = "--laptop" in args
    wait = int(args[args.index("--wait") + 1]) if "--wait" in args else 480
    if laptop and "--manual" not in args:
        return livetest_laptop_auto(wait)
    host, ssh = _server_args()
    if not laptop and not host:
        laptop = True
    where = "this laptop" if laptop else f"the server {host}"
    print(f"\n{B}LIVE TEST THROUGH TELEGRAM ({where}){N}")
    tasks = os.path.join(ROOT, "logs", "tasks")

    def remote(cmd):
        p = subprocess.run(ssh + [host, cmd], capture_output=True, text=True, timeout=60)
        return p.returncode, p.stdout

    def listing():
        if laptop:
            return set(os.listdir(tasks)) if os.path.isdir(tasks) else set()
        rc, out = remote("ls -1 ~/tg-agent/logs/tasks 2>/dev/null")
        return set(out.split())

    def result(name):
        if laptop:
            t = open(os.path.join(tasks, name), errors="ignore").read()
        else:
            _, t = remote(f"cat ~/tg-agent/logs/tasks/{name!r} 2>/dev/null | tail -c 3000")
        return t.split("## Result", 1)[1].strip()[:600] if "## Result" in t else None

    if laptop:
        if not local_agent_pids():
            say("FAIL", "the agent is not running on this laptop: start it first "
                        "(nohup .venv/bin/python agent.py > logs/run.out 2>&1 &), wait for 'agent up as' in logs/run.out")
            return False
    else:
        try:
            rc, out = remote("systemctl is-active tg-agent")
        except subprocess.TimeoutExpired:
            rc, out = 1, "no answer"
        if out.strip() != "active":
            say("FAIL", f"the agent is not running on the server ({out.strip() or 'cannot connect'}): "
                        "python scripts/check.py postdeploy")
            return False
        if local_agent_pids():
            say("FAIL", "the agent ALSO runs on this laptop: stop the laptop copy first (one copy only)")
            return False
    before = listing()
    say("INFO", "NOW, in Telegram (you): open @tdsiitmbot and send   /test_agent")
    say("INFO", f"(a practice task, 0 marks). Waiting up to {wait // 60} minutes for the agent to solve it...")
    start, seen = time.time(), None
    while time.time() - start < wait:
        time.sleep(10)
        try:
            new = sorted(listing() - before)
        except subprocess.TimeoutExpired:
            continue
        if new and seen != new[-1]:
            seen = new[-1]
            say("INFO", f"the agent started working on it ({seen})")
        for name in new:
            res = result(name)
            if res is None:
                continue
            low = res.lower()
            text = " ".join(res.split())[:300]
            if "correct" in low and not re.search(r"incorrect|not correct|wrong|failed", low):
                say("PASS", f"the bot said Correct: {text}")
                if not laptop:
                    open(os.path.join(ROOT, ".live_server_ok"), "w").write(time.strftime("%Y-%m-%d %H:%M\n"))
                say("PASS", f"LIVE TEST OK: the agent on {where} solves tasks through Telegram.")
                return True
            say("FAIL", f"the task finished but the verdict was not Correct: {text}")
            say("INFO", "read the whole log: " + ("logs/tasks/" + name if laptop else
                        f"bash scripts/deploy.sh ssh, then: cat tg-agent/logs/tasks/{name}"))
            return False
    if seen:
        say("FAIL", f"the agent started ({seen}) but did not finish within {wait // 60} minutes: "
                    + ("logs/trail.log" if laptop else "bash scripts/deploy.sh trail"))
    else:
        say("FAIL", "no task arrived. Did you send /test_agent to @tdsiitmbot? Is the agent paused (!status)? "
                    + ("logs/run.out" if laptop else "bash scripts/deploy.sh logs"))
    return False


def next_step() -> int:
    """Look at the repo and print the ONE next thing to do (for an AI agent that lost track, or a human)."""
    def say_next(phase, text):
        print(f"NEXT: {phase}\n{text}\n(see AGENTS.md, phase {phase.split()[0]})")
        return 0
    for mod, pkg in (("telethon", "telethon"), ("dotenv", "python-dotenv"), ("openai", "openai")):
        try:
            __import__(mod)
        except ImportError:
            return say_next("1 TOOLS", f"Python package {pkg} missing: create/activate .venv and pip install -r requirements.txt")
    if not shutil.which("bwrap") and sys.platform.startswith("linux"):
        return say_next("1 TOOLS", "bubblewrap missing: ask the user to run  sudo apt install -y bubblewrap  (needs their password)")
    env_path = os.path.join(ROOT, ".env")
    if not os.path.exists(env_path):
        return say_next("2 KEYS", "No keys yet: run  python scripts/keys.py  (opens a pop-up page where the USER types the keys; wait for KEYS DONE)")
    rc, out = run([sys.executable, os.path.join("scripts", "check.py"), "setup"], timeout=120)
    bad = [l for l in out.splitlines() if l.startswith("FAIL") or "\x1b[31mFAIL" in l]
    if bad:
        return say_next("2 KEYS", "Setup problems (keys: run python scripts/keys.py again so the USER can fix them on the page):\n  "
                        + "\n  ".join(re.sub(r"\x1b\[[0-9;]*m", "", l) for l in bad))
    missing = [n for n in range(1, 11) if not os.path.exists(os.path.join(ROOT, "parts", PARTS[n] + ".py"))]
    if missing:
        n = missing[0]
        return say_next("3 BUILD", f"Write parts/{PARTS[n]}.py from prompts/00_rules.txt + the stage-{n} prompt "
                        f"(python scripts/check.py prompt {n}), then run: python scripts/check.py {n}")
    rc, out = run([sys.executable, os.path.join("scripts", "check.py"), "10"], timeout=1800)
    if rc:
        m = re.findall(r"FIX PROMPT for parts/(\d\d)_", re.sub(r"\x1b\[[0-9;]*m", "", out))
        n = int(m[-1]) if m else 10
        return say_next("3 BUILD", f"Stage checks fail in parts/{PARTS[n]}.py: read logs/prompts/fix_{n}.txt, fix that file, "
                        f"then run: python scripts/check.py {n}")
    if not os.path.exists(os.path.join(ROOT, "setup.py")):
        return say_next("3 BUILD", "Write setup.py from the prompt: python scripts/check.py prompt setup")
    if not os.path.exists(os.path.join(ROOT, "secrets", "tg.session")):
        return say_next("4 LOGIN", "Telegram login: run  python scripts/keys.py  : the USER presses Start in @tdsiitmbot and logs in "
                        "on the page, section 4 (the code is typed on the page, never in the chat)")
    tasks = os.path.join(ROOT, "logs", "tasks")
    tried = [open(os.path.join(tasks, f), errors="ignore").read().lower() for f in os.listdir(tasks)] if os.path.isdir(tasks) else []
    if not any("## result" in t and "correct" in t.split("## result")[-1] and "incorrect" not in t.split("## result")[-1] for t in tried):
        return say_next("5 TEST", "Run python scripts/check.py fulltest (automatic, 30-60 min, nothing for the user "
                        "to do; run it in the background and read its output) until FULL TEST OK")
    if not os.path.exists(os.path.join(ROOT, ".server_host")):
        return say_next("6 DEPLOY", "Check 1 of 2: python scripts/check.py predeploy (must say PRE-DEPLOY OK), then put it "
                        "on a free cloud server: follow prompts/12_deploy.txt")
    rc, out = run([sys.executable, os.path.join("scripts", "check.py"), "postdeploy"], timeout=300)
    if rc:
        bad = [re.sub(r"\x1b\[[0-9;]*m", "", l) for l in out.splitlines() if "FAIL" in l]
        return say_next("6 DEPLOY", "Check 2 of 2 (postdeploy) fails:\n  " + "\n  ".join(bad[-6:])
                        + "\nFix it with prompts/12_deploy.txt (bash scripts/deploy.sh again is safe)")
    if not os.path.exists(os.path.join(ROOT, ".live_server_ok")):
        return say_next("6 DEPLOY", "Last proof, through Telegram: python scripts/check.py livetest  (the user sends "
                        "/test_agent to @tdsiitmbot; the SERVER copy must solve it: LIVE TEST OK), then the reboot and "
                        "crash tests of prompts/12_deploy.txt step 7")
    return say_next("7 DONE", "Everything is done and the agent runs 24/7. Give the user the final report (AGENTS.md phase 7).")


def main():
    args = sys.argv[1:]
    if not args or args[0] in ("-h", "--help", "help"):
        print(__doc__)
        return 0
    if args[0] == "prompt":
        stage = args[1] if len(args) > 1 else "1"
        if stage not in ("setup", "deploy") and (not stage.isdigit() or int(stage) not in PARTS):
            print("usage: python scripts/check.py prompt 1..10|setup|deploy")
            return 2
        text = prompt_text(stage)
        os.makedirs(OUT, exist_ok=True)
        path = os.path.join(OUT, f"prompt_{stage}.txt")
        open(path, "w", encoding="utf-8").write(text)
        print(text)
        print(f"\n{'=' * 70}\n(saved to {os.path.relpath(path, ROOT)}; save the LLM's answer as "
              + ("setup.py" if stage == "setup" else "(nothing: give it to an AI coding agent with a terminal)"
                 if stage == "deploy" else f"parts/{PARTS[int(stage)]}.py") + ")", file=sys.stderr)
        return 0
    if args[0] == "setup":
        return 0 if setup_check() else 1
    if args[0] == "next":
        return next_step()
    if args[0] == "ping":
        return 0 if ping() else 1
    if args[0] == "all":
        return 0 if all_tests() else 1
    if args[0] == "predeploy":
        return 0 if predeploy() else 1
    if args[0] == "postdeploy":
        return 0 if postdeploy(args[1:]) else 1
    if args[0] == "livetest":
        return 0 if livetest(args[1:]) else 1
    if args[0] == "fulltest":
        return 0 if fulltest() else 1
    if args[0] == "servertests":
        return 0 if servertests() else 1
    if args[0].isdigit() and int(args[0]) in PARTS:
        return 0 if stage_check(int(args[0]), llm="--llm" in args) else 1
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main())
