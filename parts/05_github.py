"""Part 5: GitHub (automatic, only on repos the agent creates; gists auto-deleted) and the final tool list."""
import asyncio
import json
import os
import re
import time


def _gh(method: str, path: str, body=None):
    """One synchronous GitHub REST call -> (status, json)."""
    import urllib.error
    import urllib.request
    req = urllib.request.Request(
        "https://api.github.com" + path, method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Authorization": f"Bearer {GITHUB_TOKEN}", "Accept": "application/vnd.github+json",
                 "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "tds-p2-agent"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            raw = r.read()
            return r.status, (json.loads(raw) if raw else {})
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"{}")
        except Exception:
            return e.code, {}


async def gh(method, path, body=None):
    return await asyncio.to_thread(_gh, method, path, body)


GH_LOGIN = [None]


async def gh_login():
    if GH_LOGIN[0] is None and GITHUB_TOKEN:
        code, me_ = await gh("GET", "/user")
        GH_LOGIN[0] = me_.get("login") if code == 200 else ""
    return GH_LOGIN[0] or None


def _gh_out(data: dict, keys=("html_url", "full_name", "private", "default_branch")) -> str:
    return json.dumps({k: data.get(k) for k in keys if k in data})


# ---------------------------------------------------------------- what the agent created (only this may be changed)
GH_CREATED_FILE = os.path.join(LOGS, "gh_created.json") if E("AGENT_TEST") != "1" \
    else os.path.join(WORK, ".gh-created-test.json")
CLEANUP_MIN = int(E("GH_CLEANUP_MIN", "20") or 20)
AUTO_DELETE_KINDS = ("gist",)           # repos are KEPT: the owner deletes them by hand


