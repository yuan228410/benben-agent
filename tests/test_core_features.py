"""Core 0.66 features: permissions, sandbox, budget, events, trace,
custom commands, hooks, notifications, rewind and tool search."""
from pathlib import Path
import importlib.util
import json
import os
import shlex
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("agent_core_mod", ROOT / "benben-agent.py")
agent = importlib.util.module_from_spec(spec)
sys.argv = ["benben-agent.py"]
spec.loader.exec_module(agent)

failures = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else f" {detail}"))
    if not cond:
        failures.append(name)


# ---------- permission manager ----------
tmp = tempfile.mkdtemp(prefix="core-features-")
audit = os.path.join(tmp, "audit.jsonl")
manager = agent.PermissionManager(
    "ask",
    [
        {"action": "write_file", "path": "*.pem", "decision": "deny"},
        {"action": "run_command", "pattern": "ls*", "decision": "allow"},
    ],
    workspace_root=tmp,
    audit_path=audit,
)
decision, reason = manager.decide("write_file", "secret.pem", path="/x/secret.pem")
check("deny rule wins", decision == "deny", reason)
decision, reason = manager.decide("run_command", "ls -la", read_only=True)
check("slash-less allow pattern still matches", decision == "allow", reason)
decision, reason = manager.decide("write_file", "notes.txt", path="/x/notes.txt")
check("ask mode asks for writes", decision == "ask", reason)
decision, reason = manager.decide("read_file", "notes.txt", read_only=True)
check("ask mode allows reads", decision == "allow", reason)
read_only_manager = agent.PermissionManager("read-only", workspace_root=tmp, audit_path=audit)
decision, reason = read_only_manager.decide("write_file", "x", path="/x")
check("read-only mode denies writes", decision == "deny", reason)
bypass = agent.PermissionManager("bypass", [{"action": "*", "decision": "deny"}], workspace_root=tmp, audit_path=audit)
decision, reason = bypass.decide("write_file", "x", path="/x")
check("bypass still honours deny rules", decision == "deny", reason)
check("permission decisions audited", os.path.isfile(audit) and "write_file" in Path(audit).read_text(encoding="utf-8"))


# ---------- sandbox ----------
original_available = agent._sandbox_backend_available
try:
    agent._sandbox_backend_available = lambda name: False
    runner = agent.SandboxRunner("bwrap", workspace_root=tmp)
    check("missing backend fails closed", runner.backend() == "")
    try:
        runner.wrap(["echo", "x"], tmp)
        fail_open = False
    except agent.ToolError:
        fail_open = True
    check("missing backend raises", fail_open)
    permissive = agent.SandboxRunner("bwrap", workspace_root=tmp, allow_unsandboxed=True)
    check("explicit unsandboxed opt-in", permissive.wrap(["echo", "x"], tmp) == ["echo", "x"])
finally:
    agent._sandbox_backend_available = original_available
off = agent.SandboxRunner("off", workspace_root=tmp)
check("off mode wraps nothing", off.wrap(["echo", "x"], tmp) == ["echo", "x"])
available = agent.SandboxRunner("bwrap", workspace_root=tmp, network=False)
if available.backend() == "bwrap":
    wrapped = available.wrap(["echo", "x"], tmp)
    check("bwrap wrapper built", wrapped[0] == "bwrap" and "--unshare-all" in wrapped and "--share-net" not in wrapped)
    check("workspace bind added", "--bind" in wrapped)
else:
    print("skip bwrap wrapper (backend unavailable)")


# ---------- budget ----------
budget = agent.TurnBudget(max_seconds=10, max_tool_calls=2, max_model_calls=1)
check("first model call fits", budget.check_model() is None)
check("second model call blocked", "model-call" in (budget.check_model() or ""))
check("first tool fits", budget.check_tools(1) is None)
budget.consume_tools(1)
check("second tool fits", budget.check_tools(1) is None)
budget.consume_tools(1)
check("third tool blocked", "tool-call" in (budget.check_tools(1) or ""))

