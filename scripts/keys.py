"""A pop-up page for your keys and your Telegram login, so they never go through an AI chat.

    python scripts/keys.py              # opens a page in your browser (only on this computer)
    python scripts/keys.py --terminal   # no browser? the same questions in the terminal (typing is hidden)

The page has a box for each key with "where do I get this?" steps, tests every key at once (✅ / ❌), and logs you in
to Telegram (phone -> code from the Telegram app -> 2-step password if you have one). Everything is saved in .env and
secrets/ on THIS computer. What this script prints (and what an AI agent watching it can see) is only names and
✅/❌ results, never a key, code or password.

Safety: the page listens on 127.0.0.1 only, needs a one-time secret link, refuses other host names, and stops when
you press "Done" (or after an hour).
"""
import argparse
import asyncio
import getpass
import html
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

# key, label, secret?, required?, format regex, where to get it (HTML)
FIELDS = [
    ("TG_API_ID", "Telegram API id", False, True, r"\d{3,12}",
     "Open <a href='https://my.telegram.org' target=_blank>my.telegram.org</a> → log in with your phone number (the code "
     "arrives in the <b>Telegram app</b>) → <b>API development tools</b> → App title <code>p2agent</code>, short name "
     "<code>p2agent</code> → <b>Create application</b>. Copy <b>App api_id</b> (a number)."),
    ("TG_API_HASH", "Telegram API hash", True, True, r"[0-9a-f]{32}",
     "Same page as above: <b>App api_hash</b> (32 letters and digits)."),
    ("P2_GROUP", "Your P2 group's name", False, False, r"[^\n\r]{1,128}",
     "Your OWN P2 trio group, exactly as its name shows in Telegram (e.g. <code>TDS Trio 7</code>). Everyone is in a "
     "different group, so type yours. The agent reads and posts ONLY there (team tasks like Agent Relay: it shares "
     "your fragment and tags your teammates). It never touches any other group. Leave empty to skip team tasks."),
    ("GEMINI_API_KEY", "Gemini key (main LLM, free)", True, False, r"\S{20,}",
     "<a href='https://aistudio.google.com/apikey' target=_blank>aistudio.google.com</a> → sign in with Google → "
     "<b>Create API key</b> → copy it."),
    ("OPENROUTER_API_KEY", "OpenRouter key (backup, free models)", True, False, r"\S{20,}",
     "<a href='https://openrouter.ai/settings/keys' target=_blank>openrouter.ai</a> → sign in → <b>Keys</b> → "
     "<b>Create key</b> → copy it."),
    ("GROQ_API_KEY", "Groq key (backup, free)", True, False, r"\S{20,}",
     "<a href='https://console.groq.com/keys' target=_blank>console.groq.com</a> → sign in → <b>Create API key</b> → copy it."),
    ("NVIDIA_API_KEY", "NVIDIA key (optional, Nemotron)", True, False, r"\S{20,}",
     "<a href='https://build.nvidia.com' target=_blank>build.nvidia.com</a> → sign in → any model → <b>Get API key</b>."),
    ("DEEPSEEK_API_KEY", "DeepSeek key (optional, paid but cheap)", True, False, r"\S{20,}",
     "<a href='https://platform.deepseek.com/api_keys' target=_blank>platform.deepseek.com</a> → <b>API keys</b> → <b>Create</b>."),
    ("GITHUB_TOKEN", "GitHub token (optional)", True, False, r"(ghp_|github_pat_)\S{20,}",
     "Only if P2 asks for GitHub work. github.com → your photo → <b>Settings</b> → <b>Developer settings</b> → "
     "<b>Personal access tokens</b> → <b>Tokens (classic)</b> → <b>Generate new token (classic)</b> → tick "
     "<code>repo</code>, <code>workflow</code>, <code>gist</code> → expiry after P2 → <b>Generate</b> → copy it. "
     "GitHub tasks then run without asking, but only on NEW repos the agent creates (your existing repos are never "
     "changed). Repos it creates are kept for you to delete; gists are deleted 20 min after it submits."),
]
LLM_KEYS = {"GEMINI_API_KEY": "gemini", "OPENROUTER_API_KEY": "openrouter", "GROQ_API_KEY": "groq",
            "NVIDIA_API_KEY": "nvidia", "DEEPSEEK_API_KEY": "deepseek"}
