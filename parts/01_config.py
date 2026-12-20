"""Part 1: settings, logging, secrets list, Telegram client, shared state."""
import asyncio
import datetime as dt
import json
import logging
import os
import re
import sys
import time
import traceback

from dotenv import load_dotenv
from telethon import TelegramClient, events, utils
from telethon.tl.custom import Message
from telethon.tl.functions.channels import CreateChannelRequest

# ---------------------------------------------------------------- paths and .env
ROOT = os.path.dirname(os.path.abspath(__file__))
load_dotenv(os.path.join(ROOT, ".env"))
SECRETS = os.path.join(ROOT, "secrets")
ENV_FILE = os.path.join(ROOT, ".env")
WORK = os.path.join(ROOT, "workspace")
LOGS = os.path.join(ROOT, "logs")
os.makedirs(SECRETS, mode=0o700, exist_ok=True)
os.makedirs(WORK, exist_ok=True)
os.makedirs(os.path.join(LOGS, "tasks"), exist_ok=True)

# ---------------------------------------------------------------- which LLM
E = os.environ.get
LLM_CHAIN_NAMES = [x.strip().lower() for x in (E("LLM_CHAIN") or "").split(",") if x.strip()]
USE_SDK = bool(LLM_CHAIN_NAMES) and LLM_CHAIN_NAMES[0] in ("claude-sdk", "claude")
if USE_SDK:
    from claude_agent_sdk import (AssistantMessage, ClaudeAgentOptions, ClaudeSDKClient, HookMatcher,
                                  ResultMessage, TextBlock, ToolUseBlock, create_sdk_mcp_server, tool)
else:
    from kit.compat import tool
from kit.llm import LLMChain, run_tool_loop, basic_tools, is_provider_error, AllProvidersFailed, p2_nudge

# private copy: used to build the LLM chain after the keys leave os.environ
LLM_ENV = {k: v for k, v in os.environ.items()
           if k.startswith("LLM_") or k.endswith(("_API_KEY", "_MODEL", "_BASE_URL"))}

# ---------------------------------------------------------------- settings
BOT_USERNAME = E("BOT_USERNAME", "tdsiitmbot").lstrip("@")
P2_GROUP_RAW = E("P2_GROUP", "").strip()
STATUS_CHAT_RAW = E("STATUS_CHAT", "").strip()
STATUS_TITLE = "🤖 TDS P2 Agent"
MODEL = E("CLAUDE_MODEL", "claude-sonnet-5-5") if USE_SDK else (E("LLM_CHAIN") or "auto")
FALLBACK_MODEL = E("FALLBACK_MODEL") or None
MAX_TURNS = int(E("MAX_TURNS", "80"))
TASK_TIMEOUT = int(E("TASK_TIMEOUT_MIN", "25")) * 60
APPROVAL_TIMEOUT = int(E("APPROVAL_TIMEOUT_MIN", "10")) * 60
SANDBOX = E("SANDBOX", "1") == "1"
STOP_AT_RAW = E("STOP_AT", "").strip()

# ---------------------------------------------------------------- logging
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                    handlers=[logging.StreamHandler(sys.stdout)])
logging.getLogger("telethon").setLevel(logging.WARNING)
log = logging.getLogger("agent")
TRAIL = os.path.join(LOGS, "trail.log")


def trail(kind: str, text: str = ""):
    """One line per action in logs/trail.log."""
    line = " ".join(str(text).split())
    if len(line) > 220:
        line = line[:217] + "..."
    with open(TRAIL, "a", encoding="utf-8") as f:
        f.write(f"{dt.datetime.now():%Y-%m-%d %H:%M:%S}  {kind:<12} {line}\n")


# ---------------------------------------------------------------- secrets
GITHUB_TOKEN = E("GITHUB_TOKEN", "").strip()
SECRET_VALUES = [v for v in (E(k, "") for k in (
    "TG_API_HASH", "CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_API_KEY", "GEMINI_API_KEY", "OPENROUTER_API_KEY",
    "GROQ_API_KEY", "NVIDIA_API_KEY", "DEEPSEEK_API_KEY", "OPENAI_API_KEY", "CUSTOM_API_KEY", "GITHUB_TOKEN"))
    if v and len(v) > 8]