# ---------- long-running reminders ----------
check("budget defaults time unlimited", agent.TURN_BUDGET_DEFAULTS["max_seconds"] == 0, agent.TURN_BUDGET_DEFAULTS)
check("budget defaults tool calls 1000", agent.TURN_BUDGET_DEFAULTS["max_tool_calls"] == 1000, agent.TURN_BUDGET_DEFAULTS)
rb = agent.TurnBudget()
rb.started -= 299.5
check("no reminder before 300s", rb.take_reminder() == "")
rb.started -= 0.6
first = rb.take_reminder()
check("first reminder at 300s", "reminder 1" in first and "only a reminder" in first, first)
check("reminder not repeated at same step", rb.take_reminder() == "")
rb.started -= 449.3
check("no reminder before 750s", rb.take_reminder() == "")
rb.started -= 0.7
second = rb.take_reminder()
check("second reminder at 750s", "reminder 2" in second and "750s" in second, second)
rb.started -= 674.3
check("no reminder before 1425s", rb.take_reminder() == "")
rb.started -= 0.7
third = rb.take_reminder()
check("third reminder at 1425s", "reminder 3" in third and "1425s" in third, third)
check("unlimited time never expires", rb.expired() is None)
lb = agent.TurnBudget(max_seconds=100)
lb.started -= 69.5
check("no lead reminder yet", lb.take_reminder() == "")
lb.started -= 0.6
lead = lb.take_reminder()
check("lead reminder 30s before limit", "30s remain" in lead and "100s" in lead and "reminder 1" not in lead, lead)
check("lead reminder sent once", lb.take_reminder() == "")
check("no expiry before limit", lb.expired() is None)
lb.started -= 30.1
check("time limit still expires", "time budget of 100s exceeded" in (lb.expired() or ""), lb.expired())
cb = agent.TurnBudget(max_seconds=780)
cb.started -= 750.1
combined = cb.take_reminder()
check("coinciding reminder sends one message", combined.count("[time]") == 2 and "30s remain" in combined and "750s" in combined, combined)


# ---------- tool outcome ----------
outcome = agent.ToolOutcome("ok", {"x": 1}, duration_ms=12.5)
check("tool outcome ok", outcome.ok and outcome.text == "ok" and outcome.duration_ms == 12.5)
outcome = agent.ToolOutcome("bad", error="boom")
check("tool outcome error", not outcome.ok and outcome.error == "boom")


# ---------- event bus and trace redaction ----------
events = agent.EventBus()
seen = []
events.subscribe(lambda event: seen.append(event.name))
events.subscribe(lambda event: (_ for _ in ()).throw(RuntimeError("subscriber bug")))
events.emit("hello", {"text": "x"})
check("event delivered despite bad subscriber", seen == ["hello"])
trace_dir = os.path.join(tmp, "traces")
trace = agent.TraceSink("demo", trace_dir)
trace.record({"event": "tool", "data": {"api_key": "sk-secret", "output": "fine"}})
trace_text = Path(trace.path).read_text(encoding="utf-8")
check("trace writes jsonl", '"event": "tool"' in trace_text)
check("trace redacts secrets", "sk-secret" not in trace_text and "<redacted>" in trace_text)
check("trace file mode 0600", (os.stat(trace.path).st_mode & 0o777) == 0o600)


# ---------- custom commands ----------
commands_dir = os.path.join(tmp, "commands")
os.makedirs(commands_dir)
Path(commands_dir, "review.md").write_text(
    "---\ndescription: Review code\n---\nLook at $WORKSPACE for $ARGUMENTS\n",
    encoding="utf-8",
)
store = agent.CommandStore(tmp, directories=[commands_dir])
rendered = store.render("review", "src/app.py", "abc12345")
check("custom command discovered", rendered is not None and rendered["name"] == "review")
check("custom command expands template", "src/app.py" in rendered["prompt"] and tmp in rendered["prompt"])
check("custom command list", "/review" in store.list_text())


# ---------- hooks ----------
hook = agent.HookManager(
    [{"event": "pre_tool", "command": "printf hook-ok", "block": True}],
    root=tmp,
)
failures_list = hook.run("pre_tool", {"name": "read_file"})
check("successful hook does not fail", failures_list == [])
bad_hook = agent.HookManager(
    [{"event": "pre_tool", "command": "printf nope >&2; exit 3", "block": True}],
    root=tmp,
)
bad = bad_hook.run("pre_tool", {"name": "write_file"})
check("failing hook reported", len(bad) == 1 and bad[0][2] == 3 and "nope" in bad[0][1])


