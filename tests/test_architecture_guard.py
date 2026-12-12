"""Architecture and documentation guardrails for the single-file project."""
from pathlib import Path
import ast
import importlib.util
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "benben-agent.py"
DOCS = ROOT / "docs"
README = ROOT / "README.md"
failures = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else f" {detail}"))
    if not cond:
        failures.append(name)


source = SOURCE.read_text(encoding="utf-8")
tree = ast.parse(source)

# Adapters/core boundary: these entry points must not prompt the terminal.
for name in ("run_turn", "_run_turn_impl", "run_web", "run_acp", "run_tui"):
    node = next(
        (item for item in tree.body if isinstance(item, ast.FunctionDef) and item.name == name),
        None,
    )
    check("entry point exists: " + name, node is not None)
    if node is None:
        continue
    calls = [
        sub for sub in ast.walk(node)
        if isinstance(sub, ast.Call)
        and isinstance(sub.func, ast.Name)
        and sub.func.id == "input"
    ]
    check(name + " does not call input()", not calls, calls)

# Core loop should not write to stdout directly.
run_impl = next(
    (item for item in tree.body if isinstance(item, ast.FunctionDef) and item.name == "_run_turn_impl"),
    None,
)
stdout_calls = []
if run_impl is not None:
    for sub in ast.walk(run_impl):
        if isinstance(sub, ast.Call) and isinstance(sub.func, ast.Attribute):
            if sub.func.attr == "write" and sub.func.value is not None:
                text = ast.unparse(sub.func.value) if hasattr(ast, "unparse") else ""
                if "stdout" in text:
                    stdout_calls.append(sub)
check("_run_turn_impl does not write stdout", not stdout_calls, stdout_calls)

# Event protocol: report() literals must be declared.
kinds = set()
for sub in ast.walk(tree):
    if (
        isinstance(sub, ast.Call)
        and isinstance(sub.func, ast.Name)
        and sub.func.id == "report"
        and sub.args
        and isinstance(sub.args[0], ast.Constant)
        and isinstance(sub.args[0].value, str)
    ):
        kinds.add(sub.args[0].value)
check("report has event kinds", bool(kinds), kinds)

spec = importlib.util.spec_from_file_location("agent_guard_mod", SOURCE)
agent = importlib.util.module_from_spec(spec)
sys.argv = ["benben-agent.py"]
spec.loader.exec_module(agent)
check("event kind table is populated", len(agent.AGENT_EVENT_KINDS) > 15, len(agent.AGENT_EVENT_KINDS))
check("all report kinds are registered", kinds <= set(agent.AGENT_EVENT_KINDS), sorted(kinds - set(agent.AGENT_EVENT_KINDS)))
check("event protocol has a version", isinstance(agent.AGENT_EVENT_VERSION, int) and agent.AGENT_EVENT_VERSION >= 1)
bus = agent.EventBus()
event = bus.emit("turn_start", {"x": 1})
check("events carry protocol version", event.version == agent.AGENT_EVENT_VERSION, event)
trace_dir = tempfile.mkdtemp(prefix="guard-trace-")
trace = agent.TraceSink("guard", trace_dir)
trace.record(event)
trace_text = Path(trace.path).read_text(encoding="utf-8")
check("trace includes protocol version", '"version":' in trace_text, trace_text[:200])

# Architecture/event documentation stays in README.
readme = README.read_text(encoding="utf-8")
check("README documents architecture", "架构与事件协议" in readme)
check("README documents event version", "AGENT_EVENT_VERSION" in readme)

print()
if failures:
    print("FAILURES: " + ", ".join(failures))
    raise SystemExit(1)
print("all architecture guard checks passed")
