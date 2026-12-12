#!/usr/bin/env python3
"""多会话并发隔离：并行读取必须留在自己的会话上下文里。

Run: python3 tests/test_concurrency_isolation.py
"""
import importlib.util
import json
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

home = tempfile.mkdtemp(prefix="concurrency-")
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


class FakeSession:
    identity = "sess-a"
    read_only = False

    def __init__(self, workspace):
        self.workspace = workspace

    def plan_state(self):
        return {"plan_mode": False, "plan_guard": "off", "plan_result": None}

    def plan_taken(self):
        return None

    def set_plan(self, mode, guard):
        pass

    def set_plan_result(self, value):
        pass


class TwoReads:
    def __init__(self, path):
        self.path = path
        self.last_usage = {}
        self.last_finish_reason = "stop"
        self.last_reasoning_ignored = False
        self.calls = 0

    def chat(self, messages, tools):
        self.calls += 1
        if self.calls == 1:
            return {"role": "assistant", "content": "", "tool_calls": [
                {"id": "a", "type": "function",
                 "function": {"name": "read_file", "arguments": json.dumps({"path": self.path})}},
                {"id": "b", "type": "function",
                 "function": {"name": "read_file", "arguments": json.dumps({"path": self.path})}},
            ]}
        return {"role": "assistant", "content": "done"}


print("== 1. 并行读取不能读到默认工作区 ==")
default_root = tempfile.mkdtemp(prefix="default-ws-")
session_root = tempfile.mkdtemp(prefix="session-ws-")
for root, text in ((default_root, "DEFAULT"), (session_root, "SESSION")):
    with open(os.path.join(root, "marker.txt"), "w", encoding="utf-8") as handle:
        handle.write(text)

ws = agent.Workspace(default_root, allow_shell=False)
scope = agent.SessionWorkspace(session_root)
session = FakeSession(scope)
cancel = threading.Event()
token = agent._turn.set(agent.TurnContext(
    session=session, workspace=scope, cancel=cancel, pending_images=[]
))
messages = [{"role": "user", "content": "read"}]
try:
    ok = agent.run_turn(TwoReads("marker.txt"), ws, messages, 2)
finally:
    agent._turn.reset(token)

tool_text = "\n".join(
    str(m.get("content") or "") for m in messages if m.get("role") == "tool"
)
check("turn finished", ok is True, ok)
check("parallel read used the session workspace", "SESSION" in tool_text, tool_text)
check("parallel read did not leak the default workspace", "DEFAULT" not in tool_text, tool_text)


print("\n== 2. run_turn 自己绑定 TurnContext，不共享 fallback ==")
contexts = {}
barrier = threading.Barrier(2)


class ContextProbe:
    last_usage = {}
    last_finish_reason = "stop"
    last_reasoning_ignored = False

    def __init__(self, name):
        self.name = name

    def chat(self, messages, tools):
        barrier.wait(timeout=5)
        contexts[self.name] = agent._turn.get()
        return {"role": "assistant", "content": "done"}


def worker(name):
    root = tempfile.mkdtemp(prefix=f"{name}-ws-")
    workspace = agent.Workspace(root, allow_shell=False)
    cancel_event = threading.Event()
    agent.run_turn(ContextProbe(name), workspace, [{"role": "user", "content": "hi"}], 1,
                   cancel_event=cancel_event)


threads = [threading.Thread(target=worker, args=(name,)) for name in ("a", "b")]
for thread in threads:
    thread.start()
for thread in threads:
    thread.join(10)

check("both turns ran", set(contexts) == {"a", "b"}, contexts)
check("each turn got its own context",
      contexts.get("a") is not contexts.get("b"),
      (contexts.get("a"), contexts.get("b")))
check("contexts are TurnContext instances",
      all(isinstance(value, agent.TurnContext) for value in contexts.values()),
      contexts)

print()
if failures:
    print("FAILURES: " + ", ".join(failures))
    raise SystemExit(1)
print("all concurrency isolation checks passed")

print("\n== 3. 历史视图缓存 ==")
web = agent.WebSession(
    "cafebabe",
    {"role": "system", "content": "x"},
    conn_resolver=lambda name: None,
    client_factory=lambda conn: None,
    timeout_applier=lambda client: None,
)
first = web.history()
second = web.history()
check("unchanged history is cached", first is second, (id(first), id(second)))
web._messages.append({"role": "user", "content": "new"})
third = web.history()
check("appending invalidates the cache", third is not first, (id(first), id(third)))
check("new message is visible", any(m.get("text") == "new" for m in third), third[-1:])

print("\n== 4. SSE 锁是每个连接一个 ==")
import ast

source = (ROOT / "benben-agent.py").read_text(encoding="utf-8")
tree = ast.parse(source)
handler = next(
    node for node in ast.walk(tree)
    if isinstance(node, ast.ClassDef) and node.name == "Handler"
)
class_lock = any(
    isinstance(node, ast.Assign)
    and any(isinstance(t, ast.Name) and t.id == "_sse_lock" for t in node.targets)
    for node in handler.body
)
init_fn = next(
    (node for node in handler.body if isinstance(node, ast.FunctionDef) and node.name == "__init__"),
    None,
)
init_src = ast.get_source_segment(source, init_fn) if init_fn is not None else ""
check("no class-level _sse_lock", not class_lock)
check("instance _sse_lock initialised", "self._sse_lock" in (init_src or ""), init_src[:120])