def _gh_items() -> list:
    try:
        with open(GH_CREATED_FILE, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return []


def _gh_save(items):
    tmp = GH_CREATED_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(items, f, indent=1)
    os.replace(tmp, GH_CREATED_FILE)


def remember_created(kind: str, ref: str):
    items = _gh_items()
    items.append({"kind": kind, "ref": ref, "task": state.get("current"), "created": time.time(), "delete_at": None})
    _gh_save(items)


def created_by_agent(full: str) -> bool:
    return any(i["kind"] == "repo" and i["ref"].lower() == full.lower() and not i.get("deleted") for i in _gh_items())


def schedule_cleanup(task, at_task_end: bool = False):
    """Start (or push back) the deletion timer of this task's gists."""
    items, changed = _gh_items(), False
    for i in items:
        if task and i.get("task") == task and not i.get("deleted") and i["kind"] in AUTO_DELETE_KINDS:
            if at_task_end and i.get("delete_at"):
                continue
            i["delete_at"] = time.time() + CLEANUP_MIN * 60
            changed = True
    if changed:
        _gh_save(items)


async def gh_cleanup():
    """The ONLY place that sends DELETE, and only for items in the registry."""
    def is_due(i):
        return i.get("delete_at") and not i.get("deleted") and time.time() >= i["delete_at"]

    results = []                        # (kind, ref, HTTP code)
    for i in [x for x in _gh_items() if is_due(x)]:
        path = f"/repos/{i['ref']}" if i["kind"] == "repo" else f"/gists/{i['ref']}"
        code, _ = await gh("DELETE", path)
        results.append((i["kind"], i["ref"], code))
    if not results:
        return
    items, notes = _gh_items(), []      # re-read: a task may have added something while we were waiting
    for kind, ref, code in results:
        for i in items:
            if i["kind"] != kind or i["ref"] != ref or i.get("deleted"):
                continue
            if code in (204, 404):
                i["deleted"] = time.time()
                trail("GITHUB", f"auto-deleted {kind} {ref} (HTTP {code})")
                notes.append(f"🧹 Deleted {kind} {ref} ({CLEANUP_MIN} min after submitting).")
            else:
                i["delete_at"] = time.time() + 3600
                trail("GITHUB", f"could not delete {kind} {ref} (HTTP {code}); retrying in 1 hour")
                if not i.get("warned"):
                    i["warned"] = True
                    notes.append(f"⚠️ Could not delete {kind} {ref} (HTTP {code}). Retrying every hour; "
                                 "you can delete it yourself on GitHub.")
    _gh_save(items)
    for n in notes:
        await client.send_message(status_entity, n)


@tool("github_action", "Use the OWNER's GitHub account. Done automatically (no question). You may change ONLY repos you "
      "create with this tool; the owner's existing repos are read-only. Gists you create are DELETED automatically 20 "
      "min after your last submission to the bot (repos are kept). Actions: repo_info {repo} (read only, no question); "
      "create_repo {name, private (default false), description}; write_file {repo, path, local_path (a file in your "
      "task folder) OR content, message}; enable_pages {repo, branch (default main)}; create_gist {description, "
      "public, local_paths (files in your task folder)}. repo = name of a repo in the owner's account (owner prefix "
      "optional). Returns GitHub's answer (URLs etc.).",
      {"type": "object", "properties": {
          "action": {"type": "string", "enum": ["repo_info", "create_repo", "write_file", "enable_pages", "create_gist"]},
          "name": {"type": "string"}, "repo": {"type": "string"}, "private": {"type": "boolean"},
          "description": {"type": "string"}, "path": {"type": "string"}, "local_path": {"type": "string"},
          "content": {"type": "string"}, "message": {"type": "string"}, "branch": {"type": "string"},
          "public": {"type": "boolean"}, "local_paths": {"type": "array", "items": {"type": "string"}},
          "why": {"type": "string"}}, "required": ["action"]})
async def t_github(args):
    import base64
    if not GITHUB_TOKEN:
        return ok("GitHub is not connected (no token on this machine). Use ask_owner_question instead.")
    login = await gh_login()
    if not login:
        return ok("GitHub token is invalid or expired. Tell the owner with notify_owner.")
    act = args["action"]
    repo = (args.get("repo") or args.get("name") or "").split("/")[-1].strip()     # always YOUR account
    if act != "create_gist" and (not re.fullmatch(r"[A-Za-z0-9._-]{1,100}", repo or "") or repo in (".", "..")):
        return ok("REFUSED: give a plain repo name (letters, digits, . _ -).")
    full = f"{login}/{repo}"

    def workspace_file(p):
        real = os.path.realpath(p or "")
        if not real.startswith(os.path.realpath(WORK) + os.sep) or not os.path.isfile(real) or touches_protected(real):
            return None
        return real

    if act in ("write_file", "enable_pages") and not created_by_agent(full):
        trail("BLOCKED", f"github {act} on {full}: not a repo the agent created")
        return ok(f"REFUSED: {full} was not created by you. The owner's existing repos are never changed. "
                  "Create a new repo for the task with create_repo instead.")

    if act == "repo_info":
        code, data = await gh("GET", f"/repos/{full}")
        return ok(f"HTTP {code} " + (_gh_out(data) if code == 200 else str(data.get("message"))))

    if act == "create_repo":
        private = bool(args.get("private", False))
        what = (f"🐙 GITHUB: CREATE {'PRIVATE' if private else 'PUBLIC'} repo  {full}\n"
                f"Description: {(args.get('description') or '-')[:200]}")
        call = ("POST", "/user/repos", {"name": repo, "private": private,
                                        "description": (args.get("description") or "")[:300], "auto_init": True})
    elif act == "write_file":
        path = (args.get("path") or "").lstrip("/")
        if not path or ".." in path.split("/"):
            return ok("REFUSED: give a file path inside the repo, e.g. index.html")
        if args.get("local_path"):
            lp = workspace_file(args["local_path"])
            if not lp:
                return ok("REFUSED: local_path must be an existing file in your task folder.")
            with open(lp, "rb") as f:
                data_bytes = f.read()
        else:
            data_bytes = (args.get("content") or "").encode()
        if len(data_bytes) > 5_000_000:
            return ok("REFUSED: file larger than 5 MB.")
        if leaks_secret(data_bytes.decode("utf-8", errors="ignore")):
            return ok("REFUSED: the file contains a secret value.")
        try:
            preview_text = data_bytes.decode()
        except UnicodeDecodeError:
            preview_text = f"[binary, {len(data_bytes)} bytes]"
        code, cur = await gh("GET", f"/repos/{full}/contents/{path}")
        body = {"message": (args.get("message") or f"Add {path}")[:200],
                "content": base64.b64encode(data_bytes).decode()}
        if code == 200 and isinstance(cur, dict) and cur.get("sha"):
            body["sha"] = cur["sha"]
        preview = preview_text[:400] + ("…" if len(preview_text) > 400 else "")
        what = (f"🐙 GITHUB: {'OVERWRITE' if 'sha' in body else 'ADD'} file  {full}/{path}  ({len(data_bytes)} bytes)\n"
                f"Commit: {body['message']}\n\n{preview}")
        call = ("PUT", f"/repos/{full}/contents/{path}", body)
    elif act == "enable_pages":
        branch = args.get("branch") or "main"
        what = f"🐙 GITHUB: TURN ON GitHub Pages for  {full}  (branch {branch}, root folder). The site becomes public."
        call = ("POST", f"/repos/{full}/pages", {"source": {"branch": branch, "path": "/"}})
    elif act == "create_gist":
        files = {}
        for p in (args.get("local_paths") or [])[:10]:
            lp = workspace_file(p)
            if not lp:
                return ok(f"REFUSED: {p} is not a file in your task folder.")
            with open(lp, errors="replace") as f:
                txt = f.read()
            if leaks_secret(txt):
                return ok("REFUSED: a file contains a secret value.")
            files[os.path.basename(lp)] = {"content": txt}
        if not files:
            return ok("REFUSED: give local_paths (files in your task folder).")
        public = bool(args.get("public", False))
        what = (f"🐙 GITHUB: CREATE {'PUBLIC' if public else 'SECRET'} gist with {', '.join(files)}\n"
                f"Description: {(args.get('description') or '-')[:200]}")
        call = ("POST", "/gists", {"description": (args.get("description") or "")[:300], "public": public, "files": files})
    else:
        return ok(f"REFUSED: unknown action {act!r}.")

    code, data = await gh(*call)
    trail("GITHUB", f"{act} {full if act != 'create_gist' else ''} -> HTTP {code}")
    if code >= 300:
        return ok(f"GitHub said HTTP {code}: {str(data.get('message'))[:300]}")
    if act == "create_repo":
        remember_created("repo", data.get("full_name") or full)
    elif act == "create_gist":
        remember_created("gist", str(data.get("id")))
    try:
        extra = ("\nIt will be deleted 20 min after the answer is submitted." if act == "create_gist" else
                 "\nRepo kept: delete it yourself when you're done." if act == "create_repo" else "")
        await client.send_message(status_entity, "🤖 " + what.split("\n")[0] + f"  (HTTP {code}, auto)" + extra)
    except Exception:
        log.exception("could not tell the owner about a GitHub action")
    if act == "write_file":
        return ok(f"HTTP {code} " + _gh_out(data.get("content") or {}, ("html_url", "path", "download_url")))
    return ok(f"HTTP {code} " + _gh_out(data, ("html_url", "full_name", "private", "url", "id")))


TG_TOOLS = [t_send_to_bot, t_send_file_to_bot, t_click, t_wait, t_bot_hist, t_other, t_question, t_github, t_notify,
            t_read_group, t_send_to_group, t_wait_group, t_schedule, t_cancel]
if USE_SDK:
    tg_server = create_sdk_mcp_server("tg", tools=TG_TOOLS)