# ---------- notifications ----------
notify_path = os.path.join(tmp, "notifications.jsonl")
notifier = agent.Notifier(enabled=True, desktop=False, min_seconds=0, path=notify_path)
check("notifier writes", notifier.notify("done", "body", kind="turn") is True)
check("notification persisted", "done" in Path(notify_path).read_text(encoding="utf-8"))
check("notification status", "notifications: log-only" in notifier.status_text())

# ---------- 完成通知的提示音（notifications.sound，默认开） ----------
import sys as _sys


def _desktop_cmds(platform, sound):
    n = agent.Notifier(enabled=True, desktop=True, sound=sound, min_seconds=0, path=notify_path)
    real = _sys.platform
    _sys.platform = platform
    try:
        return n._desktop_commands("done", "body")
    finally:
        _sys.platform = real


_sound_off_linux = _desktop_cmds("linux", False)
_sound_on_linux = _desktop_cmds("linux", True)
check("linux 关提示音只发通知", [c[0] for c in _sound_off_linux] == ["notify-send"], _sound_off_linux)
check(
    "linux 开提示音多一个播放器候选",
    [c[0] for c in _sound_on_linux][1:] == ["canberra-gtk-play", "paplay", "aplay"],
    _sound_on_linux,
)
check(
    "macOS 开提示音带 sound name",
    "sound name" in _desktop_cmds("darwin", True)[0][2],
    _desktop_cmds("darwin", True),
)
check(
    "macOS 关提示音不带 sound name",
    "sound name" not in _desktop_cmds("darwin", False)[0][2],
    _desktop_cmds("darwin", False),
)
_win_off = _desktop_cmds("win32", False)[0][-1]
_win_on = _desktop_cmds("win32", True)[0][-1]
check("Windows 关提示音加 silent audio", "silent" in _win_off, _win_off)
check(
    "Windows 开提示音显式指定默认音",
    "ms-winsoundevent:Notification.Default" in _win_on and "silent" not in _win_on,
    _win_on,
)
_loud = agent.Notifier(enabled=True, desktop=True, sound=True, min_seconds=0, path=notify_path)
check("status_text 标明有没有提示音", "+sound" in _loud.status_text(), _loud.status_text())


# ---------- config normalization ----------
errors = []
defaults = agent._normalize_defaults({
    "permissions": {"mode": "read-only", "rules": [{"action": "write_file", "decision": "deny"}]},
    "sandbox": {"mode": "auto", "network": False, "writable_roots": ["/tmp/ok"]},
    "budget": {"max_seconds": 30, "max_tool_calls": 4},
    "trace": {"enabled": True},
    "commands": {"enabled": False},
    "hooks": {"enabled": True, "hooks": [{"event": "pre_tool", "command": "true", "block": True}]},
    "notifications": {"enabled": True, "desktop": False, "min_seconds": 12},
}, errors)
check("config permissions normalized", defaults["permissions"]["mode"] == "read-only" and not errors, errors)
check("config sandbox normalized", defaults["sandbox"]["mode"] == "auto" and defaults["sandbox"]["network"] is False)
check("config sandbox on_denial", defaults["sandbox"]["on_denial"] == "ask", defaults["sandbox"])
check("config budget normalized", defaults["budget"]["max_seconds"] == 30 and defaults["budget"]["max_tool_calls"] == 4)
check("config hooks normalized", defaults["hooks"]["enabled"] is True and len(defaults["hooks"]["hooks"]) == 1)
check("config notifications normalized", defaults["notifications"]["min_seconds"] == 12.0)
invalid_errors = []
agent._normalize_defaults({"permissions": {"mode": "bogus"}}, invalid_errors)
check("invalid permission mode warned", any("permissions.mode" in item for item in invalid_errors), invalid_errors)
_default_sound = agent.default_settings()["notifications"]["sound"]
check("提示音默认开", _default_sound is True, _default_sound)
_sound_errors = []
_sound_off = agent._normalize_defaults(
    {"notifications": {"sound": False}}, _sound_errors
)["notifications"]["sound"]
check("sound=false 能正常读入", _sound_off is False and not _sound_errors, (_sound_off, _sound_errors))
_bad_sound = []
agent._normalize_defaults({"notifications": {"sound": "bogus"}}, _bad_sound)
check(
    "非布尔的 sound 会警告",
    any("notifications.sound" in item for item in _bad_sound),
    _bad_sound,
)


