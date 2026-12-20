"""Part 2: the safety guard every file/shell tool call passes through."""
import os
import re

OWNER_SAID_NO = ("The owner BLOCKED this (or did not answer in time). Do not try another way to do it; "
                 "carry on without it and say so in your summary.")


def _deny(tool, why, reason="Blocked: touches credentials or environment secrets. This is never allowed."):
    log.warning("blocked tool call %s: %s", tool, why)
    trail("BLOCKED", f"{tool}: {why}")
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                   "permissionDecisionReason": reason}}


SAFE_PREFIXES = ("/usr/", "/bin/", "/sbin/", "/lib", "/tmp", "/dev/null", "/dev/stdout", "/dev/stderr",
                 "/dev/urandom", "/dev/zero", "/proc/self/fd", "/proc/cpuinfo", "/proc/meminfo", "/etc/ssl/",
                 "/etc/ca-certificates")


def inside_allowed(path: str, resolve: bool = True) -> bool:
    """Inside the current task folder or /tmp?"""
    expanded = os.path.expanduser(path)
    real = os.path.realpath(expanded) if resolve else os.path.normpath(expanded)
    roots = [os.path.realpath(current_task_dir["path"]), os.path.normpath(current_task_dir["path"]),
             "/tmp", os.path.realpath("/tmp")]
    return any(real == r or real.startswith(r + os.sep) for r in roots)


def _harmless(p: str) -> bool:
    """The path as written AND its symlink target must both be harmless."""
    written = os.path.normpath(os.path.expanduser(p))
    real = os.path.realpath(os.path.expanduser(p))

    def ok_one(x):
        return inside_allowed(x) or x.startswith(SAFE_PREFIXES) or x in ("/", "/dev/null")
    return ok_one(written) and ok_one(real)


def outside_paths(cmd: str) -> list[str]:
    """Real file paths a shell command names that are outside the task folder and not harmless."""
    found = []
    # a) absolute and ~ paths
    for m in re.finditer(r"(?:(?<=^)|(?<=[\s'\"=(:]))(~[A-Za-z0-9._@%+/-]*|/[A-Za-z0-9._@%+-][A-Za-z0-9._@%+/-]*)", cmd or ""):
        p = m.group(1)
        if "://" in cmd[max(0, m.start() - 10):m.start() + 1]:      # part of a URL
            continue
        nxt = cmd[m.end():m.end() + 1]
        if nxt and nxt not in " \t\n'\";|&)>":                      # e.g. '/h1>' inside HTML
            continue
        real = os.path.realpath(os.path.expanduser(p))
        top = "/" + real.strip("/").split("/")[0] if real != "/" else "/"
        if not os.path.exists(top):                                 # not a real place on this machine
            continue
        if _harmless(p):
            continue
        found.append(p)
    # b) relative paths that climb out with "..", following "cd" inside the command
    cwd = current_task_dir["path"]
    rel = re.compile(r"(?:(?<=^)|(?<=[\s'\"=(:]))((?:[A-Za-z0-9._@%+-]+/)*\.\.(?:/[A-Za-z0-9._@%+/-]*)?)(?=$|[\s'\";|&)>])")
    for seg in re.split(r"&&|\|\||;|\||\n", cmd or ""):
        cd = re.match(r"\s*(?:builtin\s+)?(?:cd|pushd)\s+([^\s;&|)]+)", seg)
        if cd:
            target = os.path.expanduser(cd.group(1).strip("'\""))
            new = os.path.normpath(target if os.path.isabs(target) else os.path.join(cwd, target))
            if not _harmless(new):
                found.append(cd.group(1))
            cwd = new
            continue
        for m in rel.finditer(seg):
            if not _harmless(os.path.join(cwd, m.group(1))):
                found.append(m.group(1))
    return list(dict.fromkeys(found))


async def guard(input_data, tool_use_id, context) -> dict:
    """{} = allow; a deny dict = blocked. Secrets are denied outright, other outside files ask the owner."""
    tool = input_data.get("tool_name")
    ti = input_data.get("tool_input") or {}
    if isinstance(ti, dict) and ti.get("dangerouslyDisableSandbox"):
        return _deny(tool, "tried to run a command outside the sandbox")
    if isinstance(ti, dict):
        for key in ("file_path", "path", "notebook_path"):
            if touches_protected(ti.get(key)):
                return _deny(tool, f"{key} resolves into a protected folder")
    blob = str(ti)
    for pat in BLOCKED_PATTERNS:
        if re.search(pat, blob):
            return _deny(tool, f"matched {pat}")
    if tool == "Bash":
        outside = outside_paths(ti.get("command", ""))
        if outside:
            if await ask_owner("💻 RUN a command that uses files outside the task folder:\n"
                               + ", ".join(outside[:5]) + f"\n\n$ {ti.get('command', '')[:400]}"):
                return {}
            return _deny(tool, f"owner did not allow paths {outside[:3]}", OWNER_SAID_NO)
    if tool in ("Read", "Write", "Edit", "Glob", "Grep"):
        for key in ("file_path", "path"):
            p = ti.get(key)
            if p and not inside_allowed(p):
                verb = {"Read": "READ", "Write": "WRITE", "Edit": "EDIT"}.get(tool, "SEARCH")
                if await ask_owner(f"📁 {verb} a file outside the task folder:\n{os.path.realpath(os.path.expanduser(p))}"):
                    return {}
                return _deny(tool, f"owner did not allow {verb} {p}", OWNER_SAID_NO)
    return {}
