#!/usr/bin/env python3
"""循环检测：模型反复做同一个只读调用时，这一轮必须被真的停下。

系统提示词里写着「收到提示后必须换路，否则会被中断」。只注入提示而不中断
的话，模型踩过一次就学会无视它，而真正拖住轮次的就是这个循环——max_steps
（默认 200）会一直跑到耗尽。

这里用一个只会重复同一调用的假模型，验证：
- 第一次触发是提示，模型还有机会改
- 提示之后仍然重复，本轮被中断（而不是继续跑到步数上限）
- 结果型重复（参数变了但结果一样）同样会触发
- 写操作不参与计数（迭代修改是合理的）

Run: python3 tests/test_loop_detection.py
"""
import importlib.util
import json
import os
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

home = tempfile.mkdtemp(prefix="loop-detect-")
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


class Handler(BaseHTTPRequestHandler):
    """总是用*完全相同的参数*调用 read_file，模拟卡死的模型。"""

    hits = 0
    argument = json.dumps({"path": "same.txt"})
    tool_name = "read_file"

    def log_message(self, *args):
        pass

    def _send(self, obj):
        body = json.dumps(obj).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        Handler.hits += 1
        length = int(self.headers.get("Content-Length", 0))
        self.rfile.read(length)
        # 永远返回同一个工具调用，从不给最终答案。
        self._send({"choices": [{"message": {
            "role": "assistant", "content": "",
            "tool_calls": [{
                "id": f"call{Handler.hits}",
                "type": "function",
                "function": {
                    "name": Handler.tool_name,
                    "arguments": Handler.argument,
                },
            }],
        }}]})


server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
threading.Thread(target=server.serve_forever, daemon=True).start()
client = agent.ChatClient(
    f"http://127.0.0.1:{server.server_port}/v1", "", "m", timeout=5
)
CLIENT = client


def fresh_workspace():
    ws = agent.Workspace(tempfile.mkdtemp(prefix="loop-ws-", dir=home), allow_shell=False)
    with open(os.path.join(ws.root, "same.txt"), "w", encoding="utf-8") as handle:
        handle.write("unchanged\n")
    return ws


def run(ws, max_steps=30):
    """跑一轮，返回 (ok, 事件列表, 模型调用次数)。"""
    events = []
    Handler.hits = 0
    messages = [{"role": "user", "content": "go"}]
    ok = agent.run_turn(
        CLIENT,
        ws,
        messages,
        max_steps,
        emit=lambda kind, text: events.append((kind, text)),
        tools=agent.tool_schemas(ws),
    )
    return ok, events, Handler.hits


# ---------------------------------------------------------------------------
print("\n== 1. 同一个调用反复出现时本轮被中断 ==")
ws = fresh_workspace()
ok, events, hits = run(ws, max_steps=30)
warnings = [text for kind, text in events if kind == "warning"]
loop_warnings = [text for text in warnings if "循环检测" in text]
stop_warnings = [text for text in warnings if "本轮停止" in text]

check("最终没有拿到答案（ok 为假）", ok is False, ok)
check("确实注入了循环提示", bool(loop_warnings), warnings[:3])
check("最后一条是停止提示", bool(stop_warnings), warnings[-3:])
# 关键：不是跑满 max_steps 才停，而是明显更早就停了。
check(
    "提前中断，没有跑满 max_steps",
    hits < 30,
    f"模型被调用了 {hits} 次（max_steps=30）",
)
check(
    "提示两次后停止（而不是一直跑）",
    hits <= 12,
    f"模型被调用了 {hits} 次（每次重复要累计到 READ_REPEAT_LIMIT 才会触发）",
)

