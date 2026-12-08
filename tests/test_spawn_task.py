#!/usr/bin/env python3
"""spawn_task + task_profiles 的测试。

用假模型服务器跑完整的子代理执行循环，覆盖：
- 正常完成（工具调用后给出最终答案）
- read_only 过滤（写工具被拒绝）
- run_command 白名单（危险命令被拒绝）
- cancel 传播（父 cancel 停止子任务）
- 步数上限
- 不嵌套（子代理工具列表无 spawn_task）
- instructions 注入子代理系统提示词
- 预设合并/覆盖/禁用
- scheduled_run 排除 spawn_task

Run: python tests/test_spawn_task.py
"""
import http.server
import json
import os
import sys
import tempfile
import threading
import time

# 隔离 HOME
_tmp_home = tempfile.mkdtemp(prefix="spawn-test-")
os.environ["HOME"] = _tmp_home

import importlib.util

_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
spec = importlib.util.spec_from_file_location("ba", os.path.join(_root, "benben-agent.py"))
ba = importlib.util.module_from_spec(spec)
sys.modules["ba"] = ba
spec.loader.exec_module(ba)

failures = []  # type: list


def check(name: str, cond: bool, detail: str = "") -> None:
    if cond:
        print("ok   " + name)
    else:
        print("FAIL " + name + (" " + detail if detail else ""))
        failures.append(name)


# ---------------------------------------------------------------------------
# 假模型服务器
# ---------------------------------------------------------------------------
class FakeModel:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []
        self.lock = threading.Lock()

    def next_response(self, request_body):
        with self.lock:
            self.calls.append(request_body)
            if not self.responses:
                return {"content": "无更多响应", "tool_calls": []}
            return self.responses.pop(0)