# ---------- tool search and structured dispatch ----------
workspace = agent.Workspace(tmp)
workspace.permissions = agent.PermissionManager("auto", workspace_root=tmp, audit_path=audit)
text = workspace.search_tools("read file")
check("tool search finds read_file", "read_file" in text)
outcome = workspace.run_tool("list_dir", {"path": "."})
check("workspace.run_tool returns outcome", isinstance(outcome, agent.ToolOutcome) and outcome.ok)
bad_outcome = workspace.run_tool("no_such_tool", {})
check("unknown tool becomes structured error", not bad_outcome.ok and "unknown tool" in bad_outcome.text)


# ---------- rewind / replay ----------
messages = [
    {"role": "system", "content": "s"},
    {"role": "user", "content": "one"},
    {"role": "assistant", "content": "a1"},
    {"role": "user", "content": "two"},
    {"role": "assistant", "content": "a2"},
]
tail = agent._rewind_tail(messages, 1)
check("rewind keeps last user turn", tail and tail[0]["content"] == "two" and tail[-1]["content"] == "a2")
records = [
    {"role": "user", "content": "old"},
    {"_type": "rewind", "turn": 0},
    {"role": "user", "content": "new"},
    {"role": "assistant", "content": "answer"},
]
loaded = agent._replay_session_records(records)
check("rewind marker resets replay", [m["content"] for m in loaded] == ["new", "answer"])
check("acp prompt accepts text blocks", agent._acp_prompt_text([{"type": "text", "text": "hi"}]) == "hi")
block = agent._replay_block("agent> ", "第一行\n第二行", color=False)
check(
    "replay continuation is a two-space indent",
    block.splitlines()[1].startswith("  ") and not block.splitlines()[1].startswith("       "),
    repr(block),
)