# ---------------------------------------------------------------------------
print("\n== 2. 只提示一次时不应中断（给模型改过的机会）==")
# 用一个先重复两次、然后给出答案的模型，确认它没被误杀。
class RecoveringHandler(BaseHTTPRequestHandler):
    hits = 0

    def log_message(self, *args):
        pass

    def do_POST(self):
        RecoveringHandler.hits += 1
        length = int(self.headers.get("Content-Length", 0))
        self.rfile.read(length)
        if RecoveringHandler.hits <= 3:
            message = {
                "role": "assistant", "content": "",
                "tool_calls": [{
                    "id": f"call{RecoveringHandler.hits}",
                    "type": "function",
                    "function": {
                        "name": "read_file",
                        "arguments": json.dumps({"path": "same.txt"}),
                    },
                }],
            }
        else:
            message = {"role": "assistant", "content": "算了我直接回答"}
        body = json.dumps({"choices": [{"message": message}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


recover_server = ThreadingHTTPServer(("127.0.0.1", 0), RecoveringHandler)
threading.Thread(target=recover_server.serve_forever, daemon=True).start()
recover_client = agent.ChatClient(
    f"http://127.0.0.1:{recover_server.server_port}/v1", "", "m", timeout=5
)
ws2 = fresh_workspace()
events2 = []
messages2 = [{"role": "user", "content": "go"}]
ok2 = agent.run_turn(
    recover_client,
    ws2,
    messages2,
    30,
    emit=lambda kind, text: events2.append((kind, text)),
    tools=agent.tool_schemas(ws2),
)
check("模型改过之后能正常结束", ok2 is True, [t for k, t in events2 if k == "warning"][-2:])
check(
    "最终答案保留在消息里",
    any("直接回答" in str(m.get("content") or "") for m in messages2),
    messages2[-1],
)

# ---------------------------------------------------------------------------
print("\n== 3. 写操作不参与重复计数 ==")
# 连续写同一个文件是合理的迭代修改，不能被判成循环。
ws3 = fresh_workspace()


class WritingHandler(BaseHTTPRequestHandler):
    hits = 0

    def log_message(self, *args):
        pass

    def do_POST(self):
        WritingHandler.hits += 1
        length = int(self.headers.get("Content-Length", 0))
        self.rfile.read(length)
        if WritingHandler.hits <= 5:
            message = {
                "role": "assistant", "content": "",
                "tool_calls": [{
                    "id": f"w{WritingHandler.hits}",
                    "type": "function",
                    "function": {
                        "name": "write_file",
                        "arguments": json.dumps({
                            "path": "out.txt",
                            "content": f"version {WritingHandler.hits}\n",
                        }),
                    },
                }],
            }
        else:
            message = {"role": "assistant", "content": "写完了"}
        body = json.dumps({"choices": [{"message": message}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


write_server = ThreadingHTTPServer(("127.0.0.1", 0), WritingHandler)
threading.Thread(target=write_server.serve_forever, daemon=True).start()
write_client = agent.ChatClient(
    f"http://127.0.0.1:{write_server.server_port}/v1", "", "m", timeout=5
)
ws3.confirm = False
events3 = []
ok3 = agent.run_turn(
    write_client,
    ws3,
    [{"role": "user", "content": "go"}],
    30,
    emit=lambda kind, text: events3.append((kind, text)),
    tools=agent.tool_schemas(ws3),
)
check("连续写同一文件不算循环", ok3 is True, [t for k, t in events3 if k == "warning"][-2:])
check(
    "文件被写了多次",
    open(os.path.join(ws3.root, "out.txt"), encoding="utf-8").read() == "version 5\n",
    open(os.path.join(ws3.root, "out.txt"), encoding="utf-8").read(),
)

server.shutdown()
recover_server.shutdown()
write_server.shutdown()

# ---------------------------------------------------------------------------
print("\n== 4. 调用不同、但都没拿到新信息时也要停 ==")
# 这是最容易跑满轮次的形态：每轮换个文件名读，调用参数各不相同、结果也
# 各不相同，因此「结果完全相同」的检测完全抓不到；但内容全都一样，模型
# 其实一点新证据都没获得。按「见过的输出」累计才拦得住。


class VaryingHandler(BaseHTTPRequestHandler):
    hits = 0

    def log_message(self, *args):
        pass

    def do_POST(self):
        VaryingHandler.hits += 1
        length = int(self.headers.get("Content-Length", 0))
        self.rfile.read(length)
        # 每轮并行读两个文件，组合每轮都不同；但文件就那几个，内容反复出现。
        # 「整轮输出是否完全相同」在这里永远不成立，只有「单条输出是否见过」
        # 才看得出来它在空转。
        index = VaryingHandler.hits
        message = {
            "role": "assistant", "content": "",
            "tool_calls": [
                {
                    "id": f"a{index}",
                    "type": "function",
                    "function": {
                        "name": "read_file",
                        "arguments": json.dumps({"path": f"pa{(index % 3) + 1}.txt"}),
                    },
                },
                {
                    "id": f"b{index}",
                    "type": "function",
                    "function": {
                        "name": "read_file",
                        "arguments": json.dumps({"path": f"pb{(index % 2) + 1}.txt"}),
                    },
                },
            ],
        }
        body = json.dumps({"choices": [{"message": message}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


varying_server = ThreadingHTTPServer(("127.0.0.1", 0), VaryingHandler)
threading.Thread(target=varying_server.serve_forever, daemon=True).start()
varying_client = agent.ChatClient(
    f"http://127.0.0.1:{varying_server.server_port}/v1", "", "m", timeout=5
)
ws4 = fresh_workspace()
# 各 3 个 / 2 个文件，读来读去就这些内容。
for index in range(1, 4):
    with open(os.path.join(ws4.root, f"pa{index}.txt"), "w", encoding="utf-8") as handle:
        handle.write(f"PA{index}\n")
for index in range(1, 3):
    with open(os.path.join(ws4.root, f"pb{index}.txt"), "w", encoding="utf-8") as handle:
        handle.write(f"PB{index}\n")
events4 = []
VaryingHandler.hits = 0
ok4 = agent.run_turn(
    varying_client,
    ws4,
    [{"role": "user", "content": "go"}],
    60,
    emit=lambda kind, text: events4.append((kind, text)),
    tools=agent.tool_schemas(ws4),
)
warnings4 = [t for kind, t in events4 if kind == "warning" and "循环" in t]
check("每轮组合不同也算空转", ok4 is False, ok4)
check("确实发了空转提示", bool(warnings4), warnings4[:1])
check(
    "没有跑满 max_steps（旧实现会跑满）",
    VaryingHandler.hits < 30,
    f"模型被调用了 {VaryingHandler.hits} 次（max_steps=60）",
)

# ---------------------------------------------------------------------------
print("\n== 5. 每轮都有新内容时不误判 ==")
# 反面对照：文件内容各不相同，是真实的逐步调查，必须让它跑完。


class FreshHandler(BaseHTTPRequestHandler):
    hits = 0

    def log_message(self, *args):
        pass

    def do_POST(self):
        FreshHandler.hits += 1
        length = int(self.headers.get("Content-Length", 0))
        self.rfile.read(length)
        if FreshHandler.hits > 10:
            message = {"role": "assistant", "content": "查清楚了"}
        else:
            message = {
                "role": "assistant", "content": "",
                "tool_calls": [{
                    "id": f"f{FreshHandler.hits}",
                    "type": "function",
                    "function": {
                        "name": "read_file",
                        "arguments": json.dumps({"path": f"u{FreshHandler.hits}.txt"}),
                    },
                }],
            }
        body = json.dumps({"choices": [{"message": message}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


fresh_server = ThreadingHTTPServer(("127.0.0.1", 0), FreshHandler)
threading.Thread(target=fresh_server.serve_forever, daemon=True).start()
fresh_client = agent.ChatClient(
    f"http://127.0.0.1:{fresh_server.server_port}/v1", "", "m", timeout=5
)
ws5 = fresh_workspace()
for index in range(1, 20):
    with open(os.path.join(ws5.root, f"u{index}.txt"), "w", encoding="utf-8") as handle:
        handle.write(f"unique content {index}\n")
events5 = []
FreshHandler.hits = 0
ok5 = agent.run_turn(
    fresh_client,
    ws5,
    [{"role": "user", "content": "go"}],
    60,
    emit=lambda kind, text: events5.append((kind, text)),
    tools=agent.tool_schemas(ws5),
)
warnings5 = [t for kind, t in events5 if kind == "warning" and "循环" in t]
check("每轮有新内容时不误判", ok5 is True, warnings5[:1])
check("没有误发循环警告", not warnings5, warnings5[:2])
check(
    "真实调查能跑完 10 轮",
    FreshHandler.hits >= 11,
    f"模型被调用了 {FreshHandler.hits} 次",
)

varying_server.shutdown()
fresh_server.shutdown()

print()
if failures:
    print("FAILURES: " + ", ".join(failures))
    raise SystemExit(1)
print("all loop-detection checks passed")
