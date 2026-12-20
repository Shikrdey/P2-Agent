"""Add your AI Pipe token to the agent on the server. Run it yourself in a terminal:  .venv/bin/python add_aipipe.py

The token is typed hidden, checked with AI Pipe, saved in .env on this computer (readable only by you). If you have
already deployed, it is also copied to your server over SSH and the agent is restarted. The token is never printed. AI Pipe tokens expire after 7 days: run this
again with --new then.
"""
import base64
import getpass
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
from keys import write_env  # noqa: E402

OPENAI, GEMINI, OPENROUTER = ("https://aipipe.org/openai/v1", "https://aipipe.org/geminiv1beta/openai",
                              "https://aipipe.org/openrouter/v1")
# tried in this order; the first one that can use tools is kept
ROUTES = [(OPENAI, "gpt-6-luna"), (OPENAI, "gpt-5.6-luna"), (OPENAI, "gpt-5.4-mini"), (OPENAI, "gpt-5-mini"),
          (OPENAI, "gpt-4.1-mini"), (GEMINI, "gemini-2.5-flash"), (GEMINI, "gemini-2.5-flash-lite"),
          (OPENROUTER, "anthropic/claude-haiku-5.5"), (OPENROUTER, "openai/gpt-6-luna")]
TOOL = [{"type": "function", "function": {"name": "Bash", "description": "Run a shell command", "parameters": {
    "type": "object", "properties": {"command": {"type": "string"}}, "required": ["command"]}}}]


def call(url, token, body=None):
    req = urllib.request.Request(url, data=json.dumps(body).encode() if body else None, headers={
        "Authorization": "Bearer " + token, "Content-Type": "application/json", "User-Agent": "p2-agent"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.load(r)


def why(e, token):
    text = e.read().decode(errors="replace") if isinstance(e, urllib.error.HTTPError) else str(e)
    return f"{getattr(e, 'code', type(e).__name__)} {text.replace(token, '[hidden]')[:160]}"


def works(base, model, token):
    """A full tool round trip, the way the agent does it."""
    msgs = [{"role": "user", "content": "Use Bash to run: echo 42. Then tell me the number."}]
    m = call(base + "/chat/completions", token, {"model": model, "messages": msgs, "tools": TOOL})["choices"][0]["message"]
    c = m["tool_calls"][0]["function"]
    msgs += [{"role": "assistant", "content": None, "tool_calls": [{"id": "call_1", "type": "function", "function": {
        "name": c["name"], "arguments": c["arguments"]}}]}, {"role": "tool", "tool_call_id": "call_1", "content": "42"}]
    m = call(base + "/chat/completions", token, {"model": model, "messages": msgs, "tools": TOOL})["choices"][0]["message"]
    return "42" in (m.get("content") or "")


def read(name):
    return open(os.path.join(ROOT, name)).read().strip()


def main():
    from dotenv import dotenv_values
    saved = dotenv_values(os.path.join(ROOT, ".env")).get("CUSTOM_API_KEY") or ""
    if "--new" in sys.argv:
        saved = ""
    if not saved:
        print("\nPaste your AI Pipe token from https://aipipe.org/login and press Enter.")
        print("Nothing will show while you paste: that is normal.\n")
    for _ in range(5):
        token = saved or re.sub(r"^AIPIPE_TOKEN=", "", getpass.getpass("AI Pipe token: ").strip()).strip("'\"")
        saved = ""
        if not re.fullmatch(r"[\w-]+\.[\w-]+\.[\w-]+", token):
            print("That does not look like an AI Pipe token (long text with two dots). Copy it again.\n")
            continue
        try:
            u = call("https://aipipe.org/usage", token)
        except Exception as e:
            print("FAILED:", why(e, token), "\n")
            continue
        print(f"OK: token works. Used ${u.get('cost', 0):.4f} of ${u.get('limit')} in {u.get('days')} days.")
        try:
            part = token.split(".")[1]
            exp = json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))).get("exp")
            if exp:
                print("Token expires:", time.strftime("%d %b %Y %H:%M", time.localtime(exp)))
        except Exception:
            pass
        break
    else:
        sys.exit("No working token. Run this again when you have one.")
    write_env(os.path.join(ROOT, ".env"), {"CUSTOM_API_KEY": token})      # so it need not be pasted again
    for base, model in ROUTES:
        t0 = time.time()
        try:
            good = works(base, model, token)
            print(f"  {'OK    ' if good else 'WEAK  '} {base.split('/')[3]}: {model} ({time.time() - t0:.0f}s)")
        except Exception as e:
            good = False
            print(f"  no     {base.split('/')[3]}: {model}: {why(e, token)}")
        if good:
            break
    else:
        sys.exit("The token works, but no model answered. The server was not changed. See LLM limits in README.md.")
    have = {k: (v or "").strip() for k, v in dotenv_values(os.path.join(ROOT, ".env")).items()}
    chain = ",".join(["custom"] + [n for n in ("gemini", "openrouter", "groq")
                                   if have.get(n.upper() + "_API_KEY", "").strip("#") and not have[n.upper() + "_API_KEY"].startswith("#")])
    new = {"CUSTOM_BASE_URL": base, "CUSTOM_MODEL": model, "CUSTOM_API_KEY": token, "LLM_CHAIN": chain}
    write_env(os.path.join(ROOT, ".env"), new)
    if not os.path.exists(os.path.join(ROOT, ".server_host")):
        print(f"\nDONE: saved on this computer. LLM order: {chain} (custom = AI Pipe, {model}). No server yet: deploy copies it.")
        return
    print("Saved on this computer. Sending it to your server...")
    ssh = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", "-i", read(".server_key"), read(".server_host")]
    remote = ("cd ~/tg-agent && umask 077 && grep -vE '^(CUSTOM_(BASE_URL|MODEL|API_KEY)|LLM_CHAIN)=' .env > .env.new "
              "&& cat >> .env.new && mv .env.new .env && chmod 600 .env && sudo systemctl restart tg-agent && echo SERVER_OK")
    p = subprocess.run(ssh + [remote], input="".join(f"{k}={v}\n" for k, v in new.items()),
                       capture_output=True, text=True, timeout=90)
    if "SERVER_OK" not in p.stdout:
        sys.exit("Could not update the server: " + p.stderr.strip()[-200:])
    for _ in range(20):
        time.sleep(3)
        p = subprocess.run(ssh + ["tail -n 15 ~/tg-agent/logs/run.out"], capture_output=True, text=True, timeout=30)
        if f"model={chain} " in p.stdout:
            print(f"\nDONE: the agent on the server now uses this LLM order: {chain} (custom = AI Pipe, {model}).")
            return
    sys.exit("The token is on the server, but the agent did not confirm within a minute. See LLM limits in README.md.")


if __name__ == "__main__":
    main()
