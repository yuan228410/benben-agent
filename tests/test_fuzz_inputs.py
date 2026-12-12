"""Small deterministic fuzz pass for config/permission/trace/session parsing."""
from pathlib import Path
import importlib.util
import random
import string
import sys

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("agent_fuzz_mod", ROOT / "benben-agent.py")
agent = importlib.util.module_from_spec(spec)
sys.argv = ["benben-agent.py"]
spec.loader.exec_module(agent)

failures = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else f" {detail}"))
    if not cond:
        failures.append(name)


def junk(depth=0):
    kind = random.randrange(8)
    if kind == 0:
        return None
    if kind == 1:
        return random.choice([True, False, 0, -1, 10**9, 1.5, -3.2])
    if kind == 2:
        return "".join(random.choice(string.printable) for _ in range(random.randrange(0, 40)))
    if kind == 3:
        return [junk(depth + 1) for _ in range(random.randrange(0, 5))] if depth < 3 else []
    if kind == 4:
        return {str(random.randrange(5)): junk(depth + 1) for _ in range(random.randrange(0, 5))} if depth < 3 else {}
    if kind == 5:
        return {"mode": random.choice(["ask", "auto", "read-only", "plan", "bypass", "bogus", 3, None])}
    if kind == 6:
        return {"action": random.choice(["write_file", "*", "", 1]), "decision": random.choice(["allow", "deny", "bogus", None])}
    return random.randrange(-100, 100)


random.seed(20261212)
for _ in range(250):
    raw = {key: junk() for key in random.sample([
        "permissions", "sandbox", "budget", "trace", "commands", "hooks",
        "notifications", "max_steps", "timeout", "web", "mcp",
    ], k=random.randrange(0, 11))}
    errors = []
    defaults = agent._normalize_defaults(raw, errors)
    check("normalized config remains complete", isinstance(defaults, dict) and "web" in defaults, raw)
    if not isinstance(defaults.get("permissions"), dict):
        break
    manager = agent.PermissionManager(
        defaults["permissions"].get("mode", "auto"),
        defaults["permissions"].get("rules"),
        workspace_root="/tmp",
        audit_path="/tmp/fuzz-audit.jsonl",
    )
    decision, reason = manager.decide("write_file", "x", path="/tmp/x")
    check("permission decision is valid", decision in agent.PERMISSION_DECISIONS, (decision, reason))

for _ in range(250):
    record = junk()
    if not isinstance(record, dict):
        record = {"role": "user", "content": record}
    try:
        list(agent._replay_session_records([record]))
    except Exception as exc:  # noqa: BLE001
        check("session replay tolerates junk", False, (record, exc))
        break
else:
    check("session replay tolerates junk", True)

for _ in range(250):
    value = junk()
    try:
        agent._redact_trace(value)
    except Exception as exc:  # noqa: BLE001
        check("trace redaction tolerates junk", False, (value, exc))
        break
else:
    check("trace redaction tolerates junk", True)

for _ in range(100):
    text = "".join(random.choice(string.printable + "中文") for _ in range(random.randrange(0, 500)))
    try:
        agent._acp_prompt_text(text)
        agent._tui_wrap(text, random.randrange(1, 80))
    except Exception as exc:  # noqa: BLE001
        check("text helpers tolerate junk", False, exc)
        break
else:
    check("text helpers tolerate junk", True)

print()
if failures:
    print("FAILURES: " + ", ".join(sorted(set(failures))))
    raise SystemExit(1)
print("all fuzz checks passed")