CHAIN_ORDER = ["gemini", "openrouter", "groq", "nvidia", "deepseek"]


def out(line: str):
    """The only output (an AI agent may read it): names and results, never values."""
    print(line, flush=True)


# ---------------------------------------------------------------- .env

def read_env(path: str) -> dict:
    vals = {}
    if os.path.exists(path):
        for line in open(path, encoding="utf-8"):
            m = re.match(r"\s*([A-Z0-9_]+)\s*=\s*(.*?)\s*$", line)
            if m:
                v = re.sub(r"(^|\s+)#.*$", "", m.group(2)).strip().strip("'\"")
                vals[m.group(1)] = v
    return vals


def write_env(path: str, updates: dict):
    """Set KEY=value lines, keep every other line and comment, file readable only by you."""
    lines = open(path, encoding="utf-8").read().splitlines() if os.path.exists(path) else []
    done = set()
    for i, line in enumerate(lines):
        m = re.match(r"\s*([A-Z0-9_]+)\s*=\s*\S*?(\s+#.*)?$", line)
        if m and m.group(1) in updates:
            note = m.group(2) or ""                       # keep the help comment after the value
            lines[i] = f"{m.group(1)}={updates[m.group(1)]}" + (("  " + note.strip()) if note else "")
            done.add(m.group(1))
    lines += [f"{k}={v}" for k, v in updates.items() if k not in done]
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    os.chmod(path, 0o600)


def scrub(text: str, values) -> str:
    text = str(text)
    for v in values:
        if v and len(v) > 6:
            text = text.replace(v, "[hidden]")
    return re.sub(r"(sk-|gsk_|AIza|nvapi-|ghp_|github_pat_)[A-Za-z0-9_\-]{6,}", r"\1[hidden]", text)[:300]


# ---------------------------------------------------------------- key tests (replaceable in tests)

def test_llm(name: str, key: str) -> tuple:
    from kit.llm import PROVIDERS, LLMChain
    env = {"LLM_CHAIN": name, PROVIDERS[name][1]: key, "LLM_MAX_WAIT": "0", "LLM_TIMEOUT": "40"}

    async def go():
        c = LLMChain.from_env(env)
        await c.chat([{"role": "user", "content": "Reply with the word OK."}])
        return c.providers[0].model
    try:
        return True, f"works (model {asyncio.run(go())})"
    except Exception as e:
        msg = str(e)
        if "401" in msg or "403" in msg or "auth" in msg.lower() or "invalid" in msg.lower():
            return False, "key rejected: copy it again (no spaces)"
        if "429" in msg or "quota" in msg.lower() or "rate" in msg.lower():
            return True, "key accepted (busy/rate-limited right now; the other LLMs cover for it)"
        return False, scrub(msg, [key])