BLOCKED_PATTERNS = [   # any match in a tool input = denied outright
    re.escape(SECRETS), r"\bsecrets/", r"\.session\b", re.escape(ENV_FILE), r"(^|[\s/'\"])\.env\b",
    r"\bprintenv\b", r"(^|[\s;|&(])env(\s|$|;|\|)", r"/proc/[^\s]*/environ", r"\bset\s*\|",
    r"OAUTH_TOKEN", r"_API_KEY", r"TG_API_HASH", r"\.claude/\.credentials", r"\.credentials\.json",
    r"\bgh\s+auth\b", r"hosts\.yml", r"\.git-credentials", r"\.netrc\b", r"GH_TOKEN|GITHUB_TOKEN",
    r"git\s+credential", r"/mnt/[a-z]/",
]
CREDENTIAL_PATHS = [os.path.expanduser(p) for p in (
    "~/.claude", "~/.claude.json", "~/.ssh", "~/.config/gh", "~/.git-credentials", "~/.netrc", "~/.npmrc",
    "~/.pypirc", "~/.aws", "~/.docker", "~/.config/gcloud", "~/.kube", "~/.gnupg", "~/.azure")] + ["/mnt"]
PROTECTED = [os.path.realpath(p) for p in [SECRETS, ENV_FILE] + CREDENTIAL_PATHS]


def touches_protected(path) -> bool:
    """True if the path (symlinks followed) is a protected file/folder or inside one."""
    if not isinstance(path, str) or not path:
        return False
    try:
        real = os.path.realpath(os.path.expanduser(path))
    except Exception:
        return True
    return any(real == p or real.startswith(p + os.sep) for p in PROTECTED)


def leaks_secret(text: str) -> bool:
    return any(s in text for s in SECRET_VALUES)


def ok(text: str) -> dict:
    return {"content": [{"type": "text", "text": text}]}


# ---------------------------------------------------------------- Telegram client
if E("AGENT_TEST") == "1":          # tests never open the real login
    from telethon.sessions import MemorySession
    client = TelegramClient(MemorySession(), int(E("TG_API_ID", "") or 1), E("TG_API_HASH", "") or "x")
else:
    client = TelegramClient(os.path.join(SECRETS, "tg"), int(E("TG_API_ID", "0") or 0), E("TG_API_HASH", ""))

# A shell started by the LLM must never see the secrets.
for _k in ("TG_API_ID", "TG_API_HASH", "TG_PHONE", "GITHUB_TOKEN", "GH_TOKEN"):
    os.environ.pop(_k, None)
for _k in list(os.environ):
    if _k.startswith("CLAUDE_CODE_MESSAGING_") or (not USE_SDK and _k.endswith("_API_KEY")):
        os.environ.pop(_k, None)

# ---------------------------------------------------------------- shared state
bot_entity = None
group_entity = None
status_entity = "me"
me = None
inbox: asyncio.Queue = asyncio.Queue()
state = {"paused": False, "busy": False, "current": None, "done": 0, "job": None}
current_task_dir = {"path": WORK}


def in_p2_group(msg) -> bool:
    """Is this message from the owner's P2 group? (chat_id of a supergroup is -100<id>, not <id>)"""
    if group_entity is None:
        return False
    try:
        peer = utils.get_peer_id(group_entity)
    except Exception:
        peer = None
    return msg.chat_id in (group_entity.id, peer)


async def describe(msg, task_dir=None) -> str:
    """Turn a Telegram message into text for the LLM."""
    try:
        sender = await msg.get_sender()
        username = getattr(sender, "username", None)
        who = "@" + username if username else (utils.get_display_name(sender) or str(msg.sender_id))
    except Exception:
        who = str(getattr(msg, "sender_id", "?"))
    where = "P2 group" if in_p2_group(msg) else "bot DM"
    when = msg.date.astimezone().strftime("%Y-%m-%d %H:%M:%S")
    edited = " | edited" if getattr(msg, "edit_date", None) else ""
    parts = [f"[{where} | msg_id={msg.id} | {when} | from {who}{edited}]"]
    reply_to = getattr(msg, "reply_to_msg_id", None)
    if reply_to:
        parts.append(f"(reply to msg_id={reply_to})")
    if msg.text:
        parts.append(msg.text)
    if getattr(msg, "media", None) and task_dir:
        try:
            path = await msg.download_media(file=task_dir + "/")
            if path:
                parts.append(f"[attachment saved to: {path}]")
        except Exception as e:
            parts.append(f"[attachment could not be downloaded: {e}]")
    elif getattr(msg, "media", None):
        parts.append("[has attachment]")
    buttons = getattr(msg, "buttons", None)
    if buttons:
        rows = [" | ".join(b.text for b in row) for row in buttons]
        parts.append("[inline buttons: " + " / ".join(rows) + "]")
    return "\n".join(parts)
