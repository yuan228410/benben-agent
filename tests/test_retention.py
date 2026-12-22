"""Age-based cleanup for trace, checkpoint, notification and audit data."""
from pathlib import Path
import importlib.util
import json
import os
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("agent_retention_mod", ROOT / "benben-agent.py")
agent = importlib.util.module_from_spec(spec)
sys.argv = ["benben-agent.py"]
spec.loader.exec_module(agent)

failures = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else f" {detail}"))
    if not cond:
        failures.append(name)


now = time.time()
days = 30
old = now - (days + 2) * 86400
new = now - 3600
root = tempfile.mkdtemp(prefix="retention-")
traces = os.path.join(root, "traces")
checkpoints = os.path.join(root, "checkpoints")
os.makedirs(traces)
os.makedirs(os.path.join(checkpoints, "session-a"))
os.makedirs(os.path.join(checkpoints, "session-b"))

old_trace = os.path.join(traces, "old.jsonl")
new_trace = os.path.join(traces, "new.jsonl")
Path(old_trace).write_text('{"event":"x"}\n', encoding="utf-8")
Path(new_trace).write_text('{"event":"y"}\n', encoding="utf-8")
os.utime(old_trace, (old, old))

old_cp = os.path.join(checkpoints, "session-a", "old.bak")
new_cp = os.path.join(checkpoints, "session-b", "new.bak")
Path(old_cp).write_text("old", encoding="utf-8")
Path(new_cp).write_text("new", encoding="utf-8")
os.utime(old_cp, (old, old))

notifications = os.path.join(root, "notifications.jsonl")
audit = os.path.join(root, "audit.jsonl")
for path, label in ((notifications, "notification"), (audit, "audit")):
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(json.dumps({"time": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(old)), "kind": "old"}) + "\n")
        handle.write(json.dumps({"time": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(new)), "kind": "new"}) + "\n")

plans = os.path.join(root, "plans")
os.makedirs(plans, exist_ok=True)
goals = os.path.join(root, "goals")
os.makedirs(goals, exist_ok=True)
locks = os.path.join(root, "locks")
os.makedirs(locks, exist_ok=True)
old_lock = os.path.join(locks, "aaaa000000000000.lock")
new_lock = os.path.join(locks, "bbbb111111111111.lock")
held_lock = os.path.join(locks, "cccc222222222222.lock")
for path, stamp in ((old_lock, old), (new_lock, new), (held_lock, old)):
    Path(path).write_text("", encoding="utf-8")
    os.utime(path, (stamp, stamp))
# 正被持有的锁文件不能删：把别人拿在手里的锁删掉，后来的进程会拿到新
# inode，互斥直接失效。先把它锁住，再看清理会不会动它。
held_handle = None
if os.name != "nt":
    import fcntl
    held_handle = open(held_lock, "r+b")
    fcntl.flock(held_handle, fcntl.LOCK_EX)
old_plan = os.path.join(plans, "aabbccdd.json")
old_pending_plan = os.path.join(plans, "11223344.json")
new_plan = os.path.join(plans, "55667788.json")
for path, status, stamp in (
    (old_plan, "completed", old),
    (old_pending_plan, "submitted", old),
    (new_plan, "failed", new),
):
    with open(path, "w", encoding="utf-8") as handle:
        json.dump({"version": 1, "plan_mode": False, "plan_guard": "deny",
                   "plan_result": {"status": status, "execution": None}}, handle)
    os.utime(path, (stamp, stamp))

old_goal = os.path.join(goals, "aabbccdd.json")
old_active_goal = os.path.join(goals, "11223344.json")
new_goal = os.path.join(goals, "55667788.json")
for path, status, stamp in (
    (old_goal, "completed", old),
    (old_active_goal, "active", old),
    (new_goal, "cancelled", new),
):
    with open(path, "w", encoding="utf-8") as handle:
        json.dump({"version": 1, "goal": {"status": status, "objective": "x"}}, handle)
    os.utime(path, (stamp, stamp))

result = agent.prune_data_retention(
    {"trace_days": days, "checkpoint_days": days, "notification_days": days,
     "plan_days": days, "goal_days": days, "audit_days": days, "lock_days": days},
    now=now,
    trace_dir=traces,
    checkpoint_dir=checkpoints,
    notifications_path=notifications,
    audit_path=audit,
    plans_dir=plans,
    goals_dir=goals,
    lock_dir=locks,
)
check("old trace removed", not os.path.exists(old_trace), result)
check("new trace kept", os.path.exists(new_trace), result)
check("old checkpoint removed", not os.path.exists(old_cp), result)
check("new checkpoint kept", os.path.exists(new_cp), result)
check("old checkpoint group cleaned", not os.path.isdir(os.path.join(checkpoints, "session-a")), result)
check("notification line pruned", "kind\": \"old" not in Path(notifications).read_text(encoding="utf-8") and "kind\": \"new" in Path(notifications).read_text(encoding="utf-8"), result)
check("audit line pruned", "kind\": \"old" not in Path(audit).read_text(encoding="utf-8") and "kind\": \"new" in Path(audit).read_text(encoding="utf-8"), result)
check("retention counts", result["traces"] == 1 and result["checkpoints"] == 1 and result["notifications"] == 1 and result["audit"] == 1 and result["plans"] == 1 and result["goals"] == 1, result)
check("old lock file removed", not os.path.exists(old_lock), result)
check("new lock file kept", os.path.exists(new_lock), result)
check("lock count reported", result["locks"] == 1, result)
if held_handle is not None:
    check("held lock file is not removed", os.path.exists(held_lock), result)
    import fcntl as _fcntl
    _fcntl.flock(held_handle, _fcntl.LOCK_UN)
    held_handle.close()
check("old terminal plan removed", not os.path.exists(old_plan), result)
check("old pending plan kept", os.path.exists(old_pending_plan), result)
check("new terminal plan kept", os.path.exists(new_plan), result)
check("old completed goal removed", not os.path.exists(old_goal), result)
check("old active goal kept", os.path.exists(old_active_goal), result)
check("new terminal goal kept", os.path.exists(new_goal), result)

zero = agent.prune_data_retention(
    {"trace_days": 0, "checkpoint_days": 0, "notification_days": 0,
     "plan_days": 0, "goal_days": 0, "audit_days": 0, "lock_days": 0},
    now=now,
    trace_dir=traces,
    checkpoint_dir=checkpoints,
    notifications_path=notifications,
    audit_path=audit,
    plans_dir=plans,
    goals_dir=goals,
    lock_dir=locks,
)
check("zero days disables cleanup", all(value == 0 for value in zero.values()), zero)

errors = []
defaults = agent._normalize_defaults({"retention": {"trace_days": 7, "goal_days": 3650, "audit_days": 3650}}, errors)
check("retention config normalized", defaults["retention"]["trace_days"] == 7 and defaults["retention"]["goal_days"] == 3650 and defaults["retention"]["audit_days"] == 3650 and not errors, defaults)
invalid = []
agent._normalize_defaults({"retention": {"trace_days": -1, "audit_days": "x"}}, invalid)
check("invalid retention warned", len(invalid) == 2, invalid)

print()
if failures:
    print("FAILURES: " + ", ".join(failures))
    raise SystemExit(1)
print("all retention checks passed")
