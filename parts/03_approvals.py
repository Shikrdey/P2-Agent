"""Part 3: asking the owner Allow/Block or a question in the status group."""
import asyncio

approvals: dict[int, dict] = {}       # n -> {"future", "msg_id", "poll_id", "what", "kind"}
_approval_seq = [0]
ALLOW_OPT, BLOCK_OPT, SKIP_OPT = "✅ Allow", "🚫 Block", "⏭ Skip / no"


async def _post_poll(question: str, options: list[str], reply_to):
    import random
    from telethon.tl.types import InputMediaPoll, Poll, PollAnswer, TextWithEntities
    poll = Poll(id=random.getrandbits(62), question=TextWithEntities(question[:255], []), hash=0,
                answers=[PollAnswer(TextWithEntities(o[:100], []), bytes([i])) for i, o in enumerate(options)])
    return await client.send_message(status_entity, file=InputMediaPoll(poll=poll), reply_to=reply_to)


async def _watch_poll(n: int, poll_id: int, options: list[str]):
    while n in approvals and not approvals[n]["future"].done():
        await asyncio.sleep(2)
        try:
            m = await client.get_messages(status_entity, ids=poll_id)
            results = getattr(getattr(getattr(m, "media", None), "results", None), "results", None) or []
        except Exception:
            continue
        for r in results:
            if getattr(r, "chosen", False) or getattr(r, "voters", 0):
                choice = options[r.option[0]]
                item = approvals.get(n)
                if item and not item["future"].done():
                    if item["kind"] == "approve":
                        answer_approval(n, choice == ALLOW_OPT)
                    else:
                        answer_choice(n, choice)
                    await client.send_message(status_entity, f"👍 #{n}: {choice}", reply_to=poll_id)
                return


async def _open_request(kind: str, header: str, body: str, options: list[str], timeout: int):
    _approval_seq[0] += 1
    n = _approval_seq[0]
    fut = asyncio.get_running_loop().create_future()
    if kind == "approve":
        hint = "Tap an option in the poll below, or reply to this message with allow / block."
    else:
        hint = "Tap an option in the poll below, or REPLY to this message with your answer (e.g. a URL)."
    text = (f"🔐 {header} #{n} · task {state['current'] or '-'}\n\n{body}\n\n{hint}\n"
            f"No answer in {max(1, timeout // 60)} min = {'blocked' if kind == 'approve' else 'skipped'}.")
    m = await client.send_message(status_entity, text, link_preview=False)
    approvals[n] = {"future": fut, "msg_id": m.id, "poll_id": None, "what": body, "kind": kind}
    try:
        pm = await _post_poll(f"#{n} {body.splitlines()[0]}"[:250], options, m.id)
        approvals[n]["poll_id"] = pm.id
        asyncio.ensure_future(_watch_poll(n, pm.id, options))
    except Exception as e:
        log.warning("poll failed (%s); text replies still work", e)
    return n, fut, m


async def ask_owner(what: str, timeout=None) -> bool:
    """Allow/Block question. True only if the owner allowed it in time."""
    timeout = timeout or APPROVAL_TIMEOUT
    n, fut, m = await _open_request("approve", "Permission", what, [ALLOW_OPT, BLOCK_OPT], timeout)
    trail("ASK OWNER", f"#{n} {what}")
    try:
        allowed = await asyncio.wait_for(asyncio.shield(fut), timeout)
    except asyncio.TimeoutError:
        allowed = False
        trail("NO ANSWER", f"#{n} blocked after {timeout // 60} min")
        await client.send_message(status_entity, f"⌛ #{n} no answer, so it was blocked.", reply_to=m.id)
    finally:
        approvals.pop(n, None)
    return allowed


async def owner_choice(question: str, options: list[str], timeout=None) -> str:
    """A question with options. Returns the option text, the owner's typed reply, or 'NO ANSWER'."""
    timeout = timeout or APPROVAL_TIMEOUT
    opts = [o[:100] for o in options if o][:9] + [SKIP_OPT]
    n, fut, m = await _open_request("choice", "Question", question, opts, timeout)
    trail("ASK OWNER", f"#{n} {question}")
    try:
        ans = await asyncio.wait_for(asyncio.shield(fut), timeout)
        if not isinstance(ans, str):        # the task was stopped while the question was open
            ans = "NO ANSWER"
    except asyncio.TimeoutError:
        ans = "NO ANSWER"
        trail("NO ANSWER", f"#{n} after {timeout // 60} min")
        await client.send_message(status_entity, f"⌛ #{n} no answer, so it was skipped.", reply_to=m.id)
    finally:
        approvals.pop(n, None)
    return ans


def _find_request(n, reply_to_id):
    if n is None and reply_to_id is not None:
        n = next((k for k, v in approvals.items() if reply_to_id in (v["msg_id"], v.get("poll_id"))), None)
    return n


def answer_approval(n, allow: bool, reply_to_id=None):
    n = _find_request(n, reply_to_id)
    if n is None:
        pend = [k for k, v in approvals.items() if v["kind"] == "approve"]
        n = max(pend) if pend else None
    item = approvals.get(n)
    if not item or item["future"].done() or item["kind"] != "approve":
        return None
    item["future"].set_result(allow)
    trail("OWNER ALLOWED" if allow else "OWNER BLOCKED", f"#{n} {item['what']}")
    return n


def answer_choice(n, text: str, reply_to_id=None):
    n = _find_request(n, reply_to_id)
    item = approvals.get(n)
    if not item or item["future"].done() or item["kind"] != "choice":
        return None
    item["future"].set_result(text)
    trail("OWNER ANSWERED", f"#{n} {text}")
    return n
