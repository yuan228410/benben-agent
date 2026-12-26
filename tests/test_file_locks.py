"""Cross-process file locks (`_path_lock`) for state files the agent rewrites.

`_lock_files` / `_transcript_lock` only serialise threads inside one process.
A CLI and the web server (or two CLIs) rewriting the same todo file, the
scheduler's tasks.json or an edited source file interleave otherwise, and a
read-modify-write loses the other side's update.

Checks:
  * two processes cannot hold `_path_lock` on one path at the same time;
  * N processes incrementing a counter through `_path_lock` lose nothing;
  * `load_schedule_tasks` / `save_schedule_tasks` take that same lock;
  * `edit_file`'s verify→write section takes it for the target file.
"""

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import threading
import time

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


if os.name == "nt":
    print("skip cross-process file lock checks on Windows (msvcrt path)")
else:
    home = tempfile.mkdtemp(prefix="path-lock-")
    env = dict(os.environ, HOME=home)

    # ---- 1. 一个进程持有期间，另一个进程拿不到 -------------------------- #
    holder_script = r"""
import importlib.util, os, sys, time
spec = importlib.util.spec_from_file_location("agent", sys.argv[1])
a = importlib.util.module_from_spec(spec); spec.loader.exec_module(a)
path = sys.argv[2]
with a._path_lock(path):
    print("held", flush=True)
    time.sleep(float(sys.argv[3]))
"""
    target = os.path.join(home, "exclusive.txt")
    holder = subprocess.Popen(
        [sys.executable, "-c", holder_script, AGENT, target, "1.0"],
        env=env, stdout=subprocess.PIPE, text=True,
    )
    check("holder started", holder.stdout.readline().strip() == "held")
    started = time.monotonic()
    with agent._path_lock(target):
        elapsed = time.monotonic() - started
    holder.wait(timeout=10)
    check("second process had to wait for the lock", elapsed >= 0.4, round(elapsed, 2))

    # ---- 2. 多进程自增不丢更新 ---------------------------------------- #
    counter_script = r"""
import importlib.util, json, os, sys
spec = importlib.util.spec_from_file_location("agent", sys.argv[1])
a = importlib.util.module_from_spec(spec); spec.loader.exec_module(a)
path = sys.argv[2]
for _ in range(25):
    with a._path_lock(path):
        data = json.load(open(path)) if os.path.exists(path) else {}
        data["n"] = data.get("n", 0) + 1
        a._atomic_write_json(path, data)
"""
    counter_path = os.path.join(home, "counter.json")
    procs = [
        subprocess.Popen([sys.executable, "-c", counter_script, AGENT, counter_path], env=env)
        for _ in range(4)
    ]
    for proc in procs:
        proc.wait(timeout=60)
    check(
        "4 processes x 25 increments lose nothing",
        json.load(open(counter_path)) == {"n": 100},
        json.load(open(counter_path)),
    )

    # ---- 3. 调度任务文件的读/重写也在这把锁里 -------------------------- #
    sched_dir = os.path.join(home, "schedules")
    os.makedirs(sched_dir, exist_ok=True)
    tasks_path = agent._schedule_tasks_path(sched_dir)
    with open(tasks_path, "w", encoding="utf-8") as handle:
        json.dump({"version": 1, "tasks": [{
            "id": "t1", "name": "one", "when": "daily 09:00", "type": "daily",
            "enabled": True, "connection": {"provider": "custom", "api_key": "secret"},
        }]}, handle)
    load_script = r"""
import importlib.util, sys, time
spec = importlib.util.spec_from_file_location("agent", sys.argv[1])
a = importlib.util.module_from_spec(spec); spec.loader.exec_module(a)
# 先报「已加载」，让父进程从这一刻起算持锁时长——import 要半秒以上，
# 拿它去喂 0.8s 的固定等待会把阻塞时间吃掉，断言变成看机器快慢。
print("ready", flush=True)
started = time.monotonic()
rows = a.load_schedule_tasks(sys.argv[2])
print(f"{time.monotonic() - started:.2f} {len(rows)}", flush=True)
"""
    with agent._path_lock(tasks_path):
        # 从另一个进程跑 load_schedule_tasks，它必须先等这把锁
        child = subprocess.Popen(
            [sys.executable, "-c", load_script, AGENT, sched_dir],
            env=env, stdout=subprocess.PIPE, text=True,
        )
        ready = child.stdout.readline().strip()
        check("child loaded before it hits the lock", ready == "ready", ready)
        started = time.monotonic()
        time.sleep(0.6)
        check("load_schedule_tasks blocked while locked", child.poll() is None)
    out = child.stdout.readline().split()
    child.wait(timeout=30)
    took = float(out[0])
    total = time.monotonic() - started
    check(
        "load_schedule_tasks waited for the lock",
        total >= 0.6 and took >= 0.4,
        f"child={took}s total={total:.2f}s",
    )
    check("load_schedule_tasks still returned the task", out[1] == "1", out)
    saved = json.load(open(tasks_path, encoding="utf-8"))
    check(
        "legacy api_key was stripped and file rewritten",
        "api_key" not in json.dumps(saved),
        json.dumps(saved)[:200],
    )

    # ---- 4. edit_file 的校验→写盘也拿这把锁 ---------------------------- #
    ws_dir = tempfile.mkdtemp(prefix="path-lock-ws-")
    ws = agent.Workspace(ws_dir, confirm=False)
    ws.permissions = agent.PermissionManager(
        "auto", workspace_root=ws_dir, audit_path=os.path.join(home, "audit.jsonl")
    )
    target = os.path.join(ws_dir, "code.txt")
    with open(target, "w", encoding="utf-8") as handle:
        handle.write("before\n")
    lock_file = agent._path_lock_file(target)
    held = threading.Event()
    release = threading.Event()

    def hold():
        with agent._path_lock(target, lock_path=lock_file):
            held.set()
            release.wait(5)

    holder_thread = threading.Thread(target=hold, daemon=True)
    holder_thread.start()
    held.wait(5)
    result = {}

    def edit():
        started = time.monotonic()
        try:
            ws.edit_file("code.txt", old_string="before", new_string="after")
            result["ok"] = True
        except Exception as exc:  # noqa: BLE001
            result["ok"] = False
            result["error"] = str(exc)
        result["elapsed"] = time.monotonic() - started

    editor = threading.Thread(target=edit, daemon=True)
    editor.start()
    time.sleep(0.5)
    check("edit_file waits for the cross-process lock", editor.is_alive())
    release.set()
    editor.join(timeout=10)
    holder_thread.join(timeout=10)
    check("edit_file completes after release", result.get("ok") is True, result)
    check(
        "edit_file wrote while the lock was held",
        open(target, encoding="utf-8").read() == "after\n",
    )

    # ---- 5. 同一线程嵌套同一把锁不能卡死 -------------------------------- #
    # flock is per open file description: before _PATH_LOCKS_HELD existed, a
    # helper that locked internally and was called from inside another locked
    # section opened a second handle and blocked on its own lock forever.
    nested_target = os.path.join(home, "nested.json")
    nested_done = threading.Event()
    nested_result = {}

    def nested():
        try:
            lock_file = agent._path_lock_file(nested_target)
            with agent._path_lock(nested_target, lock_path=lock_file):
                with agent._path_lock(nested_target, lock_path=lock_file):
                    nested_result["depth2"] = True
                nested_result["depth1"] = True
            nested_result["ok"] = True
        except Exception as exc:  # noqa: BLE001
            nested_result["error"] = repr(exc)
        finally:
            nested_done.set()

    nested_thread = threading.Thread(target=nested, daemon=True)
    nested_thread.start()
    finished = nested_done.wait(5)
    check("nested _path_lock on the same path returns", finished)
    check("nested _path_lock reached both depths", nested_result.get("ok") is True, nested_result)
    # After the outer lock is released another thread must be able to take it.
    with agent._path_lock(nested_target, lock_path=agent._path_lock_file(nested_target)):
        check("lock is free again after nested exit", True)
    # A *different* path inside the outer lock is a separate lock (no deadlock
    # either, and it must not be mistaken for the same one).
    other_target = os.path.join(home, "other.json")
    with agent._path_lock(nested_target, lock_path=agent._path_lock_file(nested_target)):
        with agent._path_lock(other_target, lock_path=agent._path_lock_file(other_target)):
            check("different path inside outer lock is independent", True)

print()
if failures:
    print("FAILURES:", failures)
    raise SystemExit(1)
print("all path lock checks passed")
