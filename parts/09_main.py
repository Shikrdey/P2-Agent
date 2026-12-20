"""Part 9: startup. Log in, find the bot and the P2 group, create the status group, listen, catch up."""
import asyncio
import os
import sys


def save_env(key, value):
    """Replace or add one KEY=value line in .env, keep the other lines."""
    path = os.path.join(ROOT, ".env")
    with open(path, encoding="utf-8") as f:
        lines = [l for l in f.read().splitlines() if not l.startswith(key + "=")] + [f"{key}={value}"]
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    os.chmod(path, 0o600)


async def get_status_chat():
    """Private group (only the owner in it) for status posts and !commands."""
    if STATUS_CHAT_RAW:
        try:
            return await client.get_entity(int(STATUS_CHAT_RAW))
        except Exception as e:
            log.warning("status chat %s not found (%s); creating a new one", STATUS_CHAT_RAW, e)
    res = await client(CreateChannelRequest(
        title=STATUS_TITLE, about="Private status room for my TDS P2 agent. Commands: !status !pause !resume",
        megagroup=True))
    chat = res.chats[0]
    save_env("STATUS_CHAT", str(utils.get_peer_id(chat)))
    log.info("created status group %s", STATUS_TITLE)
    return chat


async def main():
    global bot_entity, group_entity, status_entity, me
    await client.connect()
    if not await client.is_user_authorized():
        sys.exit("Not logged in. Run `python setup.py` first.")
    me = await client.get_me()
    bot_entity = await client.get_entity(BOT_USERNAME)
    if P2_GROUP_RAW:
        if P2_GROUP_RAW.lstrip("-").isdigit() or P2_GROUP_RAW.startswith("@"):
            group_entity = await client.get_entity(
                int(P2_GROUP_RAW) if P2_GROUP_RAW.lstrip("-").isdigit() else P2_GROUP_RAW)
        else:                           # exact title only, never a partial match
            async for d in client.iter_dialogs(limit=300):
                if d.is_group and d.name and d.name.strip().lower() == P2_GROUP_RAW.lower():
                    group_entity = d.entity
                    break
            if group_entity:
                save_env("P2_GROUP", str(utils.get_peer_id(group_entity)))
            else:
                log.warning("P2 group %r not found among your chats", P2_GROUP_RAW)
    status_entity = await get_status_chat()
    client.add_event_handler(on_message, events.NewMessage(chats=[bot_entity]))     # tasks: bot DM only
    client.add_event_handler(on_message, events.MessageEdited(chats=[bot_entity]))
    if group_entity:
        client.add_event_handler(on_group_message, events.NewMessage(chats=[group_entity]))
        client.add_event_handler(on_group_message, events.MessageEdited(chats=[group_entity]))
    _load_followups()
    background = [asyncio.create_task(followup_loop())]     # keep references: asyncio drops unreferenced tasks
    client.add_event_handler(on_owner_command, events.NewMessage(chats=[status_entity], outgoing=True, pattern=r"^!"))
    client.add_event_handler(on_owner_reply, events.NewMessage(chats=[status_entity], outgoing=True))
    log.info("github: %s", (await gh_login()) or "not connected")
    log.info("agent up as @%s · bot=@%s · group=%s · model=%s · sandbox=%s", me.username, BOT_USERNAME,
             getattr(group_entity, "title", None), MODEL, SANDBOX)
    trail("STARTED", f"listening to @{BOT_USERNAME} only; group={getattr(group_entity, 'title', None)}")
    await client.send_message(status_entity,
                              f"🤖 Agent started · model {MODEL} · group: {getattr(group_entity, 'title', 'not set')}")
    background.append(asyncio.create_task(worker()))
    background.append(asyncio.create_task(auto_stop()))
    try:
        n = await sweep("startup")
        n += await sweep_group("startup")
        await client.catch_up()         # Telegram's own replay; duplicates are filtered by accept()
        log.info("catch-up: startup found %d missed bot message(s); mark=%s", n, load_mark())
    except Exception as e:
        log.warning("startup catch-up failed: %r", e)
    background.append(asyncio.create_task(sweeper()))
    await client.run_until_disconnected()


if __name__ == "__main__":
    asyncio.run(main())
