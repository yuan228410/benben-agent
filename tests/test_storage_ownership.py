"""~/.benben-agent 下每一类数据都要有归属和清理路径。

问题（审出来的）：好几类数据没有主：
  * todos/、runs/<uuid>.json —— 会话级，但只在删会话时被「顺带」清（塞在名字
    不相干的 remove_session_goal 里），没有保留期；
  * images/<uuid>/ —— 会话级，删会话会清，但没有任何年龄上限；
  * plans/<uuid>.archive.json —— 删会话不清（remove_session_plan 只看
    <uuid>.json），prune_plan_files 又因为「没有 plan_result」跳过它；
  * SESSION_DIR 下直接放的散文件（config.json.before-*、tui-keys.log、
    todos/.lock、sessions/*/*.jsonl.lock）—— 没有清理入口。

结果就是这些文件会随使用无限长大、删了会话还留在盘上。

现在：
  * SESSION_ASSET_SWEEPS 是「一个会话名下有哪些派生数据」的唯一答案，四个删除
    入口都只调 remove_session_data（不再各自手抄 6 行）；
  * 三类新增保留期（session_state / images / strays）；
  * 计划归档跟着会话删、也按年龄清。

Run: python3 tests/test_storage_ownership.py
"""
from __future__ import annotations

import importlib.util
import inspect
import json
import os
import re
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
AGENT = ROOT / "benben-agent.py"
failures = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else f" {detail}"))
    if not cond:
        failures.append(name)


spec = importlib.util.spec_from_file_location("agent_storage", AGENT)
mod = importlib.util.module_from_spec(spec)
sys.argv = ["benben-agent.py"]
spec.loader.exec_module(mod)

# 整个测试在自己的目录里跑，不去碰真实 profile。
base = tempfile.mkdtemp(prefix="storage-owner-")
mod.SESSION_DIR = base
mod.SESSIONS_DIR = os.path.join(base, "sessions")
mod.TRASH_DIR = os.path.join(mod.SESSIONS_DIR, "trash")
mod.IMAGES_DIR = os.path.join(base, "images")
mod.CHECKPOINTS_DIR = os.path.join(base, "checkpoints")
mod.PLANS_DIR = os.path.join(base, "plans")
mod.GOALS_DIR = os.path.join(base, "goals")
mod.TRACE_DIR = os.path.join(base, "traces")
mod.OUTPUT_OFFLOAD_DIR = os.path.join(base, "tmp")
mod.AUDIT_DIR = os.path.join(base, "audit")
mod.NOTIFICATIONS_FILE = os.path.join(base, "notifications.jsonl")
mod._PATH_LOCK_DIR = os.path.join(base, "locks")
# 这两个是模块常量（import 时算的），测试里改 SESSION_DIR 不会带着它们走。
mod._TASK_CTX_DIR = os.path.join(base, "runs", "ctx")
mod._TRACE_FULL_DIR = os.path.join(base, "runs", "full")
mod.WORKSPACES_FILE = os.path.join(base, "workspaces.json")
mod.MODELS_FILE = os.path.join(base, "models.json")
os.makedirs(mod.SESSIONS_DIR, exist_ok=True)

ws_dir = tempfile.mkdtemp(prefix="storage-owner-ws-")
OLD = time.time() - 40 * 86400


def touch(path, content="x", age_days=None):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    Path(path).write_text(content, encoding="utf-8")
    if age_days:
        stamp = time.time() - age_days * 86400
        os.utime(path, (stamp, stamp))
    return path


print("== 1. 会话资产清单是唯一答案 ==")
names = [n for n, _ in mod.SESSION_ASSET_SWEEPS]
check("registry has every per-session kind",
      names == ["images", "offloads", "checkpoints", "traces", "plans", "goals",
                "state", "subagent_ctx"], names)
# 任何 remove_session_* 函数都必须登记在这张表里，否则就是没主的数据。
defined = {f"remove_session_{n}" for n in
           ("images", "offloads", "checkpoints", "traces", "plan", "goal", "state",
            "subagent_contexts", "data")}
registered = {
    fn.__name__ for _, fn in mod.SESSION_ASSET_SWEEPS
}
check("every per-session remover in the module is registered",
      {n for n in defined if hasattr(mod, n)} - {"remove_session_data"} <= registered,
      sorted({n for n in defined if hasattr(mod, n)} - {"remove_session_data"} - registered))

