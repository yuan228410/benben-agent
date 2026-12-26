"""`_tool_capture_scope`: one fresh capture context per tool call.

The four capture ContextVars (`_RESULT_CAPTURE`, `_CHECK_CAPTURE`,
`_EDIT_CAPTURE`, `_OUTPUT_CAPTURE`) are how code deep inside a tool hands its
side effects back to the loop. Two call sites used to set/reset the four
tokens by hand; now they share this context manager. What must hold:

  * inside the scope, writes via `_capture_result` / the other helpers land
    in the yielded dicts;
  * after the scope (normal exit or exception) every ContextVar is back to
    its previous value, so nothing leaks into the next call or the caller;
  * `edits=None` disables edit capture (the tool sees `None`, not an empty
    list) while result/check capture stay on;
  * two threads in nested scopes at the same time see their own targets.
"""
import importlib.util
import threading

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("agent", ROOT / "benben-agent.py")
agent = importlib.util.module_from_spec(spec)
spec.loader.exec_module(agent)

failures = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else f" {detail}"))
    if not cond:
        failures.append(name)


# ---- 1. inside the scope, helpers reach the yielded dicts ------------- #
edits = agent._CapturedEdits()
capture = {}
with agent._tool_capture_scope(edits=edits, output=capture) as (execution, checks):
    agent._capture_result(exit_code=0, wall=0.5)
    agent._CHECK_CAPTURE.get()["permissions"] = "ok"
    edits.append(("a.txt", "old", "new"))
    output_inside = agent._OUTPUT_CAPTURE.get()
check("result capture reached the yielded dict", execution == {"exit_code": 0, "wall": 0.5}, execution)
check("check capture reached the yielded dict", checks == {"permissions": "ok"}, checks)
check("edit capture is the caller's list", edits and edits[0][0] == "a.txt", list(edits))
check("output capture is the caller's dict", output_inside is capture, output_inside)

# ---- 2. after the scope every var is reset --------------------------- #
check("result capture reset after scope", agent._RESULT_CAPTURE.get() is None)
check("check capture reset after scope", agent._CHECK_CAPTURE.get() is None)
check("edit capture reset after scope", agent._EDIT_CAPTURE.get() is None)
check("output capture reset after scope", agent._OUTPUT_CAPTURE.get() is None)

# ---- 3. an exception inside the scope still resets -------------------- #
try:
    with agent._tool_capture_scope(edits=[]) as (_e, _c):
        agent._capture_result(partial=True)
        raise RuntimeError("tool blew up")
except RuntimeError:
    pass
check("result capture reset after exception", agent._RESULT_CAPTURE.get() is None)
check("edit capture reset after exception", agent._EDIT_CAPTURE.get() is None)

# ---- 4. edits=None disables edit capture only ------------------------- #
with agent._tool_capture_scope(edits=None, output=None) as (_e, _c):
    check("edits=None: tool sees no edit target", agent._EDIT_CAPTURE.get() is None)
    check("edits=None: result capture still on", agent._RESULT_CAPTURE.get() is _e)
    check("output=None: tool sees no output target", agent._OUTPUT_CAPTURE.get() is None)

# ---- 5. an outer value is restored, not just cleared ------------------ #
outer_token = agent._RESULT_CAPTURE.set({"outer": True})
try:
    with agent._tool_capture_scope(edits=[]) as (_e, _c):
        check("inner scope shadows the outer value", agent._RESULT_CAPTURE.get() == {})
    check("outer value restored after inner scope", agent._RESULT_CAPTURE.get() == {"outer": True})
finally:
    agent._RESULT_CAPTURE.reset(outer_token)
check("outer reset leaves None", agent._RESULT_CAPTURE.get() is None)

# ---- 6. two threads in their own scopes see their own targets -------- #
barrier = threading.Barrier(2)
seen = {}


def worker(name):
    with agent._tool_capture_scope(edits=[name]) as (execution, checks):
        barrier.wait(timeout=5)
        agent._capture_result(thread=name)
        seen[name] = (execution, agent._EDIT_CAPTURE.get())
        barrier.wait(timeout=5)


threads = [threading.Thread(target=worker, args=(n,)) for n in ("t1", "t2")]
for thread in threads:
    thread.start()
for thread in threads:
    thread.join(timeout=10)
check("thread t1 saw only its own result", seen.get("t1", ({}, None))[0] == {"thread": "t1"}, seen.get("t1"))
check("thread t2 saw only its own result", seen.get("t2", ({}, None))[0] == {"thread": "t2"}, seen.get("t2"))
check("thread t1 edits list is its own", seen.get("t1", (None, None))[1] == ["t1"], seen.get("t1"))
check("main thread untouched by worker scopes", agent._RESULT_CAPTURE.get() is None and agent._EDIT_CAPTURE.get() is None)

# ---- 7. no call site still sets/resets the vars by hand --------------- #
source = (ROOT / "benben-agent.py").read_text(encoding="utf-8")
manual = [
    line for line in source.splitlines()
    if (".set(" in line or ".reset(" in line)
    and any(v in line for v in ("_RESULT_CAPTURE", "_CHECK_CAPTURE", "_EDIT_CAPTURE", "_OUTPUT_CAPTURE"))
]
check("only _tool_capture_scope touches the tokens", all("_tool_capture_scope" not in line for line in manual) and len(manual) == 4, manual)

print()
if failures:
    print("FAILURES:", failures)
    raise SystemExit(1)
print("all tool capture scope checks passed")
