"""Tests for scripts/keys.py, the pop-up page for keys and Telegram login.

No internet and no real keys: key checks and Telegram are faked. Run: python tests/test_keys.py
"""
import contextlib
import io
import json
import os
import re
import shutil
import stat
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
sys.path.insert(0, ROOT)
import keys  # noqa: E402

GEM = "AIzaSyFAKEFAKEFAKEFAKEFAKEFAKE12345"
ORK = "sk-or-v1-fakefakefakefakefakefakefake"
GH = "ghp_FAKEFAKEFAKEFAKEFAKEFAKEFAKE"
HASH = "0123456789abcdef0123456789abcdef"
SECRETS = [GEM, ORK, GH, HASH, "73519", "hunter2pw"]
results = []


def check(name, cond, detail=""):
    results.append(bool(cond))
    print(f"{'PASS' if cond else 'FAIL'}  {name}" + ("" if cond or not detail else f"   [{str(detail)[:200]}]"), file=sys.__stdout__, flush=True)


class FakeClient:
    """Stands in for telethon.TelegramClient: code 73519, 2-step password hunter2pw."""
    authorized = False

    def __init__(self, path, api_id, api_hash):
        self.path = path
        open(path + ".session", "a").close()

    async def connect(self):
        pass

    async def disconnect(self):
        pass

    async def is_user_authorized(self):
        return FakeClient.authorized

    async def send_code_request(self, phone):
        return type("R", (), {"phone_code_hash": "h1"})()

    async def sign_in(self, phone=None, code=None, phone_code_hash=None, password=None):
        if password is not None:
            if password != "hunter2pw":
                raise type("PasswordHashInvalidError", (Exception,), {})()
            FakeClient.authorized = True
            return
        if code != "73519" or phone_code_hash != "h1":
            raise type("PhoneCodeInvalidError", (Exception,), {})()
        raise type("SessionPasswordNeededError", (Exception,), {})()

    async def get_me(self):
        return type("U", (), {"username": "student_x", "first_name": "S"})()

    async def get_entity(self, name):
        return object()


def llm_test(name, key):
    return (name != "groq"), ("works (model m)" if name != "groq" else f"key rejected {key}")   # groq leaks key in msg


def gh_test(token):
    return True, "works (GitHub user me-user)", "me-user"


def post(url, path, body, token, host=None):
    req = urllib.request.Request(url + path, data=json.dumps(body).encode(), method="POST",
                                 headers={"X-Token": token, "Content-Type": "application/json",
                                          **({"Host": host} if host else {})})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, {}