src = inspect.getsource(mod)
calls = len(re.findall(r"\bremove_session_data\(", src)) - 1   # 减掉 def 那一行
check("all four delete paths go through remove_session_data", calls == 4, calls)
for func, label in ((mod.destroy_session, "destroy_session"),
                    (mod.purge_trash, "purge_trash")):
    check(f"{label} sweeps a session's assets",
          "remove_session_data" in inspect.getsource(func))
for func, label in ((mod.trash_session, "trash_session"),
                    (mod.delete_session, "delete_session"),
                    (mod.prune_sessions, "prune_sessions")):
    body = inspect.getsource(func)
    check(f"{label} leaves assets alone (so it can be restored)",
          "remove_session_data" not in body and "remove_session_offloads" not in body)

print("== 2. remove_session_data 清掉每一种会话资产 ==")
sid = "abc00001"
session = mod.create_session("m", ws_dir, uuid=sid)
paths = {
    "todo": touch(os.path.join(base, "todos", sid + ".json"), "{}"),
    "run": touch(os.path.join(base, "runs", sid + ".json"), "{}"),
    "agents": touch(os.path.join(base, "runs", sid + ".agents.json"), "{}"),
    "ctx": touch(os.path.join(base, "runs", "ctx", sid, "ctx.json"), "{}"),
    "image": touch(os.path.join(base, "images", sid, "a.png")),
    "offload": touch(os.path.join(base, "tmp", sid, "x.out")),
    "checkpoint": touch(os.path.join(base, "checkpoints", sid, "cp")),
    "trace": touch(os.path.join(base, "traces", sid + ".jsonl")),
    "plan": touch(os.path.join(base, "plans", sid + ".json"), "{}"),
    "plan_archive": touch(os.path.join(base, "plans", sid + ".archive.json"), "{}"),
    "goal": touch(os.path.join(base, "goals", sid + ".json"), "{}"),
}
before = {k: os.path.exists(v) for k, v in paths.items()}
check("fixtures are in place", all(before.values()), before)
removed = mod.remove_session_data(sid)
left = {k: v for k, v in paths.items() if os.path.exists(v)}
check("remove_session_data clears every per-session file", not left, left)
check("it reports a count per kind", set(removed) >= {"state", "images", "plans",
                                                      "goals", "traces"},
      removed)

print("== 3. 计划归档 ==")
sid2 = "abc00002"
mod.create_session("m", ws_dir, uuid=sid2)
plan_file = touch(os.path.join(base, "plans", sid2 + ".json"), "{}")
archive_file = touch(os.path.join(base, "plans", sid2 + ".archive.json"), "{}")
mod.remove_session_plan(sid2)
check("remove_session_plan drops the plan and its archive",
      not os.path.exists(plan_file) and not os.path.exists(archive_file))
# 按年龄清：老归档该走，新归档留着
old_arch = touch(os.path.join(base, "plans", "old00001.archive.json"), "{}", age_days=40)
new_arch = touch(os.path.join(base, "plans", "new00001.archive.json"), "{}")
gone = mod.prune_plan_files(30)
check("prune_plan_files sweeps old plan archives by age",
      not os.path.exists(old_arch) and os.path.exists(new_arch), gone)

print("== 4. 保留期：todos / runs ==")
old_todo = touch(os.path.join(base, "todos", "old00002.json"), "{}", age_days=40)
new_todo = touch(os.path.join(base, "todos", "new00002.json"), "{}")
old_run = touch(os.path.join(base, "runs", "old00002.json"), "{}", age_days=40)
new_run = touch(os.path.join(base, "runs", "new00002.json"), "{}")
old_agents = touch(os.path.join(base, "runs", "old00002.agents.json"), "{}", age_days=40)
removed = mod.prune_session_state_files(30)
check("old todos are swept", not os.path.exists(old_todo), removed)
check("fresh todos are kept", os.path.exists(new_todo))
check("old run records are swept",
      not os.path.exists(old_run) and not os.path.exists(old_agents))
check("fresh run records are kept", os.path.exists(new_run))
check("retention=0 disables the sweep",
      mod.prune_session_state_files(0) == 0 and os.path.exists(new_todo))