def test_github(token: str) -> tuple:
    req = urllib.request.Request("https://api.github.com/user", headers={
        "Authorization": f"Bearer {token}", "User-Agent": "p2-agent", "Accept": "application/vnd.github+json"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            login = json.loads(r.read()).get("login")
            scopes = r.headers.get("X-OAuth-Scopes", "")
        missing = [s for s in ("repo", "gist") if s not in scopes] if scopes else []
        return True, f"works (GitHub user {login})" + (f"; missing scopes: {', '.join(missing)}" if missing else ""), login
    except Exception as e:
        return False, "token rejected or expired: make a new one" if "401" in str(e) else scrub(e, [token]), ""


# ---------------------------------------------------------------- Telegram login (runs in its own event loop)

class TelegramLogin:
    def __init__(self, root: str, client_factory=None):
        self.root = root
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self.loop.run_forever, daemon=True).start()
        self.client = None
        self.phone = self.hash = None
        self.factory = client_factory

    def run(self, coro, timeout=90):
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(timeout)

    def _make(self):
        env = read_env(os.path.join(self.root, ".env"))
        if not env.get("TG_API_ID", "").isdigit() or not re.fullmatch(r"[0-9a-f]{32}", env.get("TG_API_HASH", "")):
            raise ValueError("save your Telegram API id and hash first (step 1)")
        os.makedirs(os.path.join(self.root, "secrets"), mode=0o700, exist_ok=True)
        if self.factory:
            return self.factory(os.path.join(self.root, "secrets", "tg"), int(env["TG_API_ID"]), env["TG_API_HASH"])
        from telethon import TelegramClient
        return TelegramClient(os.path.join(self.root, "secrets", "tg"), int(env["TG_API_ID"]), env["TG_API_HASH"])

    async def _finish(self):
        me = await self.client.get_me()
        bot = read_env(os.path.join(self.root, ".env")).get("BOT_USERNAME") or "tdsiitmbot"
        try:
            await self.client.get_entity(bot)
            bot_msg = f"bot @{bot} found ✅ (press Start in it if you haven't)"
        except Exception:
            bot_msg = f"open @{bot} in Telegram and press Start"
        await self.client.disconnect()
        self.client = None
        for f in os.listdir(os.path.join(self.root, "secrets")):
            os.chmod(os.path.join(self.root, "secrets", f), 0o600)
        who = "@" + me.username if getattr(me, "username", None) else (getattr(me, "first_name", "") or "you")
        out(f"LOGIN OK {who}")
        return {"state": "done", "msg": f"Logged in as {who} ✅ · {bot_msg}"}

    def _err(self, e) -> dict:
        n = type(e).__name__
        known = {"ApiIdInvalidError": "Telegram says the API id/hash is wrong: copy both again from my.telegram.org",
                 "PhoneNumberInvalidError": "phone number not valid: use the international form, e.g. +919876543210",
                 "PhoneCodeInvalidError": "wrong code: type the code from the Telegram app again",
                 "PhoneCodeExpiredError": "the code expired: press 'Send code' again",
                 "PasswordHashInvalidError": "wrong 2-step password: try again",
                 "FloodWaitError": f"Telegram says wait {getattr(e, 'seconds', '?')} seconds, then try again",
                 "ValueError": str(e)}
        msg = known.get(n, f"{n}: {scrub(e, [])}")
        out(f"LOGIN ERROR {n}")
        return {"state": "error", "msg": msg}

    def status(self) -> dict:
        if not os.path.exists(os.path.join(self.root, "secrets", "tg.session")):
            return {"state": "none", "msg": "not logged in yet"}
        try:
            async def go():
                c = self._make()
                await c.connect()
                okay = await c.is_user_authorized()
                me = await c.get_me() if okay else None
                await c.disconnect()
                return okay, me
            okay, me = self.run(go())
            if okay:
                who = "@" + me.username if getattr(me, "username", None) else "you"
                return {"state": "done", "msg": f"already logged in as {who} ✅"}
        except Exception as e:
            return self._err(e)
        return {"state": "none", "msg": "not logged in yet"}

    def start(self, phone: str) -> dict:
        phone = re.sub(r"[\s()-]", "", phone or "")
        if not re.fullmatch(r"\+\d{7,15}", phone):
            return {"state": "error", "msg": "type your number with + and country code, e.g. +919876543210"}

        async def go():
            if self.client is None:
                self.client = self._make()
                await self.client.connect()
            if await self.client.is_user_authorized():
                return await self._finish()
            r = await self.client.send_code_request(phone)
            self.phone, self.hash = phone, r.phone_code_hash
            out("LOGIN code sent")
            return {"state": "code", "msg": "Code sent: look in your Telegram app (chat 'Telegram'), type it below."}
        try:
            return self.run(go())
        except Exception as e:
            return self._err(e)

    def code(self, code: str) -> dict:
        code = re.sub(r"\D", "", code or "")
        if not code or not self.client:
            return {"state": "error", "msg": "press 'Send code' first, then type the code"}

        async def go():
            try:
                await self.client.sign_in(self.phone, code, phone_code_hash=self.hash)
            except Exception as e:
                if type(e).__name__ == "SessionPasswordNeededError":
                    out("LOGIN needs 2-step password")
                    return {"state": "password", "msg": "Your account has a 2-step password: type it below."}
                raise
            return await self._finish()
        try:
            return self.run(go())
        except Exception as e:
            return self._err(e)

    def password(self, pw: str) -> dict:
        if not pw or not self.client:
            return {"state": "error", "msg": "type your 2-step password"}

        async def go():
            await self.client.sign_in(password=pw)
            return await self._finish()
        try:
            return self.run(go())
        except Exception as e:
            return self._err(e)


# ---------------------------------------------------------------- the app (no HTTP here: easy to test)

class App:
    def __init__(self, root: str = ROOT, llm_test=test_llm, gh_test=test_github, tg=None):
        self.root, self.env_path = root, os.path.join(root, ".env")
        self.llm_test, self.gh_test = llm_test, gh_test
        self.tg = tg or TelegramLogin(root)
        if not os.path.exists(self.env_path):
            ex = os.path.join(root, ".env.example")
            if os.path.exists(ex):
                shutil.copy(ex, self.env_path)
            write_env(self.env_path, {})
        self.results = {}

    def state(self) -> dict:
        env = read_env(self.env_path)
        return {"set": {k: bool(env.get(k)) for k, *_ in FIELDS}, "chain": env.get("LLM_CHAIN", ""),
                "tg_id": env.get("TG_API_ID", ""), "results": self.results}

    def save(self, form: dict) -> dict:
        env = read_env(self.env_path)
        updates, errors = {}, {}
        for key, label, _secret, _req, rx, _help in FIELDS:
            v = str(form.get(key) or "").strip().strip("'\"")
            if not v:
                continue                                   # empty = keep what is saved
            if not re.fullmatch(rx, v):
                errors[key] = "doesn't look right: copy it again" + (" (32 characters, 0-9 a-f)" if key == "TG_API_HASH" else "")
                continue
            updates[key] = v
        merged = {**env, **updates}
        have = [LLM_KEYS[k] for k in LLM_KEYS if merged.get(k)]
        cur = [x.strip() for x in (merged.get("LLM_CHAIN") or "").split(",") if x.strip()]
        special = [x for x in cur if x in ("claude-sdk", "claude", "ollama", "custom", "anthropic", "openai")]
        chain = special[:1] if special[:1] == ["claude-sdk"] else []
        chain += [x for x in cur if x in have and x not in chain] + [x for x in CHAIN_ORDER if x in have and x not in cur]
        chain += [x for x in special if x not in chain]
        if chain and ",".join(chain) != merged.get("LLM_CHAIN"):
            updates["LLM_CHAIN"] = ",".join(chain)
        if updates:
            write_env(self.env_path, updates)
        out("SAVED " + (", ".join(k for k in updates if k != "LLM_CHAIN") or "nothing new")
            + (f" · LLM_CHAIN={updates['LLM_CHAIN']}" if "LLM_CHAIN" in updates else ""))
        for k in errors:
            out(f"FORMAT {k} looks wrong")
        return {"errors": errors, "state": self.state()}

    def test(self) -> dict:
        env = read_env(self.env_path)
        res = {}
        if env.get("TG_API_ID") and env.get("TG_API_HASH"):
            res["TG_API_ID"] = res["TG_API_HASH"] = (True, "format OK (fully checked when you log in below)")
        for key, name in LLM_KEYS.items():
            if env.get(key):
                ok, msg = self.llm_test(name, env[key])
                res[key] = (ok, scrub(msg, [env[key]]))
        if env.get("GITHUB_TOKEN"):
            ok, msg, login = self.gh_test(env["GITHUB_TOKEN"])
            res["GITHUB_TOKEN"] = (ok, scrub(msg, [env["GITHUB_TOKEN"]]))
            if ok and login and env.get("GITHUB_LOGIN") != login:
                write_env(self.env_path, {"GITHUB_LOGIN": login})
        self.results = {k: {"ok": v[0], "msg": v[1]} for k, v in res.items()}
        for k, (ok, _m) in res.items():
            if k != "TG_API_HASH":
                out(f"TEST {k} {'OK' if ok else 'FAILED'}")
        n_llm = sum(1 for k in LLM_KEYS if res.get(k, (False,))[0])
        if n_llm == 0:
            out("TEST no working LLM key yet")
        return {"results": self.results, "working_llms": n_llm}

    def summary(self) -> str:
        env = read_env(self.env_path)
        tg = "ok" if env.get("TG_API_ID") and env.get("TG_API_HASH") else "missing"
        llms = [LLM_KEYS[k] + ("" if self.results.get(k, {}).get("ok", True) else "(failed)") for k in LLM_KEYS if env.get(k)]
        login = "ok" if os.path.exists(os.path.join(self.root, "secrets", "tg.session")) else "missing"
        return (f"KEYS DONE · telegram api: {tg} · llms: {', '.join(llms) or 'none'} · "
                f"LLM_CHAIN={env.get('LLM_CHAIN', '')} · github: {'yes' if env.get('GITHUB_TOKEN') else 'no'} · login: {login}")


# ---------------------------------------------------------------- web page

PAGE = """<!doctype html><html><head><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1">
<title>P2 agent: your keys</title><style>
body{font:15px/1.5 system-ui,sans-serif;max-width:760px;margin:24px auto;padding:0 16px;color:#1d1d1f;background:#fafafa}
h1{font-size:22px}h2{font-size:17px;margin:28px 0 8px}.card{background:#fff;border:1px solid #ddd;border-radius:10px;padding:14px 16px;margin:10px 0}
label{font-weight:600;display:block}input{width:100%;box-sizing:border-box;padding:9px;margin:6px 0;border:1px solid #bbb;border-radius:7px;font:inherit}
details{color:#444;font-size:13.5px}summary{cursor:pointer;color:#0b57d0}button{font:inherit;padding:9px 18px;border:0;border-radius:8px;background:#0b57d0;color:#fff;cursor:pointer;margin:6px 6px 0 0}
button.grey{background:#666}.st{font-size:13.5px;margin-top:2px}.ok{color:#137333}.bad{color:#c5221f}.note{background:#fff8e1;border-color:#f0d58c}
.hide{display:none}code{background:#eee;padding:1px 4px;border-radius:4px}</style></head><body>
<h1>🔐 Your keys for the P2 agent</h1>
<div class="card note">Type your keys here, <b>not in any AI chat</b>. They are saved only on this computer (in <code>.env</code>).
Boxes that already have a saved key show “saved”. Leave them empty to keep it.</div>
<h2>1. Telegram API</h2><div id=tg></div>
<h2>2. LLM keys: at least one, best all three free ones</h2><div id=llm></div>
<details><summary>More LLMs (optional)</summary><div id=llm2></div></details>
<h2>3. GitHub (optional)</h2><div id=gh></div>
<button onclick=save()>💾 Save &amp; test keys</button><span id=saving></span>
<h2>4. Log in to Telegram</h2>
<div class=card><div>First, in the Telegram app, open <b>@tdsiitmbot</b> and press <b>Start</b>.</div>
<div id=lstatus class=st></div>
<div id=lphone><label>Your phone number (with country code)</label><input id=phone placeholder="+919876543210" autocomplete=tel>
<button onclick="tg('start',{phone:v('phone')})">📨 Send code</button></div>
<div id=lcode class=hide><label>Code from the Telegram app</label><input id=code inputmode=numeric autocomplete=one-time-code>
<button onclick="tg('code',{code:v('code')})">✅ Log in</button></div>
<div id=lpw class=hide><label>Your 2-step verification password</label><input id=pw type=password>
<button onclick="tg('password',{password:v('pw')})">✅ Log in</button></div></div>
<h2>5. Finished?</h2><div class=card>Press <b>Done</b>, then go back to your AI agent: it continues by itself.
<br><button onclick=done() class=grey>✔ Done, close this page</button> <span id=fin></span></div>
<script>
const T=__TOKEN__, F=__FIELDS__;
const v=id=>document.getElementById(id).value;
async function api(p,b){const r=await fetch('/api/'+p,{method:'POST',headers:{'X-Token':T,'Content-Type':'application/json'},body:JSON.stringify(b||{})});return r.json()}
function draw(s){for(const [k,lab,sec,req,help,box] of F){const d=document.getElementById('c_'+k);
 const res=(s.results||{})[k];d.querySelector('.st').innerHTML=(s.set[k]?'<span class=ok>saved</span> ':'')+(res?('<span class='+(res.ok?'ok':'bad')+'>'+(res.ok?'✅ ':'❌ ')+res.msg+'</span>'):'');
 d.querySelector('input').placeholder=s.set[k]?'saved (leave empty to keep)':''}}
for(const [k,lab,sec,req,help,box] of F){document.getElementById(box).insertAdjacentHTML('beforeend',
 `<div class=card id=c_${k}><label>${lab}${req?'':' <small>(optional)</small>'}</label><input id=${k} ${sec?'type=password':''} autocomplete=off spellcheck=false>
 <div class=st></div><details><summary>Where do I get this?</summary>${help}</details></div>`)}
async function save(){document.getElementById('saving').textContent=' saving and testing… (up to a minute)';const b={};for(const f of F)b[f[0]]=v(f[0]);
 const r=await api('save',b);for(const f of F)document.getElementById(f[0]).value='';
 for(const [k,e] of Object.entries(r.errors))r.state.results[k]={ok:false,msg:e};
 const t=await api('test');r.state.results={...t.results,...Object.fromEntries(Object.entries(r.errors).map(([k,e])=>[k,{ok:false,msg:e}]))};draw(r.state);
 document.getElementById('saving').textContent=t.working_llms?' ✅ saved. '+t.working_llms+' LLM key(s) work.':' ❌ no working LLM key yet: see the red lines.'}
let step='none';
function show(s){const st=document.getElementById('lstatus');st.className='st '+(s.state=='error'?'bad':s.state=='done'?'ok':'');st.textContent=s.msg;
 if(s.state!='error')step=s.state;   // on an error keep the same box open so you can try again
 document.getElementById('lphone').classList.toggle('hide',!(step=='none'||step=='code'));
 document.getElementById('lcode').classList.toggle('hide',step!='code');
 document.getElementById('lpw').classList.toggle('hide',step!='password')}
async function tg(p,b){document.getElementById('lstatus').textContent='working…';show(await api('tg/'+p,b))}
async function done(){await api('done');document.body.innerHTML='<h1>✅ Done. You can close this tab and go back to your AI agent.</h1>'}
api('state').then(draw);api('tg/status').then(show);
</script></body></html>"""


def make_handler(app: App, token: str, port_box: list, stop: threading.Event):
    fields = [[k, html.escape(lab), sec, req, help_, "tg" if k.startswith("TG_") or k == "P2_GROUP" else "gh" if k.startswith("GITHUB")
               else "llm" if k in ("GEMINI_API_KEY", "OPENROUTER_API_KEY", "GROQ_API_KEY") else "llm2"]
              for k, lab, sec, req, _rx, help_ in FIELDS]

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _host_ok(self):
            return self.headers.get("Host", "") in (f"127.0.0.1:{port_box[0]}", f"localhost:{port_box[0]}")

        def _send(self, code, body, ctype="application/json"):
            data = body.encode() if isinstance(body, str) else json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype + "; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Frame-Options", "DENY")
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if not self._host_ok():
                return self._send(403, {"error": "bad host"})
            if self.path.split("?")[0] == "/" and f"t={token}" in self.path:
                return self._send(200, PAGE.replace("__TOKEN__", json.dumps(token)).replace("__FIELDS__", json.dumps(fields)), "text/html")
            return self._send(403, "Open the link printed in the terminal (it contains a one-time key).", "text/plain")

        def do_POST(self):
            if not self._host_ok() or not secrets.compare_digest(self.headers.get("X-Token", ""), token):
                return self._send(403, {"error": "forbidden"})
            n = int(self.headers.get("Content-Length") or 0)
            if n > 20000:
                return self._send(413, {"error": "too big"})
            try:
                body = json.loads(self.rfile.read(n) or b"{}")
            except ValueError:
                return self._send(400, {"error": "bad json"})
            p = self.path
            if p == "/api/state":
                return self._send(200, app.state())
            if p == "/api/save":
                return self._send(200, app.save(body))
            if p == "/api/test":
                return self._send(200, app.test())
            if p == "/api/tg/status":
                return self._send(200, app.tg.status())
            if p == "/api/tg/start":
                return self._send(200, app.tg.start(body.get("phone", "")))
            if p == "/api/tg/code":
                return self._send(200, app.tg.code(body.get("code", "")))
            if p == "/api/tg/password":
                return self._send(200, app.tg.password(body.get("password", "")))
            if p == "/api/done":
                self._send(200, {"ok": True})
                stop.set()
                return
            return self._send(404, {"error": "not found"})
    return H


