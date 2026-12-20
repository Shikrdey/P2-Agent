"""Part 6: never miss, repeat or replay a bot message across restarts; P2-group listener; follow-up loop."""
import asyncio
import datetime as dt
import json
import os
import time

if E("AGENT_TEST") == "1":
    import tempfile
    MARK_FILE = os.path.join(tempfile.gettempdir(), f"tg-agent-test-mark-{os.getpid()}.json")
else:
    MARK_FILE = os.path.join(LOGS, "last_bot_msg.json")
# group message ids are another sequence, so they get their own mark
GROUP_MARK_FILE = os.path.join(LOGS, "last_group_bot_msg.json") if E("AGENT_TEST") != "1" \
    else MARK_FILE.replace(".json", "-group.json")
CATCHUP_MAX_AGE = dt.timedelta(hours=float(E("CATCHUP_HOURS", "6") or 6))
SWEEP_EVERY = int(E("SWEEP_SECONDS", "120") or 120)
seen_keys: set = set()          # (msg id, edit timestamp or None) already queued
seen_ids: set = set()           # msg ids already queued
caught_up_ids: set = set()      # queued by a sweep = arrived while nobody was listening
group_seen: set = set()


def _read_mark(path: str):
    try:
        with open(path, encoding="utf-8") as f:
            return int(json.load(f)["last_bot_msg_id"])
    except Exception:
        return None


def _write_mark(path: str, msg_id: int):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"last_bot_msg_id": int(msg_id), "saved": dt.datetime.now().isoformat(timespec="seconds")}, f)
    os.replace(tmp, path)


def load_mark():
    return _read_mark(MARK_FILE)


def save_mark(msg_id: int):
    """Never moves backwards."""
    cur = load_mark()
    if cur is not None and msg_id <= cur:
        return
    _write_mark(MARK_FILE, msg_id)


def load_group_mark():
    return _read_mark(GROUP_MARK_FILE)


def save_group_mark(msg_id: int):
    """Never moves backwards."""
    cur = load_group_mark()
    if cur is not None and msg_id <= cur:
        return
    _write_mark(GROUP_MARK_FILE, msg_id)


def accept(msg):
    """None = queue this message; otherwise a short reason to skip it."""
    edited = getattr(msg, "edit_date", None)
    key = (msg.id, edited.timestamp() if edited else None)
    if key in seen_keys:
        return "already queued"
    if not edited:                              # an EDIT of an old question is always news
        if msg.id in seen_ids:
            return "already queued"
        mark = load_mark()
        if mark is not None and msg.id <= mark:
            return "already handled"
    when = edited or msg.date
    if when and dt.datetime.now(dt.timezone.utc) - when > CATCHUP_MAX_AGE:
        return f"older than {CATCHUP_MAX_AGE}"
    seen_keys.add(key)
    seen_ids.add(msg.id)
    return None


async def sweep(reason: str) -> int:
    """Queue bot messages the live listener missed; returns how many."""
    msgs = await client.get_messages(bot_entity, limit=int(E("SWEEP_LIMIT", "15") or 15))
    msgs = [m for m in (msgs or []) if m is not None]
    if load_mark() is None:                     # very first run: start from now, replay nothing
        save_mark(max((m.id for m in msgs), default=0))
        log.info("catch-up: first run, starting after message %s", load_mark())
        return 0
    found = []
    for m in sorted(msgs, key=lambda x: x.id):
        if not from_bot(m) or accept(m):
            continue
        late = m.date and dt.datetime.now(dt.timezone.utc) - m.date > dt.timedelta(seconds=20)
        if late or reason == "startup":
            caught_up_ids.add(m.id)
        found.append(m)
        log.info("catch-up (%s): bot message %s: %s", reason, m.id, (m.text or "[media]")[:120])
        trail("CATCH-UP", f"({reason}) " + (m.text or "[attachment]"))
        await inbox.put(m)
    if found:
        try:
            await client.send_message(status_entity, f"🔁 Caught up {len(found)} bot message(s) that arrived "
                                                     f"while I was not listening ({reason}). Handling now.")
        except Exception:
            log.exception("could not notify owner")
    return len(found)