print("== 5. 保留期：images ==")
old_img_dir = os.path.join(base, "images", "old00003")
new_img_dir = os.path.join(base, "images", "new00003")
touch(os.path.join(old_img_dir, "a.png"), age_days=40)
touch(os.path.join(new_img_dir, "a.png"))
removed = mod.prune_image_files(30)
check("an old image dir is emptied and removed",
      not os.path.exists(old_img_dir), removed)
check("a fresh image dir is kept", os.path.isdir(new_img_dir))
check("retention=0 leaves images alone", mod.prune_image_files(0) == 0
      and os.path.isdir(new_img_dir))

print("== 6. 没有主的东西：散文件 ==")
old_backup = touch(os.path.join(base, "config.json.before-restore-20260101-000000"), "{}",
                   age_days=40)
new_backup = touch(os.path.join(base, "config.json.before-restore-20261231-000000"), "{}")
old_keys_log = touch(os.path.join(base, "tui-keys.log"), "", age_days=40)
legacy_todo_lock = touch(os.path.join(base, "todos", ".lock"), "", age_days=40)
orphan_tlock = touch(os.path.join(mod.SESSIONS_DIR, "somews", "001-20260101-deadbeef.jsonl.lock"),
                     "", age_days=40)
live_tlock = touch(os.path.join(mod.SESSIONS_DIR, "somews", "002-20260101-livebeef.jsonl"),
                   "{}\n")
touch(os.path.join(mod.SESSIONS_DIR, "somews", "002-20260101-livebeef.jsonl.lock"), "",
      age_days=40)
removed = mod.prune_stray_files(30)
check("an old config backup is swept", not os.path.exists(old_backup), removed)
check("a fresh config backup is kept", os.path.exists(new_backup))
check("an old tui-keys.log is swept", not os.path.exists(old_keys_log))
check("the legacy todos/.lock is swept", not os.path.exists(legacy_todo_lock))
check("an orphan transcript lock is swept", not os.path.exists(orphan_tlock))
check("a lock next to a live transcript is kept",
      os.path.exists(live_tlock + ".lock"))

print("== 7. prune_data_retention 覆盖新三类 ==")
result = mod.prune_data_retention({
    "trace_days": 30, "checkpoint_days": 30, "notification_days": 30,
    "plan_days": 30, "goal_days": 30, "audit_days": 90, "lock_days": 30,
}, now=time.time())
for key in ("session_state", "images", "strays", "offloads", "plans", "goals",
            "traces", "checkpoints", "locks", "notifications", "audit",
            "trace_full", "subagent_ctx"):
    check(f"prune_data_retention reports {key}", key in result, sorted(result))

print("== 8. 目录跟随 SESSION_DIR（测试隔离靠它）==")
moved = tempfile.mkdtemp(prefix="storage-moved-")
saved = mod.SESSION_DIR
try:
    mod.SESSION_DIR = moved
    check("_todos_dir() follows a reassigned SESSION_DIR",
          mod._todos_dir() == os.path.join(moved, "todos"), mod._todos_dir())
    check("_todo_path() follows it too",
          mod._todo_path("deadbeef") == os.path.join(moved, "todos", "deadbeef.json"),
          mod._todo_path("deadbeef"))
    check("_runs_dir() follows it", mod._runs_dir() == os.path.join(moved, "runs"))
finally:
    mod.SESSION_DIR = saved

print("== 9. 删了会话不留孤儿 ==")
sid3 = "abc00003"
mod.create_session("m", ws_dir, uuid=sid3)
leaks = [
    touch(os.path.join(base, "todos", sid3 + ".json"), "{}"),
    touch(os.path.join(base, "runs", sid3 + ".json"), "{}"),
    touch(os.path.join(base, "plans", sid3 + ".archive.json"), "{}"),
    touch(os.path.join(base, "images", sid3, "a.png")),
]
mod.trash_session(sid3)
kept = [p for p in leaks if not os.path.exists(p)]
check("trashing keeps the assets (restore still works)", kept == [], kept)
mod.purge_trash()
still = [p for p in leaks if os.path.exists(p)]
check("purging leaves no orphans behind", still == [], still)

print()
if failures:
    print(f"FAILURES: {len(failures)}: " + "; ".join(failures))
    raise SystemExit(1)
print("all storage ownership checks passed")