def open_browser(url: str):
    is_wsl = "microsoft" in open("/proc/version").read().lower() if os.path.exists("/proc/version") else False
    tries = []
    if is_wsl:
        tries = [["wslview", url], ["powershell.exe", "-NoProfile", "-Command", f"Start-Process '{url}'"],
                 ["cmd.exe", "/c", "start", "", url.replace("&", "^&")]]
    elif sys.platform == "darwin":
        tries = [["open", url]]
    for cmd in tries:
        if shutil.which(cmd[0]):
            try:
                subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                return True
            except OSError:
                continue
    try:
        return webbrowser.open(url)
    except Exception:
        return False


def serve(app: App, timeout: int = 3600, open_it: bool = True) -> str:
    token = secrets.token_urlsafe(18)
    port_box, stop = [0], threading.Event()
    srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(app, token, port_box, stop))
    port_box[0] = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{port_box[0]}/?t={token}"
    out("KEYS PAGE OPEN: a page for your keys should open in your browser now.")
    out(f"If it didn't, open this link in your browser on THIS computer: {url}")
    out("Waiting until you press Done on the page...")
    if open_it:
        open_browser(url)
    stop.wait(timeout)
    srv.shutdown()
    s = app.summary()
    out(s)
    return s


def terminal(app: App):
    out("Type each key and press Enter. Typing is hidden for secret keys. Press Enter alone to keep the saved one / skip.")
    st = app.state()["set"]
    form = {}
    for key, label, secret, req, _rx, help_ in FIELDS:
        tip = re.sub(r"<[^>]+>", "", help_)
        print(f"\n{label}{' (saved)' if st.get(key) else ''}{'' if req else ' (optional)'}\n  where: {html.unescape(tip)}")
        form[key] = (getpass.getpass("  > ") if secret else input("  > ")).strip()
    r = app.save(form)
    for k, e in r["errors"].items():
        out(f"  {k}: {e}")
    app.test()
    for k, v in app.results.items():
        out(f"  {'✅' if v['ok'] else '❌'} {k}: {v['msg']}")
    s = app.tg.status()
    if s["state"] != "done":
        print("\nTelegram login. First open @tdsiitmbot in Telegram and press Start.")
        step = "phone"
        for _ in range(10):
            if step == "phone":
                s = app.tg.start(input("Your phone number with country code (e.g. +919876543210): "))
            elif step == "code":
                s = app.tg.code(input("Code from the Telegram app: "))
            else:
                s = app.tg.password(getpass.getpass("Your 2-step password (hidden): "))
            print("  " + s["msg"])
            if s["state"] == "done":
                break
            if s["state"] in ("code", "password"):
                step = s["state"]
            elif step == "phone" or app.tg.client is None:
                step = "phone"
    else:
        print(s["msg"])
    out(app.summary())


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--terminal", action="store_true", help="ask in the terminal instead of a browser page")
    ap.add_argument("--no-open", action="store_true", help="don't try to open a browser (just print the link)")
    ap.add_argument("--timeout", type=int, default=3600)
    a = ap.parse_args()
    app = App()
    if a.terminal:
        terminal(app)
    else:
        serve(app, a.timeout, not a.no_open)


if __name__ == "__main__":
    main()
