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
import shutil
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


def make_config_loader(port):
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
    }
    return lambda: config


def make_workspace():
    ws = ba.Workspace(tempfile.mkdtemp(prefix="ws-"))
    ws.allow_shell = True
    # 预设现在是 Markdown 文件，不再是 config.json 的一个键。测试用临时目录，
    # 不碰真实的 ~/.benben-agent/task_profiles/。
    ws.task_profile_store = ba.TaskProfileStore(
        tempfile.mkdtemp(prefix="profiles-")
    )
    return ws


def make_runner(ws, port, task_profiles=None):
    """Build a runner; ``task_profiles`` are written as Markdown files."""
    for name, entry in (task_profiles or {}).items():
        ws.task_profile_store.save(dict(entry, name=name))
    return ba.TaskSubagentRunner(
        workspace=ws,
        client_factory=lambda conn: ba.build_client(conn, timeout=10.0, max_retries=1),
        config_loader=make_config_loader(port),
        profile_store=ws.task_profile_store,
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
print("\n== 5b. 剩 2 轮时提前提醒收尾 ==")
server, model, port = start_server(infinite)
ws = make_workspace()
runner = make_runner(ws, port)
result = runner.run("一直列目录", read_only=True, max_steps=5)
check("5 轮上限后停止", not result.ok, result.text[:60])
reminders = [
    (idx, msg) for idx, call in enumerate(model.calls)
    for msg in call.get("messages", [])
    if msg.get("role") == "user" and "步数预算提示" in str(msg.get("content"))
]
# 提醒消息会留在 messages 里跟着后续请求（和 finish_reason 那条一样），
# 所以按「哪一次调用里首次出现」来数，而不是把所有历史里的都算上。
first_idx = reminders[0][0] if reminders else -1
check("提前提醒恰好一次", bool(reminders) and first_idx == 2,
      "首次出现于第 " + str(first_idx) + " 次调用")
check("提醒前的调用里没有它",
      all("步数预算提示" not in str(m.get("content"))
          for call in model.calls[:max(0, first_idx)] for m in call.get("messages", [])),
      "提醒出现得太早")
if reminders:
    idx, msg = reminders[0]
    check("提醒说对剩几轮", "还剩 2 轮模型调用" in msg["content"], msg["content"])
    # 提醒那轮仍然给工具（只是提示，不打断干活）；最后一轮才收回
    check("提醒那轮仍给工具", bool(model.calls[idx].get("tools")),
          str(model.calls[idx].get("tools"))[:80])
last_tools = model.calls[-1].get("tools")
check("最后一轮不再给工具", not last_tools, str(last_tools)[:80])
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
print("\n== 7e. 已取消的排队任务不发模型请求 ==")
server, model, port = start_server([{"content": "不应请求", "tool_calls": []}])
ws = make_workspace()
runner = make_runner(ws, port)
stopped = threading.Event()
stopped.set()
result = runner.run("取消的排队任务", parent_cancel=stopped)
check("取消任务没有执行步骤", result.cancelled and result.steps == 0 and not result.usage)
check("假模型未收到请求", not model.calls)
server.shutdown()

print("\n== 7f. 取消传播不泄漏线程 ==")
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
print("\n== 7f. 子代理提示词里的运行信息 ==")
# 基础提示词只讲不变量；工作目录、步数、只读这三样每次调用不同，
# 不写进去子代理就只能靠猜（试写文件白花一轮、不知还剩几步、不知道自己在哪）。
server, model, port = start_server([{"content": "完成。", "tool_calls": []}])
ws = make_workspace()
runner = make_runner(ws, port)
runner.run("看看结构", read_only=True, max_steps=5)
sysm = model.calls[0]["messages"][0]["content"]
check("提示词含工作目录", ws.root in sysm, sysm[:200])
check("提示词含步数预算", "5 轮模型调用" in sysm, sysm[-200:])
# 预算按「轮模型调用」计，工具调用使用独立配额；得写清楚，否则子代理会把
# 一次工具调用当成扣一格模型步数，或误以为在消耗主会话的额度。
check("预算说明工具独立配额", "与主会话分开计数" in sysm, sysm[-300:])
check("预算说明工具上限", "1000 次工具调用" in sysm, sysm[-300:])
check("预算说明会提醒收尾", "提醒你收尾" in sysm, sysm[-300:])
check("只读子代理被告知只能读", "只读" in sysm, sysm[-200:])
check("只读子代理拿到替代方案", "写进你的最终结论" in sysm, sysm[-200:])
check("提示词无三连空行", "\n\n\n" not in sysm)
server.shutdown()

# 可写子代理不该看到"你只有只读工具"
server, model, port = start_server([{"content": "完成。", "tool_calls": []}])
ws = make_workspace()
runner = make_runner(ws, port)
runner.run("看看结构", read_only=False, max_steps=8)
sysm = model.calls[0]["messages"][0]["content"]
check("可写子代理不出现只读限制", "只读工具" not in sysm, sysm[-200:])
check("可写子代理仍有工作目录", ws.root in sysm)
check("可写子代理步数正确", "8 轮模型调用" in sysm, sysm[-160:])
server.shutdown()

# 预设的 instructions 排在运行信息之后，两者都在
server, model, port = start_server([{"content": "完成。", "tool_calls": []}])
ws = make_workspace()
runner = make_runner(ws, port, task_profiles={
    "note-p": {"instructions": "独特的工作方式标记", "read_only": True, "max_steps": 7}
})
runner.run("测试", profile="note-p")
sysm = model.calls[0]["messages"][0]["content"]
check("运行信息与预设工作方式共存",
      "运行信息" in sysm and "独特的工作方式标记" in sysm, sysm[-260:])
check("运行信息在预设工作方式之前",
      sysm.index("运行信息") < sysm.index("独特的工作方式标记"))
check("预设的步数进了运行信息", "7 轮模型调用" in sysm, sysm[-200:])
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
check("review 未被覆盖", "review" in merged and merged["review"]["max_steps"] == 35)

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
shell_only = ba._normalize_task_profile("explore", {"enabled": False})
check("禁用后 enabled=False 记录保留", shell_only is not None and shell_only["enabled"] is False)
reenabled = ba._normalize_task_profile("explore", {"enabled": True})
merged_re = ba._merge_task_profiles({"explore": reenabled})
check("重新启用后内置描述仍在", "description" in merged_re.get("explore", {}),
      str(sorted(merged_re.get("explore", {}))))
check("重新启用后内置工作方式仍在", "instructions" in merged_re.get("explore", {}))
# 部分覆盖：用户只改步数，描述仍来自内置
partial = ba._merge_task_profiles({"explore": ba._normalize_task_profile("explore", {"max_steps": 9})})
check("部分覆盖保留内置描述", "description" in partial["explore"])
check("部分覆盖用了用户步数", partial["explore"]["max_steps"] == 9)

# ---------------------------------------------------------------------------
print("\n== 11. Markdown 文件往返与非法名 ==")
import tempfile as _tf
_store = ba.TaskProfileStore(_tf.mkdtemp(prefix="mdstore-"))
_saved = _store.save({
    "name": "myprof", "description": "自定义预设",
    "instructions": "1. 先搜\n2. 再读\n\n## 注意\n\n不要提交",
    "read_only": False, "max_steps": 42, "enabled": True,
})
check("文件已写入", os.path.isfile(_saved["path"]), _saved.get("path", ""))
_back = _store.get("myprof")
check("instructions 往返一致",
      _back and _back["instructions"] == "1. 先搜\n2. 再读\n\n## 注意\n\n不要提交",
      repr((_back or {}).get("instructions")))
check("read_only 往返一致", _back and _back["read_only"] is False)
check("max_steps 往返是整数 42", _back and _back["max_steps"] == 42, str((_back or {}).get("max_steps")))
check("source 是 file", _back and _back["source"] if "source" in _back else _back and _back.get("builtin") is False)
_merged = _store.all_merged()
check("合并后含内置和自定义", "myprof" in _merged and "explore" in _merged)
check("自定义的 source=file", _merged["myprof"]["source"] == "file")
check("内置的 source=builtin", _merged["explore"]["source"] == "builtin")
# 非法名被拒
for bad in ("Bad Name", "", "-lead", "a" * 40, "带中文"):
    try:
        _store.save({"name": bad})
        check(f"非法名 {bad!r} 被拒", False)
    except ba.TaskProfileError:
        check(f"非法名 {bad!r} 被拒", True)
# 删文件后回到内置
_store.save({"name": "explore", "description": "我改过的", "max_steps": 7})
check("覆盖后 source=file", _store.all_merged()["explore"]["source"] == "file")
_store.delete("explore")
check("删掉后回到内置", _store.all_merged()["explore"]["source"] == "builtin")
check("删掉后描述回到内置值",
      "代码探索" in _store.all_merged()["explore"].get("instructions", "")
      or "代码探索" in _store.all_merged()["explore"].get("description", ""))
# 只有正文、没 frontmatter 的文件也能读
_plain = os.path.join(_store.root, "plain.md")
with open(_plain, "w", encoding="utf-8") as fh:
    fh.write("就一段工作方式，没有 frontmatter。\n")
check("无 frontmatter 也能读",
      _store.get("plain") and "一段工作方式" in _store.get("plain")["instructions"])

# save() 的返回值要与 all_merged() 同一套形状（前端拿它直接刷新视图）
_saved = _store.save({"name": "shape", "description": "d", "max_steps": 5})
check("save 返回 source", _saved.get("source") == "file", str(_saved.get("source")))
check("save 与 all_merged 形状一致",
      _saved.get("source") == _store.all_merged()["shape"]["source"])
_store.delete("shape")

# 大小写不同的文件名不能归一到同一个 key（否则随机覆盖、磁盘留两份）。
# 但在大小写不敏感的文件系统（Windows、macOS 默认）上，"PLAIN.md" 和
# "plain.md" 本来就是同一个文件，前提不成立，这两条断言只能跳过。
def _fs_distinguishes_case() -> bool:
    probe_dir = tempfile.mkdtemp(prefix="case-probe-")
    probe = os.path.join(probe_dir, "CaseProbe.tmp")
    try:
        with open(probe, "w", encoding="utf-8") as fh:
            fh.write("x")
        return not os.path.exists(os.path.join(probe_dir, "caseprobe.tmp"))
    except OSError:
        return False
    finally:
        shutil.rmtree(probe_dir, ignore_errors=True)


_upper = os.path.join(_store.root, "PLAIN.md")
with open(_upper, "w", encoding="utf-8") as fh:
    fh.write("---\ndescription: 大写文件名\n---\n")
import io as _io, contextlib as _ctx
_err = _io.StringIO()
with _ctx.redirect_stderr(_err):
    _names = [p["name"] for p in _store.list()]
check("大小写文件被跳过", _names.count("plain") == 1, str(_names))
if _fs_distinguishes_case():
    check("大小写文件有警告", "lowercase" in _err.getvalue(), _err.getvalue()[:120])
    check("小写文件未被大写覆盖",
          "一段工作方式" in (_store.get("plain") or {}).get("instructions", ""))
else:
    print("skip 大小写断言：当前文件系统不区分大小写")
os.unlink(_upper)
# 预设清单要不分只读/非只读都发布（只读会话也提供 spawn_task）
_ws_ro = make_workspace()
_ws_ro.task_profile_store = _store
_store.save({"name": "ro-check", "description": "只读也看得到", "read_only": True, "max_steps": 5})

def _profile_desc(ws):
    for _t in ba._build_tool_schemas(ws):
        if _t["function"]["name"] == "spawn_task":
            return _t["function"]["parameters"]["properties"]["profile"]["description"]
    return None

_ws_rw = make_workspace()
_ws_rw.task_profile_store = _store
check("非只读会话发布预设清单",
      "ro-check" in (_profile_desc(_ws_rw) or ""), str(_profile_desc(_ws_rw))[:80])
_ws_ro.read_only = True
check("只读会话也发布预设清单",
      "ro-check" in (_profile_desc(_ws_ro) or ""), str(_profile_desc(_ws_ro))[:80])
_ws_ro.scheduled_run = True
check("定时任务不给 spawn_task", _profile_desc(_ws_ro) is None)
_ws_ro.scheduled_run = False
_store.delete("ro-check")

# 禁用的预设不注入提示词，也不出现在 all_merged 里（等于不存在，但文件留着）
_store.save({"name": "off-p", "description": "关着的预设", "read_only": True,
             "max_steps": 5, "enabled": False})
check("禁用的自定义预设不进 all_merged", "off-p" not in _store.all_merged())
check("禁用的自定义预设不进提示词",
      "off-p" not in ba.task_profile_hint(_ws_rw))
check("禁用后文件仍在磁盘上", os.path.exists(os.path.join(_store.root, "off-p.md")))
# 内置的也能禁：写一份 enabled:false 的覆盖文件就把它从名单里去掉
_before = ba.task_profile_hint(_ws_rw)
check("禁用前 review 在提示词里", "review" in _before, _before[:80])
_store.save({"name": "review", "description": "审查", "read_only": True,
             "max_steps": 80, "enabled": False})
check("禁用内置后不进 all_merged", "review" not in _store.all_merged())
check("禁用内置后不进提示词",
      "review" not in ba.task_profile_hint(_ws_rw))
_store.save({"name": "review", "description": "审查", "read_only": True,
             "max_steps": 80, "enabled": True})
check("重新启用后回到提示词",
      "review" in ba.task_profile_hint(_ws_rw))
_store.delete("review")
_store.delete("off-p")

# 未知预设名报错并列出可用的
_server, _model, _port = start_server([{"content": "完成。", "tool_calls": []}])
_ws = make_workspace()
_runner = make_runner(_ws, _port)
try:
    _runner.run("测试", profile="does-not-exist", max_steps=2)
    check("未知预设名报错", False)
except ba.ToolError as exc:
    check("未知预设名报错", "unknown profile" in str(exc), str(exc))
    check("错误里列出可用预设", "explore" in str(exc), str(exc))
_server.shutdown()
check("部分覆盖结果不含 enabled", "enabled" not in partial["explore"])
# 用户自定义新预设不受影响
custom = ba._merge_task_profiles({"mine": ba._normalize_task_profile("mine", {"description": "我的"})})
check("自定义预设可用", custom["mine"]["description"] == "我的")

# ---------------------------------------------------------------------------
print("\n== 9. _normalize_task_profile 校验 ==")
r = ba._normalize_task_profile("a", {"max_steps": "bad", "read_only": "yes", "model": 123})
check("非法 max_steps 回退 50", r["max_steps"] == 50)
check("非法 read_only 回退 True", r["read_only"] is True)
check("非法 model 被忽略", "model" not in r)

r2 = ba._normalize_task_profile("a", {"instructions": "  做这做那  "})
check("instructions 被 trim", r2["instructions"] == "做这做那")

r3 = ba._normalize_task_profile("a", {"instructions": "x" * 20000})
check("instructions 截断到上限",
      len(r3["instructions"]) == ba.TASK_PROFILE_INSTRUCTIONS_MAX,
      str(len(r3["instructions"])))

check("非法名返回 None", ba._normalize_task_profile("Bad Name", {}) is None)
check("非 dict 返回 None", ba._normalize_task_profile("a", [1, 2]) is None)

# ---------------------------------------------------------------------------
print("\n== 12. manage_task_profile 工具 ==")
import json as _json

_ws_m = make_workspace()


def _mtp(**kw):
    try:
        return _json.loads(_ws_m.manage_task_profile(**kw))
    except ba.ToolError as exc:
        return {"error": str(exc)}


# list：名字在 dict 的 key 上，内置项没有 name 字段
_listed = _mtp(action="list")
_names_listed = [p["name"] for p in _listed["profiles"]]
check("list 列出内置预设", {"explore", "review", "summarize"} <= set(_names_listed),
      str(_names_listed))
check("list 标出 builtin",
      all(p["builtin"] for p in _listed["profiles"] if p["name"] in
          ("explore", "review", "summarize")))

# save：建一个自定义预设，文件真的落盘
_saved = _mtp(action="save", name="conv-audit", description="会话里建的",
              instructions="先看依赖", read_only=True, max_steps=20)
check("save 成功", _saved.get("status") == "saved", str(_saved)[:120])
check("save 写出文件", bool(_saved.get("path")) and os.path.exists(_saved["path"]))
check("save 后出现在 all_merged", "conv-audit" in _ws_m.task_profile_store.all_merged())
check("save 后进 spawn_task 描述",
      "conv-audit" in ba.task_profile_hint(_ws_m))
check("save 的步数被采纳", _saved.get("max_steps") == 20, str(_saved.get("max_steps")))

# 内置预设不能通过工具改或删
for _act in ("save", "delete"):
    _r = _mtp(action=_act, name="explore", description="x")
    check(f"内置预设不能被 {_act}", "内置预设" in _r.get("error", ""), str(_r)[:100])
check("内置预设未被改动",
      _ws_m.task_profile_store.all_merged()["explore"]["source"] == "builtin")

# 步数越界被夹紧；非法名/action 报错
check("步数过大被夹紧",
      _mtp(action="save", name="clamp-p", max_steps=10 ** 6).get("max_steps")
      == ba.TASK_PROFILE_STEPS_MAX)
check("步数过小被夹紧",
      _mtp(action="save", name="clamp-q", max_steps=-5).get("max_steps")
      == ba.TASK_PROFILE_STEPS_MIN)
check("非法名报错", "error" in _mtp(action="save", name="Bad Name"))
check("未知 action 报错", "error" in _mtp(action="nope", name="x"))
check("save 缺 name 报错", "error" in _mtp(action="save"))

# delete 自定义预设
_del = _mtp(action="delete", name="conv-audit")
check("delete 成功", _del.get("status") == "deleted", str(_del)[:100])
check("delete 后不在 all_merged",
      "conv-audit" not in _ws_m.task_profile_store.all_merged())
check("delete 不存在的返回 not_found",
      _mtp(action="delete", name="never-existed").get("status") == "not_found")

# 工具暴露范围：默认关（配置类工具，和 create_bot 一致），开了开关后普通会话有，
# 只读/定时/子代理没有
check("默认会话不暴露 manage_task_profile（配置类工具默认关）",
      "manage_task_profile" not in [t["function"]["name"]
                                    for t in ba._build_tool_schemas(make_workspace())])
_plain_ws = make_workspace()
_plain_ws.manage_task_profile_enabled = True
check("打开开关后普通会话有 manage_task_profile",
      "manage_task_profile" in [t["function"]["name"]
                                for t in ba._build_tool_schemas(_plain_ws)])
_ro_ws = make_workspace()
_ro_ws.manage_task_profile_enabled = True
_ro_ws.read_only = True
check("只读会话没有 manage_task_profile",
      "manage_task_profile" not in [t["function"]["name"]
                                    for t in ba._build_tool_schemas(_ro_ws)])
_sched_ws = make_workspace()
_sched_ws.manage_task_profile_enabled = True
_sched_ws.scheduled_run = True
check("定时任务没有 manage_task_profile",
      "manage_task_profile" not in [t["function"]["name"]
                                    for t in ba._build_tool_schemas(_sched_ws)])
_mtp_runner = ba.TaskSubagentRunner(make_workspace(), lambda c: None, None)
for _ro in (True, False):
    _names = [t["function"]["name"] for t in _mtp_runner._build_tools(_ro)]
    check(f"子代理(只读={_ro})拿不到 manage_task_profile",
          "manage_task_profile" not in _names, str(_names))

# ---------------------------------------------------------------------------
print('\n== 9a. 预设权限、缓存与实际模型请求 ==')
ws = make_workspace()
store = ws.task_profile_store
profile_path = os.path.join(store.root, 'review.md')
with open(profile_path, 'w') as f:
    f.write('---\ndescription: first\nread_only: treu\n---\n')
review = store.all_merged()['review']
check('手写拼写错误不会放开写入', review['read_only'] and review['max_steps']==35)
check('预设原描述', 'first' in _profile_desc(ws))
with open(profile_path, 'w') as f:
    f.write('---\ndescription: second\ntools: []\n---\n')
check('原地更新刷新工具缓存', 'second' in _profile_desc(ws))
check('空白名单不继承', store.all_merged()['review']['tools']==[])
store.delete('review')
store.save(dict(name='limited', tools=['read_file','read_file','write_file','spawn_task']))
store.save(dict(name='limited', description='edited'))
check('更新保留白名单且去重', store.get('limited')['tools']==['read_file','write_file','spawn_task'])
store.save(dict(name='empty',tools=[],enabled=False))
check('停用仍可编辑', 'empty' not in store.all_merged() and not store.all_merged(include_disabled=True)['empty']['enabled'])
store.save(dict(name='empty',enabled=True))
check('正确恢复空清单',store.all_merged()['empty']['tools']==[])
server, model, port = start_server([
    {'content':'','tool_calls':[{'id':'c1','type':'function','function':{'name':'search','arguments':'{}'}}]},
    {'content':'完成。','tool_calls':[]},
])
try:
    runner = make_runner(ws,port)
    runner.run('只读', profile='limited',read_only=False)
    check('实际请求只发允许工具',ba._context_tool_names(model.calls[0]['tools'])==['read_file'])
    check('直接调用被禁工具拒绝', 'not available to this subtask' in model.calls[1]['messages'][-1]['content'])
    for name,count in [('empty',0),('summarize',5),('explore',7),('review',9),('debug',9),('architect',7),('research',1),('implement',9),('docs',8),('verify',9),('performance',8)]:
        runner.run('test',profile=name)
        names=ba._context_tool_names(model.calls[-1].get('tools') or [])
        check(name+' 请求工具清单',len(names)==count and 'run_command' not in names,str(names))
    store.save(dict(name='writer',tools=['write_file'],read_only=False))
    ws.read_only=True
    runner.run('test',profile='writer',read_only=False)
    check('父只读优先',not model.calls[-1].get('tools'))
finally:
    server.shutdown()

print('\n== 9b. 新建、复制和范围控制 ==')
ws = make_workspace()
store = ws.task_profile_store
roles = store.all_merged()
check('十个内置预设可发现', len(roles)==10 and all(k+' (' in ba.task_profile_hint(ws) for k in roles))
store.save(dict(name='docs-copy',scope='docs',tools=['write_file'],read_only=False),create_only=True)
for key in ('docs-copy','docs'):
    try:
        store.save(dict(name=key),create_only=True)
        check('重复创建应拒绝',False)
    except ba.TaskProfileError:
        pass
fresh=ba.TaskProfileStore(store.root).all_merged()
check('重新加载仍限制文档',fresh['docs-copy']['scope']=='docs' and fresh['docs-copy']['tools']==['write_file'])
runner=make_runner(ws,1)
def scoped(name, **kwargs):
    preset=fresh[name]
    scope=ba._TaskScope(ws,preset,**kwargs)
    tools=[x for x in runner._build_tools(False,preset['tools']) if scope.permits(x['function']['name'])]
    return runner._filter_dispatch(False,tools,scope)
def blocked(fn):
    try:
        return str(fn()).startswith('error:')
    except ba.ToolError:
        return True
check('文档禁止源码',blocked(lambda:scoped('docs-copy',paths=['a.py'])))
check('禁止越出工作区',blocked(lambda:scoped('implement',paths=['../a.py'])))
edit=scoped('implement',paths=['a.py'])
edit('write_file',dict(path='a.py',content='def foo(): return 1\n'))
check('只允许指定路径',blocked(lambda:edit('write_file',dict(path='b.py',content='bad'))))
check('批次中任一越界整体拒绝',blocked(lambda:edit('multi_edit',dict(edits=[dict(path=p,old_string='1',new_string='2') for p in ('a.py','b.py')]))))
sym=scoped('implement',paths=['a.py'],symbols=['foo'])
check('禁止用文本替换绕过符号限制',blocked(lambda:sym('edit_file',dict(path='a.py',old_string='1',new_string='2'))))
version=ws.read_symbol('a.py',['foo'],with_version=True).splitlines()[0].split()[1]
sym('edit_file',dict(path='a.py',version=version,symbol='foo',new_string='def foo(): return 3'))
check('允许符号编辑', 'return 3' in ws.read_file('a.py'))
verify=scoped('verify',commands=['echo verified'])
check('拒绝额外命令',blocked(lambda:verify('run_command',dict(command='echo other',timeout_seconds=5))))
check('拒绝后台执行',blocked(lambda:verify('run_command',dict(command='echo verified',background=True,timeout_seconds=5))))
check('执行允许的命令','verified' in verify('run_command',dict(command='echo verified',timeout_seconds=5)))
check('授权离开调用即清除',ba._TASK_SCOPE.get() is None)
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

print("\n== 11. spawn_tasks 并入 spawn_task（tasks 批量） ==")
ws_merged = make_workspace()
merged_names = [t["function"]["name"] for t in ba._build_tool_schemas(ws_merged)]
check("spawn_tasks 不再单独暴露", "spawn_tasks" not in merged_names)
_merged_schema = next(t for t in ba._build_tool_schemas(ws_merged)
                      if t["function"]["name"] == "spawn_task")
_merged_props = _merged_schema["function"]["parameters"]["properties"]
check("spawn_task 带 tasks 批量参数",
      "tasks" in _merged_props and "max_parallel" in _merged_props)
check("spawn_task 不再强制 task", _merged_schema["function"]["parameters"]["required"] == [])

# ---------------------------------------------------------------------------
print()
if failures:
    print("FAILURES: " + ", ".join(failures))
    raise SystemExit(1)
print("all spawn_task checks passed")