async def sweep_group(reason: str) -> int:
    """The same for the bot's posts in the P2 group."""
    if group_entity is None:
        return 0
    msgs = await client.get_messages(group_entity, limit=int(E("SWEEP_LIMIT", "15") or 15))
    msgs = [m for m in (msgs or []) if m is not None]
    mark = load_group_mark()
    if mark is None:
        save_group_mark(max((m.id for m in msgs), default=0))
        return 0
    n = 0
    for m in sorted(msgs, key=lambda x: x.id):
        if not from_bot(m) or m.id <= mark or (m.id, None) in group_seen:
            continue
        if m.date and dt.datetime.now(dt.timezone.utc) - m.date > CATCHUP_MAX_AGE:
            continue
        group_seen.add((m.id, None))
        caught_up_ids.add(("g", m.id))
        log.info("catch-up (%s): bot post %s in the P2 group: %s", reason, m.id, (m.text or "[media]")[:120])
        trail("CATCH-UP", f"({reason}) (group) " + (m.text or "[attachment]"))
        await inbox.put(m)
        n += 1
    if n:
        try:
            await client.send_message(status_entity, f"🔁 Caught up {n} bot post(s) in your P2 group that arrived "
                                                     f"while I was not listening ({reason}). Handling now.")
        except Exception:
            log.exception("could not notify owner")
    return n


async def sweeper():
    while True:
        await asyncio.sleep(SWEEP_EVERY)
        try:
            await sweep("periodic check")
            await sweep_group("periodic check")
        except Exception as e:
            log.warning("catch-up sweep failed: %r", e)


async def on_group_message(event):
    """NEW and EDITED messages in the P2 group. Only the real bot's new posts start a task."""
    msg = event.message
    if msg.sender_id == me.id:
        return
    edited = getattr(msg, "edit_date", None)
    if from_bot(msg) and not edited:
        key = (msg.id, None)
        mark = load_group_mark()
        if key not in group_seen and (mark is None or msg.id > mark):
            group_seen.add(key)
            trail("BOT SAYS", "(group) " + (msg.text or "[attachment]"))
            await inbox.put(msg)
    elif not edited:
        group_inbox.put_nowait(msg)
        trail("GROUP SAYS", (msg.text or "[attachment]")[:300])
    for f in list(followups):           # somebody posted: check waiting team tasks, at most once a minute each
        if time.time() - f.get("last_run", 0) > 60:
            _queue_followup(f, "new message in the P2 group")


GROUPTEST_FLAG = os.path.join(LOGS, "grouptest.flag")


async def group_test():
    """Live check of the group path: ONE test post tagging teammates, and a report of every chat it was sent to."""
    if group_entity is None:
        await client.send_message(status_entity, "🧪 Group test: no P2 group configured.")
        return
    targets = []
    real_send = client.send_message

    async def spy(entity, *a, **kw):
        targets.append(entity if isinstance(entity, str) else utils.get_display_name(entity))
        return await real_send(entity, *a, **kw)

    mates = await teammates()
    client.send_message = spy
    try:
        r = await t_send_to_group.handler({"text": "🧪 Test of my P2 agent: checking that tagging works for team "
                                                   "tasks like Agent Relay. No action needed, sorry for the ping!",
                                           "mention_teammates": True})
    finally:
        client.send_message = real_send
    names = ", ".join(utils.get_display_name(p) for p in mates) or "none found"
    trail("GROUP TEST", f"targets={targets} tagged={names}")
    await client.send_message(status_entity, f"🧪 Group test done\n• posted in: {', '.join(targets) or 'nothing'}\n"
                                             f"• tagged: {names}\n• result: {r['content'][0]['text']}\n"
                                             "• no other chat was messaged by the test")


async def followup_loop():
    while True:
        await asyncio.sleep(30)
        if os.path.exists(GROUPTEST_FLAG):
            os.remove(GROUPTEST_FLAG)
            try:
                await group_test()
            except Exception as e:
                log.exception("group test failed")
                try:
                    await client.send_message(status_entity, f"🧪 Group test failed: {e!r}")
                except Exception:
                    log.exception("could not notify owner")
        try:
            await gh_cleanup()
        except Exception:
            log.exception("GitHub clean-up failed")
        try:
            expired = [f for f in followups if time.time() > f["until"]]
            for f in expired:
                followups.remove(f)
                trail("FOLLOW-UP", f"expired: {f['note'][:120]}")
            if expired:
                _save_followups()
            for f in expired:
                await client.send_message(status_entity,
                                          f"⌛ Deadline passed for a task I was waiting on:\n{f['note'][:500]}")
            for f in list(followups):
                if time.time() >= f["due"]:
                    _queue_followup(f, f"scheduled check (every {f['every']} min)")
        except Exception:
            log.exception("follow-up loop failed")
