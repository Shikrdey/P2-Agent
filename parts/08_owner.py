"""Part 8: the owner's !commands, replies to permission requests, power-off and the automatic stop time."""
import asyncio
import datetime as dt
import os
import re

STARTED_AT = dt.datetime.now(dt.timezone.utc)

HELP_TEXT = (
    "🤖 Commands (type them here, in this group)\n\n"
    "📊 Status\n!status · is it alive, busy, paused, how many tasks done\n\n"
    "📜 Logs\n!trail · last 25 actions\n!log · last 25 log lines (keys hidden)\n"
    "!perms · every permission asked + your answer (!perms live / !perms test)\n\n"
    "🎛 Control\n!pause · !resume · !stop (kill the current task)\n"
    "!allow N / !block N (or reply allow / block to a 🔐 request)\n\n"
    "🧪 Tests (nothing is sent to anyone except /test_agent, 0 marks)\n"
    "!tests · menu: pick which tests to run\n"
    "!livetest · ask the bot for a practice task and solve it\n"
    "!grouptest · one test post in your P2 group tagging your teammates\n"
    "!selftest · real /test_agent + live checks\n!permtest · permission tests only\n"
    "!scenariotest · 16 classic scenarios\n!hardtest · 17 hard P2 scenarios\n"
    "!alltests (or !fulltest) · everything\n!testtrail · the steps of the last test run\n\n"
    "🖥 Server\n!autostop · when it powers off by itself\n!shutdown · power the server off")

PERM_RE = re.compile(r"ASK OWNER|OWNER (ALLOWED|BLOCKED|ANSWERED)|BLOCKED|SENT OTHER|GITHUB|NO ANSWER")


def stale(event) -> bool:
    """An owner message sent before this run started (Telegram may replay old ones)."""
    d = getattr(event.message, "date", None)
    return bool(d) and d < STARTED_AT - dt.timedelta(seconds=5)


def _tail(path: str, n: int) -> list:
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read().splitlines()[-n:] or ["(empty)"]
    except OSError:
        return ["(empty)"]


def _hide_secrets(text: str) -> str:
    for s in SECRET_VALUES:
        if s:
            text = text.replace(s, "[hidden]")
    return re.sub(r"(sk-|gsk_|AIza|nvapi-|ghp_|github_pat_)[A-Za-z0-9_\-]{6,}", r"\1[hidden]", text)


async def on_owner_command(event):
    if stale(event):
        log.info("owner command from before startup ignored: %s", (event.raw_text or "")[:40])
        return
    cmd = (event.raw_text or "").strip().lower()
    m = re.match(r"^!(allow|block)\s*#?(\d+)?$", cmd)
    if m:
        n = answer_approval(int(m.group(2)) if m.group(2) else None, m.group(1) == "allow",
                            event.message.reply_to_msg_id)
        await event.reply(f"{'✅ allowed' if m.group(1) == 'allow' else '🚫 blocked'} #{n}" if n
                          else "Nothing is waiting for permission.")
        return
    if cmd == "!stop":
        job = state.get("job")
        if job and not job.done():
            job.cancel()
            await event.reply("⛔ Stopping the current task now.")
        else:
            await event.reply("No task is running.")
        trail("OWNER", "!stop")
        return
    if cmd == "!shutdown":
        state["shutdown_asked"] = dt.datetime.now()
        await event.reply("⚠️ This powers OFF the server. The agent stops until you start the server again.\n\n"
                          "Send  !shutdown confirm  within 2 minutes to do it.")
        return
    if cmd == "!shutdown confirm":
        asked = state.get("shutdown_asked")
        if not asked or (dt.datetime.now() - asked).total_seconds() > 120:
            await event.reply("Send !shutdown first, then !shutdown confirm within 2 minutes.")
            return
        await power_off("you asked (!shutdown)")
        return
    if cmd == "!autostop":
        await event.reply(f"⏹ Server powers off by itself at: {STOP_AT_RAW or 'never'} (IST)")
        return
    if cmd == "!livetest":
        trail("OWNER", "!livetest: asking the bot for a practice task")
        await _send(bot_entity, "/test_agent")
        await event.reply("🧪 Sent /test_agent to the bot. Watch it work, then type !trail.")
        return
    if cmd == "!grouptest":
        await event.reply("🧪 Posting one test message in your P2 group that tags your 2 teammates…")
        await group_test()
        return
    if cmd in ("!perms", "!perms live", "!perms test"):
        lines = []
        if os.path.exists(TRAIL):
            with open(TRAIL, encoding="utf-8", errors="replace") as f:
                lines = [l for l in f.read().splitlines() if PERM_RE.search(l)]
        is_test = lambda l: "🧪" in l or "TEST" in l  # noqa: E731
        if cmd.endswith(" test"):
            lines = [l for l in lines if is_test(l)]
        elif cmd.endswith(" live"):
            lines = [l for l in lines if not is_test(l)]
        await event.reply("🔐 permission events (newest last):\n" + ("\n".join(lines[-25:])[-3900:] or "(none)"))
        return
    if cmd == "!log":
        text = _hide_secrets("\n".join(_tail(os.path.join(LOGS, "run.out"), 25)))
        await event.reply("📜 last log lines:\n" + text[-3800:])
        return
    if cmd in ("!tests", "!selftest", "!hardtest", "!scenariotest", "!alltests", "!fulltest", "!permtest", "!testtrail"):
        if "run_test_command" in globals():
            await run_test_command(cmd, event)
        else:
            await event.reply("Test commands are not installed (part 10).")
        return
    if cmd == "!help":
        await event.reply(HELP_TEXT)
        return
    if cmd == "!trail":
        await event.reply("🤖 last actions:\n" + "\n".join(l[11:] if len(l) > 11 else l
                                                           for l in _tail(TRAIL, 25))[-3800:])
        return
    if cmd == "!pause":
        state["paused"] = True
    elif cmd == "!resume":
        state["paused"] = False
    elif cmd != "!status":
        return
    trail("OWNER", cmd)
    await event.reply(f"🤖 alive · paused={state['paused']} · busy={state['busy']} ({state['current']}) · "
                      f"queued={inbox.qsize()} · tasks done={state['done']} · model={MODEL}")


