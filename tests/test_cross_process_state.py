"""Cross-process read-modify-write on the three state files sessions share.

`test_file_locks.py` proves `_path_lock` itself is exclusive. This file proves
the *callers* that used to skip it now go through it, with real processes:

  * `MemoryService.remember` — two processes appending at once must leave one
    copy of every entry (the duplicate check reads the file, so without the
    file lock both sides can pass it and write twice).
  * `_update_workspaces` — the classic lost update: each side loads the table,
    adds its own key, saves. Without the lock the second save drops the first
    side's keys.
  * `create_session` — sequence numbers are scanned, not allocated; two
    processes scanning at once hand out the same number. `O_EXCL` keeps the
    files apart but the numbering (and the sidebar order) goes wrong.
  * `compact_memory` — a `remember` that lands while the model is summarising
    must make the compaction skip instead of overwriting the new entry.
"""

import glob
import importlib.util
import json
import os
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
AGENT = os.path.join(ROOT, "benben-agent.py")
spec = importlib.util.spec_from_file_location("agent", AGENT)
agent = importlib.util.module_from_spec(spec)
spec.loader.exec_module(agent)

failures = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else f"  {detail}"))
    if not cond:
        failures.append(name)


def run_children(script, base, count=2):
    """Start `count` copies of `script` against the same base dir; return exit codes."""
    procs = [
        subprocess.Popen(
            [sys.executable, "-c", script, AGENT, base, str(os.getpid() + i)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        for i in range(count)
    ]
    codes = []
    for proc in procs:
        _out, err = proc.communicate(timeout=120)
        codes.append(proc.returncode)
        if proc.returncode != 0:
            print("child stderr:", err[-600:])
    return codes


PREAMBLE = r"""
import importlib.util, os, sys, json
spec = importlib.util.spec_from_file_location("agent", sys.argv[1])
a = importlib.util.module_from_spec(spec); spec.loader.exec_module(a)
base, tag = sys.argv[2], sys.argv[3]
a.SESSION_DIR = base
a._PATH_LOCK_DIR = os.path.join(base, "locks")
a.SESSIONS_DIR = os.path.join(base, "sessions")
a.TRASH_DIR = os.path.join(base, "trash")
"""

if os.name == "nt":
    print("skip cross-process state checks on Windows (msvcrt path)")
else:
    N = 40

    # ---- 1. remember: 2 x N concurrent appends, no duplicates ------------- #
    remember_script = PREAMBLE + r"""
svc = a.MemoryService(type("C", (), {"model": "m"})(), base_dir=os.path.join(base, "mem"))
for i in range(40):
    svc.remember(f"item {tag} {i}")
"""
    base = tempfile.mkdtemp(prefix="xproc-mem-")
    codes = run_children(remember_script, base)
    check("remember children exited cleanly", codes == [0, 0], codes)
    lines = [
        line for line in open(os.path.join(base, "mem", "MEMORY.md"), encoding="utf-8")
        if line.startswith("- [")
    ]
    texts = [line.split("] ", 1)[-1].strip() for line in lines]
    check(f"remember kept all {2 * N} entries", len(lines) == 2 * N, len(lines))
    check("remember wrote no duplicate entry", len(set(texts)) == len(texts),
          len(texts) - len(set(texts)))

    # ---- 2. workspaces table: 2 x N adds, nothing lost ------------------- #
    workspaces_script = PREAMBLE + r"""
a.WORKSPACES_FILE = os.path.join(base, "workspaces.json")
for i in range(40):
    key = f"/ws/{tag}/{i}"
    a._update_workspaces(lambda rows, key=key: rows.__setitem__(key, {"name": key}))
"""
    base = tempfile.mkdtemp(prefix="xproc-ws-")
    codes = run_children(workspaces_script, base)
    check("_update_workspaces children exited cleanly", codes == [0, 0], codes)
    rows = json.load(open(os.path.join(base, "workspaces.json"), encoding="utf-8"))["workspaces"]
    check(f"workspaces table has all {2 * N} keys", len(rows) == 2 * N, len(rows))

    # ---- 3. create_session: 2 x N sessions, unique sequence numbers ------ #
    session_script = PREAMBLE + r"""
for i in range(40):
    a.create_session("m", workspace=base)
"""
    base = tempfile.mkdtemp(prefix="xproc-sess-")
    codes = run_children(session_script, base)
    check("create_session children exited cleanly", codes == [0, 0], codes)
    files = glob.glob(os.path.join(base, "sessions", "**", "*.jsonl"), recursive=True)
    seqs = [int(os.path.basename(path).split("-")[0]) for path in files]
    check(f"create_session made {2 * N} files", len(files) == 2 * N, len(files))
    check("create_session sequence numbers are unique", len(set(seqs)) == len(seqs),
          f"{len(seqs) - len(set(seqs))} duplicates")
    check("sequence numbers run 1..N with no gaps", sorted(seqs) == list(range(1, 2 * N + 1)),
          (min(seqs), max(seqs)))

    # ---- 4. compact_memory skips when the file changed mid-summary ------- #
    base = tempfile.mkdtemp(prefix="xproc-compact-")
    agent.SESSION_DIR = base
    agent._PATH_LOCK_DIR = os.path.join(base, "locks")
    memory = agent.MemoryService(
        type("C", (), {"model": "m"})(), base_dir=os.path.join(base, "mem")
    )
    os.makedirs(os.path.join(base, "mem"), exist_ok=True)
    with open(memory.memory_path, "w", encoding="utf-8") as handle:
        handle.write(
            "# 长期记忆\n\n"
            + "".join(f"- [2026-01-01] entry {i}\n" for i in range(10))
        )

    class SummaryClient:
        """Stands in for the model; appends an entry *while* summarising."""

        last_usage = {}
        last_finish_reason = "stop"
        last_reasoning_ignored = False

        def chat(self, messages, tools):
            with open(memory.memory_path, "a", encoding="utf-8") as handle:
                handle.write("- [2026-01-02] sneaked in during compaction\n")
            return {"role": "assistant", "content": "- [2026-01-01] merged a b c\n"}

    memory._make_client = lambda: SummaryClient()
    stats = memory.compact_memory(keep_recent=2)
    check("compaction reported skipped", stats.get("skipped") is True, stats)
    check("compaction explained why", stats.get("reason") == "memory changed while compacting", stats)
    check("compaction did not claim a merge", stats.get("merged") == 0 and stats.get("after") == 10, stats)
    check("compaction left no backup", not stats.get("backup"), stats)
    final = open(memory.memory_path, encoding="utf-8").read()
    check("the entry written during compaction survived", "sneaked in during compaction" in final)
    check("the file was not rewritten with the merged summary", "merged a b c" not in final)
    check("all original entries still present", final.count("- [2026-01-01] entry ") == 10)

    # A quiet compaction (nothing interferes) still works end to end.
    class QuietClient:
        last_usage = {}
        last_finish_reason = "stop"
        last_reasoning_ignored = False

        def chat(self, messages, tools):
            return {"role": "assistant", "content": "- [2026-01-01] merged a b c\n"}

    memory._make_client = lambda: QuietClient()
    stats = memory.compact_memory(keep_recent=2)
    check("undisturbed compaction succeeds", stats.get("skipped") is False, stats)
    check("undisturbed compaction reports merged/after", stats.get("merged") == 1 and stats.get("after") == 3, stats)
    check("undisturbed compaction made a backup", bool(stats.get("backup")), stats)

print()
if failures:
    print("FAILURES:", failures)
    raise SystemExit(1)
print("all cross-process state checks passed")
