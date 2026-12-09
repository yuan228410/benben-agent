#!/usr/bin/env python3
"""三个协议下，输入图与出图在同一个往返里都要正确。

前面分开验证过两件事：图片能作为输入送出去（三协议请求体都带图），
以及三个协议返回的图片能被解析出来。这里补的是两者的组合——一次请求
里既有输入图、响应里又带出图，确认三条链路互不干扰。

输入和输出都用 1x1 PNG，内容无关，只看有没有被正确搬运。

跑法：python3 <这个文件>（离线，不访问外网）
"""
import importlib.util
import json
import os
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

os.environ.setdefault("HOME", tempfile.mkdtemp(prefix="threeproto-"))
_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
spec = importlib.util.spec_from_file_location("agent", os.path.join(_ROOT, "benben-agent.py"))
agent = importlib.util.module_from_spec(spec)
sys.modules["agent"] = agent
spec.loader.exec_module(agent)

failures = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else f"  {detail}"))
    if not cond:
        failures.append(name)


IN_PNG = (
    "data:image/png;base64,"
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)
OUT_PNG = (
    "data:image/png;base64,"
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
)

user_message = {
    "role": "user",
    "content": [
        {"type": "text", "text": "把这张图的背景改成蓝色"},
        {"type": "image_url", "image_url": {"url": IN_PNG}},
    ],
}

wire: dict = {}


def handler_for(name, reply):
    class _H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            length = int(self.headers.get("Content-Length", 0))
            wire[name] = json.loads(self.rfile.read(length) or b"{}")
            body = json.dumps(reply).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    return _H


REPLIES = {
    # 图像模型在 chat 协议里把图放在 message.content 的 image_url part 上。
    "chat": {
        "choices": [{"message": {
            "role": "assistant",
            "content": [
                {"type": "text", "text": "改好了"},
                {"type": "image_url", "image_url": {"url": OUT_PNG}},
            ],
        }}],
        "usage": {"prompt_tokens": 1, "completion_tokens": 1},
    },
    # Anthropic 用 image block + source。
    "anthropic": {
        "id": "msg_1", "type": "message", "role": "assistant", "model": "m",
        "stop_reason": "end_turn",
        "content": [
            {"type": "text", "text": "改好了"},
            {"type": "image", "source": {
                "type": "base64",
                "media_type": "image/png",
                "data": OUT_PNG.split(",", 1)[1],
            }},
        ],
        "usage": {"input_tokens": 1, "output_tokens": 1},
    },
    # Responses 用 output_image。
    "responses": {
        "id": "resp_1", "object": "response", "status": "completed",
        "output": [
            {"type": "message", "role": "assistant", "content": [
                {"type": "output_text", "text": "改好了"},
                {"type": "output_image", "image_url": OUT_PNG},
            ]},
        ],
        "usage": {"input_tokens": 1, "output_tokens": 1, "total_tokens": 2},
    },
}

servers = []
try:
    for name, reply in REPLIES.items():
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler_for(name, reply))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers.append((name, server))
    ports = {name: server.server_port for name, server in servers}

    clients = {
        "chat": agent.ChatClient(f"http://127.0.0.1:{ports['chat']}/v1", "k", "m", timeout=5),
        "anthropic": agent.AnthropicClient(f"http://127.0.0.1:{ports['anthropic']}", "k", "m", timeout=5),
        "responses": agent.ResponsesClient(f"http://127.0.0.1:{ports['responses']}/v1", "k", "m", timeout=5),
    }

    print("== 一次往返里：输入图送出去 + 出图收回来 ==")
    for name, client in clients.items():
        try:
            reply = client.chat([dict(user_message)], [])
        except Exception as exc:  # noqa: BLE001
            check(f"{name}: 往返不抛异常", False, f"{type(exc).__name__}: {exc}")
            continue
        check(f"{name}: 往返不抛异常", True)

        # 1. 输入图确实发出去了
        sent = json.dumps(wire.get(name, {}), ensure_ascii=False)
        check(f"{name}: 请求里带上了输入图", IN_PNG.split(",", 1)[1] in sent, sent[:200])

        # 2. 出图被解析成 _generated_images
        generated = reply.get("_generated_images")
        check(
            f"{name}: 响应里的图被提取成 _generated_images",
            isinstance(generated, list) and len(generated) == 1,
            generated if generated is not None else list(reply),
        )
        if isinstance(generated, list) and generated:
            url = (generated[0].get("image_url") or {}).get("url", "")
            check(
                f"{name}: 提取到的正是响应里那张图",
                url == OUT_PNG,
                url[:80],
            )

        # 3. 输入图和输出图不能混为一谈
        check(
            f"{name}: 输出图不等于输入图",
            OUT_PNG != IN_PNG and isinstance(generated, list) and generated
            and (generated[0].get("image_url") or {}).get("url") != IN_PNG,
            "输出的图被误当成输入图",
        )

    print("\n== 只有输入图、没有出图时不应凭空造图 ==")
    # 同一批服务器会一直返回出图；这里换一个客户端指向纯文本服务器。
    text_reply = {
        "choices": [{"message": {"role": "assistant", "content": "我不支持出图"}}],
        "usage": {"prompt_tokens": 1, "completion_tokens": 1},
    }
    plain_server = ThreadingHTTPServer(("127.0.0.1", 0), handler_for("plain", text_reply))
    threading.Thread(target=plain_server.serve_forever, daemon=True).start()
    servers.append(("plain", plain_server))
    plain_client = agent.ChatClient(
        f"http://127.0.0.1:{plain_server.server_port}/v1", "k", "m", timeout=5
    )
    plain_reply = plain_client.chat([dict(user_message)], [])
    check(
        "纯文本回复不会挂上图",
        not plain_reply.get("_generated_images"),
        plain_reply.get("_generated_images"),
    )
    check(
        "纯文本回复内容正常",
        "不支持出图" in str(plain_reply.get("content") or ""),
        plain_reply.get("content"),
    )
finally:
    for _name, server in servers:
        server.shutdown()
        server.server_close()

print()
if failures:
    print("FAILED:", ", ".join(failures))
    raise SystemExit(1)
print("all three protocols passed")