# ---------- ACP over real stdio ----------
acp_home = tempfile.mkdtemp(prefix="acp-home-")
requests = [
    {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
    {"jsonrpc": "2.0", "id": 2, "method": "session/new", "params": {}},
    {"jsonrpc": "2.0", "id": 3, "method": "shutdown", "params": {}},
]
env = dict(os.environ, HOME=acp_home, BENBEN_CONFIG=os.path.join(acp_home, "config.json"))
result = subprocess.run(
    [sys.executable, str(ROOT / "benben-agent.py"), "--no-config", "--no-env", "--acp"],
    input="\n".join(json.dumps(item) for item in requests) + "\n",
    text=True,
    encoding="utf-8",
    errors="replace",
    capture_output=True,
    env=env,
    timeout=30,
)
responses = []
for line in result.stdout.splitlines():
    try:
        item = json.loads(line)
    except json.JSONDecodeError:
        continue
    if isinstance(item, dict) and item.get("id") is not None:
        responses.append(item)
by_id = {item["id"]: item for item in responses}
check("acp initialize responds", 1 in by_id and by_id[1].get("result", {}).get("protocolVersion") == 1, responses)
check("acp session/new returns id", 2 in by_id and bool(by_id[2].get("result", {}).get("sessionId")), responses)
check("acp shutdown responds", 3 in by_id and by_id[3].get("result") == {}, responses)


# ---------- sandbox backend unavailable: ask / deny ----------
workspace = agent.Workspace(tmp, confirm=False, allow_shell=True)
workspace.permissions = agent.PermissionManager("auto", workspace_root=tmp, audit_path=audit)
workspace.sandbox = agent.SandboxRunner("seatbelt", workspace_root=tmp, allow_unsandboxed=False)
approval_calls = []

def approve_run(action, detail):
    approval_calls.append((action, detail))
    return True

workspace.approval_handler = approve_run
out = workspace.run_command("echo sandbox-escalated", timeout_seconds=5)
check("sandbox escalation asks before running", approval_calls and approval_calls[-1][0] == "sandbox_escalation", approval_calls)
check("sandbox escalation runs when approved", "sandbox-escalated" in out, out)
approval_calls.clear()
def reject_run(action, detail):
    approval_calls.append((action, detail))
    return False

workspace.approval_handler = reject_run
try:
    workspace.run_command("echo sandbox-denied", timeout_seconds=5)
    denied = False
except agent.ToolError as exc:
    denied = "command not run" in str(exc)
check(
    "sandbox escalation denies when rejected",
    denied and bool(approval_calls) and approval_calls[-1][0] == "sandbox_escalation",
    approval_calls,
)
try:
    denied = False
    workspace.sandbox = agent.SandboxRunner("seatbelt", workspace_root=tmp)
    workspace.permissions = agent.PermissionManager("auto", workspace_root=tmp, audit_path=audit)
    workspace.approval_handler = None
    workspace.run_command("echo no-approver", timeout_seconds=5)
except agent.ToolError as exc:
    denied = "command not run" in str(exc)
check("sandbox escalation fails closed without approver", denied)

# ---------- sandbox on-denial: ask, retry once, audit ----------
check("denial marker helper", agent._sandbox_denial_marker("", "Read-only file system", 1))
check("denial marker ignores success", not agent._sandbox_denial_marker("", "Network is unreachable", 0))
if agent.SandboxRunner("auto", workspace_root=tmp).backend() == "bwrap":
    outside_dir = tempfile.mkdtemp(prefix="sandbox-denial-outside-")
    target = os.path.join(outside_dir, "retry.txt")
    denial_ws = agent.Workspace(tmp, confirm=False, allow_shell=True)
    denial_ws.permissions = agent.PermissionManager("auto", workspace_root=tmp, audit_path=audit)
    denial_ws.sandbox = agent.SandboxRunner(
        "bwrap", workspace_root=tmp, on_denial="ask"
    )
    calls = []
    denial_ws.approval_handler = lambda action, detail: (calls.append(action), True)[1]
    out = denial_ws.run_command("touch " + shlex.quote(target), timeout_seconds=10)
    check("sandbox denial asks", "sandbox_denial" in calls, calls)
    check("approved retry actually ran", os.path.exists(target), out)
    if os.path.exists(target):
        os.unlink(target)
    calls.clear()
    denial_ws.approval_handler = lambda action, detail: (calls.append(action), False)[1]
    out = denial_ws.run_command("touch " + shlex.quote(target), timeout_seconds=10)
    check("declined denial asks", "sandbox_denial" in calls, calls)
    check("declined retry did not run", not os.path.exists(target), out)
else:
    print("skip sandbox denial retry (bwrap unavailable)")

print()
# _file_version 只吞 FileNotFoundError 时，PermissionError 会穿透把本来要报的
# 错误盖掉（read_files 那种按路径循环的调用整批中断）。
from unittest.mock import patch as _patch  # noqa: E402

with _patch.object(agent.os, "stat", side_effect=PermissionError("denied")):
    check("_file_version swallows OSError", agent._file_version("/nope") is None)
check("_file_version still returns a tuple for a real file", agent._file_version(agent.__file__) is not None)

# shell=… 的别名不能再静默：Windows 上 bash 就是 git-bash，结果里要有 [note]。
_alias_ws = agent.Workspace(tmp, confirm=False, allow_shell=True)
_real_shell = _alias_ws.shell_state.current
_fake_alias = agent.ShellInfo(
    path=_real_shell.path, name="git-bash", kind=_real_shell.kind
)
_orig_select_shell = agent.select_shell
agent.select_shell = lambda preference, **kw: (_fake_alias, [_fake_alias])
try:
    _alias_out = _alias_ws.run_command("echo alias-note", timeout_seconds=10, shell="bash")
finally:
    agent.select_shell = _orig_select_shell
check("shell 别名会出 [note]", "[note] shell=bash" in _alias_out and "git-bash" in _alias_out,
      _alias_out[:200])
check("shell 别名仍然照常执行", "alias-note" in _alias_out, _alias_out[:200])
# 传路径（不是别名）不该冒出这条 note
_path_out = _alias_ws.run_command("echo no-note", timeout_seconds=10, shell=_real_shell.path)
check("传 shell 路径时不报别名 note", "[note] shell=" not in _path_out, _path_out[:200])

if failures:
    print("FAILURES: " + ", ".join(failures))
    raise SystemExit(1)
print("all core feature checks passed")
