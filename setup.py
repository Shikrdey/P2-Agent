"""One-time Telegram login. Run it yourself in a real terminal:  python setup.py

You type every code yourself. Nothing secret is printed.
"""
import asyncio
import getpass
import os

from dotenv import dotenv_values
from telethon import TelegramClient, utils

ROOT = os.path.dirname(os.path.abspath(__file__))
ENV = os.path.join(ROOT, ".env")
IGNORE = [".env", "secrets/", "logs/", "workspace/", "*.session"]


def save_env(key: str, value: str):
    with open(ENV, encoding="utf-8") as f:
        lines = [l for l in f.read().splitlines() if not l.startswith(key + "=")] + [f"{key}={value}"]
    with open(ENV, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    os.chmod(ENV, 0o600)


def read_env() -> dict:
    """Values from .env; 'KEY=   # help text' counts as empty."""
    vals = {k: (v or "").strip() for k, v in dotenv_values(ENV).items()}
    return {k: "" if v.startswith("#") else v for k, v in vals.items()}


def fix_gitignore():
    path = os.path.join(ROOT, ".gitignore")
    have = open(path, encoding="utf-8").read().splitlines() if os.path.exists(path) else []
    missing = [l for l in IGNORE if l not in have]
    if missing:
        with open(path, "a", encoding="utf-8") as f:
            f.write("\n" + "\n".join(missing) + "\n")


async def pick_group(client, env: dict):
    print("\nThe agent may read and post ONLY in this group (plus the bot and your status group). "
          "It never touches any other group.")
    if env.get("P2_GROUP"):
        print(f"P2 group: {env['P2_GROUP']}")
        return
    groups = [d async for d in client.iter_dialogs(limit=300) if d.is_group]
    for d in groups:
        print("  -", d.name)
    while True:
        name = input("Type your P2 group's name exactly as shown above (e.g. TDS Trio 7), or press Enter to skip: ").strip()
        if not name:
            print("No P2 group: team tasks will be skipped. Add P2_GROUP=<name> to .env later.")
            return
        hit = next((d for d in groups if (d.name or "").strip().lower() == name.lower()), None)
        if hit:
            save_env("P2_GROUP", str(utils.get_peer_id(hit.entity)))
            print(f"P2 group set: {hit.name}")
            return
        print("No group with exactly that name. Try again.")


async def main():
    if not os.path.exists(ENV):
        os.close(os.open(ENV, os.O_CREAT | os.O_WRONLY, 0o600))
    fix_gitignore()
    env = read_env()
    if not env.get("TG_API_ID") or not env.get("TG_API_HASH"):
        print("Get these from https://my.telegram.org -> API development tools")
    if not env.get("TG_API_ID"):
        env["TG_API_ID"] = input("TG_API_ID (a number): ").strip()
        save_env("TG_API_ID", env["TG_API_ID"])
    if not env.get("TG_API_HASH"):
        env["TG_API_HASH"] = getpass.getpass("TG_API_HASH (typing is hidden): ").strip()
        save_env("TG_API_HASH", env["TG_API_HASH"])
    os.makedirs(os.path.join(ROOT, "secrets"), mode=0o700, exist_ok=True)
    client = TelegramClient(os.path.join(ROOT, "secrets", "tg"), int(env["TG_API_ID"]), env["TG_API_HASH"])
    await client.connect()
    try:
        if await client.is_user_authorized():
            print("Already logged in: skipping the login.")
        else:
            if not env.get("TG_PHONE"):
                env["TG_PHONE"] = input("Your phone number with country code (+91...): ").strip()
                save_env("TG_PHONE", env["TG_PHONE"])
            await client.start(phone=env["TG_PHONE"])
        me = await client.get_me()
        print(f"Logged in as @{me.username or me.first_name}. Session saved in secrets/.")
        for f in os.listdir(os.path.join(ROOT, "secrets")):
            os.chmod(os.path.join(ROOT, "secrets", f), 0o600)
        bot = (env.get("BOT_USERNAME") or "tdsiitmbot").lstrip("@")
        input(f"Open Telegram, press START in @{bot}, then press Enter here: ")
        try:
            await client.get_entity(bot)
            print(f"Bot found: @{bot}")
        except Exception as e:
            print(f"Could not find @{bot} ({type(e).__name__}). Check BOT_USERNAME in .env.")
        await pick_group(client, env)
        print("\nNow run: python agent.py   (only ONE copy may run at a time)")
    finally:
        await client.disconnect()


if __name__ == "__main__":
    asyncio.run(main())