async def on_owner_reply(event):
    """Any owner message; only acts on a REPLY to a permission request or question."""
    if stale(event):
        return
    rid = event.message.reply_to_msg_id
    text = (event.raw_text or "").strip()
    if not rid or not text or text.startswith("!"):
        return
    n = _find_request(None, rid)
    item = approvals.get(n) if n else None
    if not item:
        return
    if item["kind"] == "choice":
        if answer_choice(n, text):
            await event.reply(f"👍 #{n}: answer sent to the agent")
        return
    word = text.lower().strip(".!")
    if word in ("allow", "yes", "ok", "block", "no", "deny", "stop"):
        allow = word in ("allow", "yes", "ok")
        if answer_approval(n, allow):
            await event.reply(f"{'✅ allowed' if allow else '🚫 blocked'} #{n}")


async def power_off(why: str):
    trail("POWER OFF", why)
    state["paused"] = True
    job = state.get("job")
    if job and not job.done():
        job.cancel()
    try:
        await client.send_message(status_entity, f"⏹ Powering off the server now: {why}.")
    except Exception:
        log.exception("could not notify owner")
    await asyncio.sleep(3)
    proc = await asyncio.create_subprocess_exec("sudo", "-n", "systemctl", "poweroff")
    await proc.wait()


async def auto_stop():
    """Power off at STOP_AT (India time), with a heads-up one hour before."""
    if not STOP_AT_RAW:
        return
    ist = dt.timezone(dt.timedelta(hours=5, minutes=30))
    try:
        when = dt.datetime.strptime(STOP_AT_RAW, "%Y-%m-%d %H:%M").replace(tzinfo=ist)
    except ValueError:
        log.error("bad STOP_AT %r (want YYYY-MM-DD HH:MM)", STOP_AT_RAW)
        return
    warn = when - dt.timedelta(hours=1)
    now = dt.datetime.now(ist)
    if now >= when:                     # started again after the stop time = the owner wants it on
        log.info("STOP_AT %s already passed; auto-stop skipped", STOP_AT_RAW)
        return
    if now < warn:
        await asyncio.sleep((warn - now).total_seconds())
        try:
            await client.send_message(status_entity,
                                      f"⏹ Heads-up: the server powers off in 1 hour ({STOP_AT_RAW} IST).")
        except Exception:
            log.exception("could not notify owner")
    now = dt.datetime.now(ist)
    if now < when:
        await asyncio.sleep((when - now).total_seconds())
    while state["busy"] and dt.datetime.now(ist) < when + dt.timedelta(minutes=30):
        await asyncio.sleep(30)
    await power_off(f"scheduled stop time {STOP_AT_RAW} IST reached")