print("\n== 5. SkillManager reload 通知活跃会话 ==")
hits = []
skill_ws = agent.Workspace(tempfile.mkdtemp(prefix="skill-ws-"), allow_shell=False)
manager = agent.SkillManager(skill_ws)
manager.on_change = lambda: hits.append(1)
manager.reload()
check("reload fired on_change", hits == [1], hits)
check("SkillManager has a lock", hasattr(manager, "_lock"))

print("\n== 6. session 摘要缓存有上限 ==")
old_max = agent._SESSION_SUMMARY_CACHE_MAX
agent._SESSION_SUMMARY_CACHE_MAX = 2
try:
    for index in range(3):
        sess = agent.create_session("m", tempfile.mkdtemp(prefix=f"sum-{index}-"))
        sess.log([{"role": "user", "content": "hi"}])
    agent.session_summaries()
    check("summary cache bounded", len(agent._SESSION_SUMMARY_CACHE) <= 2,
          len(agent._SESSION_SUMMARY_CACHE))
finally:
    agent._SESSION_SUMMARY_CACHE_MAX = old_max

print("\n== 7. 工具签名不再解析预设文件 ==")
probe_ws = agent.Workspace(tempfile.mkdtemp(prefix="signature-ws-"), allow_shell=False)
store = probe_ws.task_profile_store
original = store.all_merged
store.all_merged = lambda: (_ for _ in ()).throw(RuntimeError("must not read profiles"))
try:
    signature = probe_ws.tool_schema_signature()
    check("signature does not call all_merged", signature is not None, signature)
finally:
    store.all_merged = original

print("\n== 8. SshManager hosts 并发读写 ==")
ssh = agent.SshManager({"a": {"host": "example.com", "user": "u"}})
errors = []

def ssh_worker(index):
    try:
        for step in range(50):
            ssh.set_host(f"h{index}-{step}", {"host": "x", "user": "u"})
            ssh.snapshot_hosts()
            ssh.resolve_host("a")
            if step % 7 == 0:
                ssh.remove_host(f"h{index}-{step}")
    except Exception as exc:  # noqa: BLE001
        errors.append(exc)

threads = [threading.Thread(target=ssh_worker, args=(i,)) for i in range(4)]
for thread in threads:
    thread.start()
for thread in threads:
    thread.join(10)
check("SshManager concurrent access is safe", not errors, errors[:1])

print("\n== 9. McpManager call/refresh 并发 ==")
class FakeTransport:
    request_calls = 0
    def request(self, method, params=None, timeout=None):
        FakeTransport.request_calls += 1
        time.sleep(0.001)
        return {"content": [{"type": "text", "text": "ok"}]}

mcp = agent.McpManager({}, enabled=True)
transport = FakeTransport()
mcp.states = {"s": {"name": "s", "status": "connected", "transport": transport, "tools": []}}
mcp.tools = {"mcp__s__t": {"server": "s", "tool": "t", "description": "", "schema": {}, "read_only": True}}
mcp._list_tools = lambda _transport: [{"name": "t", "description": "", "inputSchema": {}, "annotations": {"readOnlyHint": True}}]
mcp_errors = []

def mcp_worker():
    try:
        for _ in range(50):
            mcp.call_tool("mcp__s__t", {}, read_only=True)
            mcp.refresh("s")
    except Exception as exc:  # noqa: BLE001
        mcp_errors.append(exc)

threads = [threading.Thread(target=mcp_worker) for _ in range(3)]
for thread in threads:
    thread.start()
for thread in threads:
    thread.join(10)
check("McpManager call/refresh is safe", not mcp_errors, mcp_errors[:1])

print("\n== 10. _has_command 缓存不跨 which 替换 ==")
import shutil as _shutil
saved_which = agent.shutil.which
try:
    agent.shutil.which = lambda name: "/usr/bin/tesseract" if name == "tesseract" else saved_which(name)
    check("patched which is true", agent._has_command("tesseract") is True)
    agent.shutil.which = lambda name: None
    check("second patched which is false", agent._has_command("tesseract") is False)
finally:
    agent.shutil.which = saved_which

print("\n== 11. 空闲会话内存回收 ==")
idle_ws = agent.Workspace(tempfile.mkdtemp(prefix="idle-ws-"))
idle = agent.WebSession(
    "abcdefff",
    {"role": "system", "content": "x"},
    conn_resolver=lambda name: None,
    client_factory=lambda conn: None,
    timeout_applier=lambda client: None,
)
idle._disk_session = agent.create_session("m", idle_ws.root)
idle._last_activity = time.monotonic() - 10_000
registry = agent.SessionRegistry(lambda uuid: idle)
registry._sessions["abcdefff"] = idle
check("idle session is evictable", idle.evictable())
check("idle session evicted", registry.evict_idle(1800) == 1, registry.count())
check("evicted session gone", registry.get("abcdefff") is None)