def main():
    d = tempfile.mkdtemp(prefix="keys-test-")
    shutil.copy(os.path.join(ROOT, ".env.example"), os.path.join(d, ".env.example"))
    buf = io.StringIO()
    app = keys.App(d, llm_test=llm_test, gh_test=gh_test, tg=keys.TelegramLogin(d, client_factory=FakeClient))
    env_path = os.path.join(d, ".env")
    check("K01 .env is created from .env.example with permissions 600",
          os.path.exists(env_path) and stat.S_IMODE(os.stat(env_path).st_mode) == 0o600
          and "LLM_CHAIN" in open(env_path).read())

    # start the real HTTP server (no browser), capture what it prints
    box = {}
    with contextlib.redirect_stdout(buf):
        orig = keys.secrets.token_urlsafe
        keys.secrets.token_urlsafe = lambda n: "TOKEN123"
        th = threading.Thread(target=lambda: box.setdefault("s", keys.serve(app, timeout=60, open_it=False)), daemon=True)
        th.start()
        for _ in range(50):
            m = re.search(r"http://127\.0\.0\.1:(\d+)/\?t=TOKEN123", buf.getvalue())
            if m:
                break
            time.sleep(0.1)
        keys.secrets.token_urlsafe = orig
        url = f"http://127.0.0.1:{m.group(1)}"

        try:
            urllib.request.urlopen(url + "/", timeout=5)
            no_tok = 200
        except urllib.error.HTTPError as e:
            no_tok = e.code
        page = urllib.request.urlopen(url + "/?t=TOKEN123", timeout=5).read().decode()
        check("K02 page needs the one-time link (403 without it, 200 with it)", no_tok == 403 and "Your keys" in page)
        code, _ = post(url, "/api/state", {}, "WRONG")
        check("K03 API refuses a wrong token", code == 403)
        code, _ = post(url, "/api/state", {}, "TOKEN123", host="evil.example:80")
        check("K04 API refuses another host name (DNS-rebinding guard)", code == 403)
        check("K05 page has every field with help, secret boxes hidden",
              all(k in page for k, *_ in keys.FIELDS) and "Where do I get this?" in page and "type=password" in page)

        code, r = post(url, "/api/save", {"TG_API_ID": "1234567", "TG_API_HASH": "XYZ-not-a-hash",
                                          "GEMINI_API_KEY": GEM, "OPENROUTER_API_KEY": ORK, "GITHUB_TOKEN": GH}, "TOKEN123")
        env = keys.read_env(env_path)
        check("K06 a wrong-looking value is refused and NOT saved; good ones are saved",
              "TG_API_HASH" in r["errors"] and not env.get("TG_API_HASH") and env.get("GEMINI_API_KEY") == GEM
              and env.get("TG_API_ID") == "1234567", r["errors"])
        check("K07 LLM_CHAIN follows the keys you gave (gemini, openrouter)", env.get("LLM_CHAIN") == "gemini,openrouter",
              env.get("LLM_CHAIN"))
        before = open(env_path).read()
        post(url, "/api/save", {"TG_API_HASH": HASH, "GEMINI_API_KEY": ""}, "TOKEN123")
        env = keys.read_env(env_path)
        check("K08 an empty box keeps the saved key; other lines and comments stay",
              env.get("GEMINI_API_KEY") == GEM and env.get("TG_API_HASH") == HASH
              and before.count("#") == open(env_path).read().count("#"))
        code, st = post(url, "/api/state", {}, "TOKEN123")
        check("K09 state says WHICH keys are saved but never their values",
              st["set"]["GEMINI_API_KEY"] and not any(s in json.dumps(st) for s in SECRETS))

        post(url, "/api/save", {"GROQ_API_KEY": "gsk_fakefakefakefakefakefakefake1"}, "TOKEN123")
        code, t = post(url, "/api/test", {}, "TOKEN123")
        res = t["results"]
        check("K10 key test: ✅ for good keys, ❌ for a bad one, and the key is hidden even if the error contains it",
              res["GEMINI_API_KEY"]["ok"] and not res["GROQ_API_KEY"]["ok"]
              and "gsk_fake" not in json.dumps(res) and t["working_llms"] == 2, res)
        check("K11 GitHub test fills GITHUB_LOGIN", keys.read_env(env_path).get("GITHUB_LOGIN") == "me-user")

        code, s1 = post(url, "/api/tg/status", {}, "TOKEN123")
        code, s2 = post(url, "/api/tg/start", {"phone": "98765"}, "TOKEN123")
        code, s3 = post(url, "/api/tg/start", {"phone": "+91 98765 43210"}, "TOKEN123")
        code, s4 = post(url, "/api/tg/code", {"code": "1111"}, "TOKEN123")
        code, s5 = post(url, "/api/tg/code", {"code": "735 19"}, "TOKEN123")
        code, s6 = post(url, "/api/tg/password", {"password": "wrong"}, "TOKEN123")
        code, s7 = post(url, "/api/tg/password", {"password": "hunter2pw"}, "TOKEN123")
        check("K12 login: bad phone format is caught before Telegram", s2["state"] == "error" and "+91" in s2["msg"])
        check("K13 login: phone -> code sent", s3["state"] == "code", s3)
        check("K14 login: wrong code -> clear error, can retry", s4["state"] == "error" and "wrong code" in s4["msg"], s4)
        check("K15 login: right code -> asks the 2-step password", s5["state"] == "password", s5)
        check("K16 login: wrong password -> error; right one -> logged in, bot checked",
              s6["state"] == "error" and s7["state"] == "done" and "@student_x" in s7["msg"], (s6, s7))
        check("K17 session saved in secrets/ with permissions 600",
              stat.S_IMODE(os.stat(os.path.join(d, "secrets", "tg.session")).st_mode) == 0o600)

        post(url, "/api/done", {}, "TOKEN123")
        th.join(10)
    printed = buf.getvalue()
    check("K18 'Done' closes the page and prints a summary for the AI", "KEYS DONE" in box.get("s", "")
          and "llms: gemini, openrouter, groq(failed)" in box.get("s", ""), box.get("s"))
    leaked = [s for s in SECRETS if s in printed]
    check("K19 NOTHING secret was printed (keys, hash, code, password)", not leaked, leaked)
    check("K20 printed lines name keys and results only", "SAVED" in printed and "TEST GEMINI_API_KEY OK" in printed
          and "LOGIN OK @student_x" in printed)
    shutil.rmtree(d, ignore_errors=True)
    print(f"\n{sum(results)}/{len(results)} passed")
    sys.exit(0 if all(results) else 1)


main()