class Handler(http.server.BaseHTTPRequestHandler):
    model = None
    delay = 0.0

    def log_message(self, *args):
        pass

    def do_POST(self):
        if self.delay:
            time.sleep(self.delay)
        length = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(length)) if length else {}
        resp = self.model.next_response(body)
        data = json.dumps({
            "choices": [{"message": resp, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
        }).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def start_server(responses, delay=0.0):
    model = FakeModel(responses)
    Handler.model = model
    Handler.delay = delay
    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, model, port


def make_config_loader(port, task_profiles=None):
    config = {
        "active": "test",
        "connections": {
            "test": {
                "provider": "custom",
                "base_url": f"http://127.0.0.1:{port}",
                "api_format": "openai-chat-completions",
                "model": "fake-model",
                "api_key": "test-key",
            }
        },
        "task_profiles": task_profiles or {},
    }
    return lambda: config


def make_workspace():
    ws = ba.Workspace(tempfile.mkdtemp(prefix="ws-"))
    ws.allow_shell = True
    return ws


def make_runner(ws, port, task_profiles=None):
    return ba.TaskSubagentRunner(
        workspace=ws,
        client_factory=lambda conn: ba.build_client(conn, timeout=10.0, max_retries=1),
        config_loader=make_config_loader(port, task_profiles),
    )


# ---------------------------------------------------------------------------
print("\n== 1. 正常完成 ==")
server, model, port = start_server([
    {"content": "", "tool_calls": [{
        "id": "c1", "type": "function",
        "function": {"name": "read_file", "arguments": json.dumps({"path": "README.md"})}
    }]},
    {"content": "README 存在，是项目说明。", "tool_calls": []},
])
ws = make_workspace()
runner = make_runner(ws, port)
result = runner.run("读 README", read_only=True, max_steps=5)
check("成功", result.ok, result.text[:100])
check("有输出", len(result.text.strip()) > 0)
check("模型调用 2 次", len(model.calls) == 2, f"实际 {len(model.calls)}")
check("用量统计", result.usage.get("total_tokens", 0) > 0)
server.shutdown()

# ---------------------------------------------------------------------------
print("\n== 2. read_only：写工具被拒绝 ==")
server, model, port = start_server([
    {"content": "", "tool_calls": [{
        "id": "c1", "type": "function",
        "function": {"name": "write_file", "arguments": json.dumps({"path": "x.txt", "content": "hi"})}
    }]},
    {"content": "写操作被拒绝。", "tool_calls": []},
])
ws = make_workspace()
runner = make_runner(ws, port)
result = runner.run("写文件", read_only=True, max_steps=5)
# 检查模型收到的工具结果里有拒绝信息
tool_msgs = []
for call in model.calls:
    for msg in call.get("messages", []):
        if msg.get("role") == "tool":
            tool_msgs.append(msg.get("content", ""))
has_rejection = any("error" in m.lower() or "read-only" in m.lower() or "cannot" in m.lower()
                    for m in tool_msgs)
check("写工具被拒绝", has_rejection, str(tool_msgs[:2]))
server.shutdown()

# ---------------------------------------------------------------------------
print("\n== 3. read_only：run_command 危险命令被拒绝 ==")
server, model, port = start_server([
    {"content": "", "tool_calls": [{
        "id": "c1", "type": "function",
        "function": {"name": "run_command", "arguments": json.dumps({"command": "rm -rf /", "timeout_seconds": 5})}
    }]},
    {"content": "危险命令被拒绝。", "tool_calls": []},
])
ws = make_workspace()
runner = make_runner(ws, port)
result = runner.run("删除文件", read_only=True, max_steps=5)
tool_msgs = []
for call in model.calls:
    for msg in call.get("messages", []):
        if msg.get("role") == "tool":
            tool_msgs.append(msg.get("content", ""))
has_rejection = any("error" in m.lower() or "read-only" in m.lower() or "rejected" in m.lower()
                    for m in tool_msgs)
check("危险命令被拒绝", has_rejection, str(tool_msgs[:2]))
server.shutdown()

# ---------------------------------------------------------------------------
print("\n== 4. cancel 传播 ==")
server, model, port = start_server(
    [
        {"content": "", "tool_calls": [{
            "id": "c1", "type": "function",
            "function": {"name": "read_file", "arguments": json.dumps({"path": "README.md"})}
        }]},
        {"content": "不应到达", "tool_calls": []},
    ],
    delay=0.5,
)
ws = make_workspace()
runner = make_runner(ws, port)
parent_cancel = threading.Event()
t = threading.Timer(0.2, parent_cancel.set)
t.start()
result = runner.run("读文件", read_only=True, max_steps=10, parent_cancel=parent_cancel)
t.cancel()
check("cancel 后停止", not result.ok or result.cancelled,
      f"ok={result.ok} cancelled={result.cancelled}")
server.shutdown()

# ---------------------------------------------------------------------------
print("\n== 5. 步数上限 ==")
infinite = [
    {"content": "", "tool_calls": [{
        "id": f"c{i}", "type": "function",
        "function": {"name": "list_dir", "arguments": json.dumps({"path": "."})}
    }]}
    for i in range(20)
]
server, model, port = start_server(infinite)
ws = make_workspace()
runner = make_runner(ws, port)
result = runner.run("一直列目录", read_only=True, max_steps=3)
check("步数上限后停止", not result.ok)
check("提示达到上限", "上限" in result.text, result.text[:80])
server.shutdown()

# ---------------------------------------------------------------------------
print("\n== 6. 不嵌套：工具列表无 spawn_task ==")
ws = make_workspace()
runner = make_runner(ws, 12345)
tools_ro = runner._build_tools(read_only=True)
tools_rw = runner._build_tools(read_only=False)
names_ro = [t["function"]["name"] for t in tools_ro]
names_rw = [t["function"]["name"] for t in tools_rw]
check("只读列表无 spawn_task", "spawn_task" not in names_ro)
check("读写列表无 spawn_task", "spawn_task" not in names_rw)
check("只读列表含 read_file", "read_file" in names_ro)
check("只读列表含 run_command", "run_command" in names_ro)
check("读写列表含 write_file", "write_file" in names_rw)

# ---------------------------------------------------------------------------
print("\n== 7. instructions 注入系统提示词 ==")
# 有 instructions 的预设
server, model, port = start_server([
    {"content": "完成。", "tool_calls": []},
])
ws = make_workspace()
runner = make_runner(ws, port, task_profiles={
    "test-p": {"instructions": "先搜索再阅读", "read_only": True, "max_steps": 5}
})
result = runner.run("测试", profile="test-p", max_steps=5)
# 检查模型收到的系统提示词里有 instructions
first_call = model.calls[0] if model.calls else {}
sys_msgs = [m for m in first_call.get("messages", []) if m.get("role") == "system"]
sys_content = sys_msgs[0].get("content", "") if sys_msgs else ""
check("系统提示词含 instructions", "先搜索再阅读" in sys_content, sys_content[:100])
check("系统提示词含工作方式标题", "你的工作方式" in sys_content)
server.shutdown()

# 无 instructions 的预设：提示词不变
server, model, port = start_server([
    {"content": "完成。", "tool_calls": []},
])
ws = make_workspace()
runner = make_runner(ws, port)
result = runner.run("测试", max_steps=5)
first_call = model.calls[0] if model.calls else {}
sys_msgs = [m for m in first_call.get("messages", []) if m.get("role") == "system"]
sys_content = sys_msgs[0].get("content", "") if sys_msgs else ""
check("无预设时提示词不含工作方式", "你的工作方式" not in sys_content)
server.shutdown()

# ---------------------------------------------------------------------------
print("\n== 7b. 回传消息经过清洗（有 role、无 reasoning_content）==")
server, model, port = start_server([
    {"content": "思考中", "reasoning_content": "INTERNAL-THOUGHT", "tool_calls": [{
        "id": "c1", "type": "function",
        "function": {"name": "list_dir", "arguments": json.dumps({"path": "."})}
    }]},
    {"content": "完成。", "tool_calls": []},
])
ws = make_workspace()
runner = make_runner(ws, port)
runner.run("列目录", read_only=True, max_steps=5)
second_msgs = model.calls[1]["messages"] if len(model.calls) > 1 else []
assistant_msgs = [m for m in second_msgs if m.get("tool_calls")]
check("回传的 assistant 消息带 role", bool(assistant_msgs) and all(m.get("role") == "assistant" for m in assistant_msgs))
check("reasoning_content 不回传", not any("reasoning_content" in m for m in second_msgs))
check("tool 消息仍在", any(m.get("role") == "tool" for m in second_msgs))
server.shutdown()

# ---------------------------------------------------------------------------
print("\n== 7c. run_command 只读判定与 shell/别名 ==")


def dispatch_result(ws, read_only, name, arguments):
    runner = make_runner(ws, 1)
    return runner._filter_dispatch(read_only)(name, arguments)


ws = make_workspace()
# 参数别名 cmd 应归一成 command，报错信息里带真实命令而不是空串
msg = dispatch_result(ws, True, "run_command", {"cmd": "rm -rf /tmp/x"})
check("cmd 别名仍是拒绝", isinstance(msg, str) and "read-only" in msg, str(msg)[:120])
check("cmd 别名报错不为空命令", "'' was rejected" not in str(msg), str(msg)[:120])
# 只读命令放行（真的执行）
msg = dispatch_result(ws, True, "run_command", {"command": "echo ok", "timeout_seconds": 5})
check("只读命令被放行", "read-only subtask" not in str(msg), str(msg)[:120])
# 显式指定 shell 时按该 shell 的规则判（cmd 一律视为可能写）
msg = dispatch_result(ws, True, "run_command", {"command": "dir", "shell": "cmd"})
check("cmd shell 按 cmd 规则判", "read-only" in str(msg) or "shell" in str(msg).lower(), str(msg)[:120])
# 可写子任务不拦
msg = dispatch_result(ws, False, "run_command", {"command": "echo x", "timeout_seconds": 5})
check("可写子任务不拦命令", "read-only subtask" not in str(msg), str(msg)[:120])

# ---------------------------------------------------------------------------
print("\n== 7d. max_steps 归一 ==")
runner_anon = ba.TaskSubagentRunner(ba.Workspace(tempfile.mkdtemp(prefix="ws-")), lambda c: None, None)
for bad, expect in ((None, ba.TASK_PROFILE_STEPS_DEFAULT), ("10", 10), (12.9, 12),
                    (0, 1), (-5, 1), (10_000, ba.TASK_PROFILE_STEPS_MAX)):
    got = runner_anon._resolve_steps(bad, None)
    check("max_steps %r -> %r" % (bad, expect), got == expect, "实际 %r" % (got,))
for bad in ("abc", True, [1]):
    try:
        runner_anon._resolve_steps(bad, None)
        check("max_steps %r 报错" % (bad,), False, "未报错")
    except ba.ToolError:
        check("max_steps %r 报错" % (bad,), True)
# 预设里的步数也被采纳并夹紧
check("预设步数被采纳", runner_anon._resolve_steps(None, {"max_steps": 7}) == 7)

# ---------------------------------------------------------------------------
print("\n== 7e. cancel watcher 不泄漏线程 ==")
server, model, port = start_server([{"content": "完成。", "tool_calls": []}])
ws = make_workspace()
runner = make_runner(ws, port)
parent_cancel = threading.Event()  # 永不触发
baseline = threading.active_count()
for _ in range(5):
    runner.run("测试", read_only=True, max_steps=2, parent_cancel=parent_cancel)
time.sleep(0.5)
leaked = threading.active_count() - baseline
check("spawn 5 次后无残留线程", leaked <= 0, "残留 %d 个线程" % leaked)
server.shutdown()

# ---------------------------------------------------------------------------
print("\n== 8. 预设合并/覆盖/禁用 ==")
# 内置预设存在
for name in ("explore", "review", "summarize"):
    check(f"内置 {name} 存在", name in ba.BUILTIN_TASK_PROFILES)
    check(f"{name} 有 instructions", "instructions" in ba.BUILTIN_TASK_PROFILES[name])

# 用户覆盖
merged = ba._merge_task_profiles({"explore": {"description": "自定义", "max_steps": 10}})
check("覆盖后描述是用户的", merged["explore"]["description"] == "自定义")
check("覆盖后步数是用户的", merged["explore"]["max_steps"] == 10)
check("review 未被覆盖", "review" in merged and merged["review"]["max_steps"] == 80)

# 禁用
orig = ba.BUILTIN_TASK_PROFILES["review"]["enabled"]
ba.BUILTIN_TASK_PROFILES["review"]["enabled"] = False
merged2 = ba._merge_task_profiles({})
check("禁用后 review 不在", "review" not in merged2)
check("禁用后 explore 仍在", "explore" in merged2)
ba.BUILTIN_TASK_PROFILES["review"]["enabled"] = orig

# 用户禁用内置名
merged3 = ba._merge_task_profiles({"explore": {"enabled": False}})
check("用户禁用内置名后 explore 不在", "explore" not in merged3)

# 开关可逆：只写 enabled 的记录不应抹掉内置的 description / instructions
shell_only = ba._normalize_task_profiles({"explore": {"enabled": False}})
check("禁用后 enabled=False 记录保留", "explore" in shell_only)
reenabled = ba._normalize_task_profiles({"explore": {"enabled": True}})
merged_re = ba._merge_task_profiles(reenabled)
check("重新启用后内置描述仍在", "description" in merged_re.get("explore", {}),
      str(sorted(merged_re.get("explore", {}))))
check("重新启用后内置工作方式仍在", "instructions" in merged_re.get("explore", {}))
# 部分覆盖：用户只改步数，描述仍来自内置
partial = ba._merge_task_profiles(ba._normalize_task_profiles({"explore": {"max_steps": 9}}))
check("部分覆盖保留内置描述", "description" in partial["explore"])
check("部分覆盖用了用户步数", partial["explore"]["max_steps"] == 9)
check("部分覆盖结果不含 enabled", "enabled" not in partial["explore"])
# 用户自定义新预设不受影响
custom = ba._merge_task_profiles(ba._normalize_task_profiles({"mine": {"description": "我的"}}))
check("自定义预设可用", custom["mine"]["description"] == "我的")

# ---------------------------------------------------------------------------
print("\n== 9. _normalize_task_profiles 校验 ==")
r = ba._normalize_task_profiles({"a": {"max_steps": "bad", "read_only": "yes", "model": 123}})
check("非法 max_steps 回退 50", r["a"]["max_steps"] == 50)
check("非法 read_only 回退 True", r["a"]["read_only"] is True)
check("非法 model 被忽略", "model" not in r["a"])

r2 = ba._normalize_task_profiles({"a": {"instructions": "  做这做那  "}})
check("instructions 被 trim", r2["a"]["instructions"] == "做这做那")

r3 = ba._normalize_task_profiles({"a": {"instructions": "x" * 2000}})
check("instructions 截断到 1000", len(r3["a"]["instructions"]) == 1000)

check("None 返回空", ba._normalize_task_profiles(None) == {})
check("非 dict 返回空", ba._normalize_task_profiles([1, 2]) == {})

# ---------------------------------------------------------------------------
print("\n== 10. scheduled_run 排除 spawn_task ==")
ws_normal = make_workspace()
ws_normal.scheduled_run = False
tools_normal = ba._build_tool_schemas(ws_normal)
names_normal = [t["function"]["name"] for t in tools_normal]
check("正常模式有 spawn_task", "spawn_task" in names_normal)

ws_sched = make_workspace()
ws_sched.scheduled_run = True
tools_sched = ba._build_tool_schemas(ws_sched)
names_sched = [t["function"]["name"] for t in tools_sched]
check("定时任务无 spawn_task", "spawn_task" not in names_sched)

# ---------------------------------------------------------------------------
print()
if failures:
    print("FAILURES: " + ", ".join(failures))
    raise SystemExit(1)
print("all spawn_task checks passed")