#!/usr/bin/env python3
"""单个工具的意外异常不能杀掉整个回合。

并行读取段早就捕获 Exception，但串行路径（单条调用、或写工具）以前只捕获
固定几种异常；工具实现里的 AttributeError/RuntimeError 会直接冒泡终止
run_turn，后面的 tool_call 拿不到结果，网关下一轮直接拒绝。

Run: python3 tests/test_tool_error_containment.py
"""
import contextlib
import importlib.util
import io
import json
import os
import sys
import tempfile
from pathlib import Path

home = tempfile.mkdtemp(prefix="tool-error-")
os.environ["HOME"] = home
os.environ["BENBEN_CONFIG"] = os.path.join(home, "config.json")

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("agent", str(ROOT / "benben-agent.py"))
agent = importlib.util.module_from_spec(spec)
sys.modules["agent"] = agent
spec.loader.exec_module(agent)

failures = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else f"  {detail}"))
    if not cond:
        failures.append(name)


class ScriptedClient:
    def __init__(self, replies):
        self.replies = list(replies)
        self.last_usage = {}
        self.last_finish_reason = "stop"
        self.last_reasoning_ignored = False

    def chat(self, messages, tools):
        return self.replies.pop(0)


ws = agent.Workspace(tempfile.mkdtemp(prefix="tool-error-ws-"), allow_shell=False)
with open(os.path.join(ws.root, "ok.txt"), "w", encoding="utf-8") as handle:
    handle.write("hello\n")

original = ws.read_file


def boom(path, **_kwargs):
    if path == "boom.txt":
        raise RuntimeError("simulated serial tool bug")
    return original(path, **_kwargs)


ws.read_file = boom

client = ScriptedClient([
    {"role": "assistant", "content": "", "tool_calls": [{
        "id": "call1",
        "type": "function",
        "function": {"name": "read_file", "arguments": json.dumps({"path": "boom.txt"})},
    }]},
    {"role": "assistant", "content": "recovered"},
])
messages = [{"role": "user", "content": "go"}]
stderr = io.StringIO()
with contextlib.redirect_stderr(stderr):
    ok = agent.run_turn(client, ws, messages, 3)

tool_messages = [m for m in messages if m.get("role") == "tool"]
check("turn survives a serial tool bug", ok is True, ok)
check("tool call got a result", len(tool_messages) == 1, tool_messages)
check(
    "bug became an error result",
    bool(tool_messages) and tool_messages[0]["content"].startswith("error: RuntimeError"),
    tool_messages,
)
check("model still produced the final answer", messages[-1].get("content") == "recovered", messages[-1])
check("traceback reached stderr", "simulated serial tool bug" in stderr.getvalue(), stderr.getvalue())

print()
if failures:
    print("FAILURES: " + ", ".join(failures))
    raise SystemExit(1)
print("all tool error containment checks passed")
