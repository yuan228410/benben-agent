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

result = agent.prune_data_retention(
    {"trace_days": days, "checkpoint_days": days, "notification_days": days, "audit_days": days},
    now=now,
    trace_dir=traces,
    checkpoint_dir=checkpoints,
    notifications_path=notifications,
    audit_path=audit,
)
check("old trace removed", not os.path.exists(old_trace), result)
check("new trace kept", os.path.exists(new_trace), result)
check("old checkpoint removed", not os.path.exists(old_cp), result)
check("new checkpoint kept", os.path.exists(new_cp), result)
check("old checkpoint group cleaned", not os.path.isdir(os.path.join(checkpoints, "session-a")), result)
check("notification line pruned", "kind\": \"old" not in Path(notifications).read_text(encoding="utf-8") and "kind\": \"new" in Path(notifications).read_text(encoding="utf-8"), result)
check("audit line pruned", "kind\": \"old" not in Path(audit).read_text(encoding="utf-8") and "kind\": \"new" in Path(audit).read_text(encoding="utf-8"), result)
check("retention counts", result["traces"] == 1 and result["checkpoints"] == 1 and result["notifications"] == 1 and result["audit"] == 1, result)

zero = agent.prune_data_retention(
    {"trace_days": 0, "checkpoint_days": 0, "notification_days": 0, "audit_days": 0},
    now=now,
    trace_dir=traces,
    checkpoint_dir=checkpoints,
    notifications_path=notifications,
    audit_path=audit,
)
check("zero days disables cleanup", all(value == 0 for value in zero.values()), zero)

errors = []
defaults = agent._normalize_defaults({"retention": {"trace_days": 7, "audit_days": 3650}}, errors)
check("retention config normalized", defaults["retention"]["trace_days"] == 7 and defaults["retention"]["audit_days"] == 3650 and not errors, defaults)
invalid = []
agent._normalize_defaults({"retention": {"trace_days": -1, "audit_days": "x"}}, invalid)
check("invalid retention warned", len(invalid) == 2, invalid)

print()
if failures:
    print("FAILURES: " + ", ".join(failures))
    raise SystemExit(1)
print("all retention checks passed")
