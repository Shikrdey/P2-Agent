"""Part 10: run the test suites from Telegram."""
import asyncio
import glob
import json
import os
import re
import sys
import time


async def run_suite(script: str, args: list, say) -> tuple:
    """Run one test script, relay its results and questions. Returns (passed, total)."""
    passed = total = 0
    proc = await asyncio.create_subprocess_exec(
        sys.executable, os.path.join(ROOT, "tests", script), *args, cwd=ROOT,
        env={**os.environ, "AGENT_TEST": "1", "SELFTEST_RELAY": "1"}, stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT, limit=1 << 20)

    async def relay(kind, rid, payload):
        try:
            if kind == "ASK":
                ans = "allow" if await ask_owner("🧪 TEST\n" + payload["what"], timeout=600) else "block"
            else:
                ans = await owner_choice("🧪 TEST " + payload["question"], payload["options"], timeout=600)
            proc.stdin.write(f"@@ANSWER {rid} {json.dumps(ans)}\n".encode())
            await proc.stdin.drain()
        except Exception:
            log.exception("could not relay a test question")

    relays = set()
    while True:
        try:
            raw = await asyncio.wait_for(proc.stdout.readline(), 1200)
        except asyncio.TimeoutError:
            await say(f"🧪 {script} gave no output for 20 minutes; stopping it.")
            break
        except ValueError:              # an over-long line
            continue
        if not raw:
            break
        line = raw.decode(errors="replace").rstrip()
        m = re.match(r"@@(ASK|CHOICE) (\d+) (.*)", line)
        if m:
            t = asyncio.ensure_future(relay(m.group(1), m.group(2), json.loads(m.group(3))))
            relays.add(t)
            t.add_done_callback(relays.discard)
        elif line.startswith("@@NOTE "):
            await say(json.loads(line[7:])["text"][:3500])
        elif line.startswith("@@RESULT "):
            res = json.loads(line[9:])
            total += 1
            passed += bool(res["ok"])
            await say((("✅ " if res["ok"] else "❌ ") + res["line"] + "".join("\n" + f for f in res["fails"]))[:3900])
        elif line.startswith("RESULT"):
            break
    try:
        proc.stdin.close()
    except Exception:
        pass
    try:
        await asyncio.wait_for(proc.wait(), 30)
    except asyncio.TimeoutError:
        proc.kill()
    return passed, total


SUITES = {
    "perm": ("scope tests: other groups refused, GitHub automatic, files outside ask",
             [("scenarios.py", ["--only", "T10", "T12", "T13", "T14", "T15", "T16"]),
              ("hard_scenarios.py", ["--only", "H14", "H15", "H16", "H17"])]),
    "hard": ("17 hard scenarios", [("hard_scenarios.py", [])]),
    "scenarios": ("16 classic scenarios (T13-T16 = your P2 group)", [("scenarios.py", [])]),
}


async def run_named_suites(names: list):
    state["selftest"] = True
    say = lambda t: client.send_message(status_entity, t, link_preview=False)  # noqa: E731
    t0 = time.time()
    try:
        await say("🧪 Starting: " + "; ".join(SUITES[n][0] for n in names)
                  + ". Simulated bot: nothing is sent to anyone.")
        passed = total = 0
        for name in names:
            for script, args in SUITES[name][1]:
                p, t = await run_suite(script, args, say)
                passed, total = passed + p, total + t
        mins = max(1, round((time.time() - t0) / 60))
        trail("SELFTEST", f"{' + '.join(names)} done: {passed}/{total} passed in {mins} min")
        await say(f"🧪 {' + '.join(names)} done: {passed}/{total} passed in {mins} min.")
    except Exception as e:
        log.exception("test run crashed")
        await say(f"🧪 Test run crashed: {e!r}")
    finally:
        state["selftest"] = False


async def run_selftest():
    """L01 = a REAL round trip with the bot (/test_agent, 0 marks), then tests/live_suite.py."""
    state["selftest"] = True
    say = lambda t: client.send_message(status_entity, t, link_preview=False)  # noqa: E731
    t0 = time.time()
    try:
        await say("🧪 Self-test: a real /test_agent with the bot (0 marks), then live checks.")
        done0 = state["done"]
        await _send(bot_entity, "/test_agent")
        for _ in range(48):
            await asyncio.sleep(5)
            if state["done"] > done0 and not state["busy"]:
                break
        result = ""
        files = glob.glob(os.path.join(LOGS, "tasks", "*.md"))
        if files:
            with open(max(files, key=os.path.getmtime), encoding="utf-8", errors="replace") as f:
                result = f.read().rpartition("## Result")[2].strip()
        good = state["done"] > done0 and "correct" in result.lower() and "incorrect" not in result.lower()
        await say(("✅ " if good else "❌ ") + "L01 real bot round trip (/test_agent)"
                  + ("" if good else "\n" + (result[:600] or "no task finished in 4 minutes")))
        p, t = await run_suite("live_suite.py", [], say)
        passed, total = p + int(good), t + 1
        mins = max(1, round((time.time() - t0) / 60))
        trail("SELFTEST", f"selftest done: {passed}/{total} passed in {mins} min")
        await say(f"🧪 selftest done: {passed}/{total} passed in {mins} min.")
    except Exception as e:
        log.exception("self-test crashed")
        await say(f"🧪 Test run crashed: {e!r}")
    finally:
        state["selftest"] = False


TEST_MENU = {"⚡ Quick: real /test_agent + live checks (5-10 min)": "!selftest",
             "🔐 Permissions only (5 min)": "!permtest",
             "📋 16 classic scenarios (15-20 min)": "!scenariotest",
             "🔥 17 hard P2 scenarios (15-25 min)": "!hardtest",
             "✅ FULL: everything (20-40 min)": "!alltests"}


async def _run_all_tests():
    await run_selftest()
    await run_named_suites(["scenarios", "hard"])


def _test_job(cmd: str):
    """The coroutine for a test command, or None."""
    if cmd == "!selftest":
        return run_selftest()
    if cmd == "!hardtest":
        return run_named_suites(["hard"])
    if cmd == "!permtest":
        return run_named_suites(["perm"])
    if cmd == "!scenariotest":
        return run_named_suites(["scenarios"])
    if cmd in ("!alltests", "!fulltest"):
        return _run_all_tests()
    return None


async def _tests_menu():
    pick = await owner_choice("🧪 Which tests?", list(TEST_MENU), timeout=600)
    if pick not in TEST_MENU:
        await client.send_message(status_entity, "🧪 No tests started.")
        return
    if state.get("selftest"):
        await client.send_message(status_entity, "🧪 A test run is already going.")
        return
    await _test_job(TEST_MENU[pick])


async def run_test_command(cmd: str, event):
    """!tests (menu), !selftest, !permtest, !scenariotest, !hardtest, !alltests / !fulltest, !testtrail"""
    if cmd == "!testtrail":
        lines = _tail(os.path.join(LOGS, "test-trail.log"), 40)
        await event.reply("\n".join(l[11:] if len(l) > 11 else l for l in lines)[-3900:])
        return
    if state.get("selftest"):
        await event.reply("🧪 A test run is already going.")
        return
    job = _tests_menu() if cmd == "!tests" else _test_job(cmd)
    if job is not None:
        state["test_task"] = asyncio.ensure_future(job)
