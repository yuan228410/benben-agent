"""http_request 必须能被停止。

用户报的现象：点了停止，spinner 转很久停不下来。

原因是工具走的是裸 urllib：`opener.open()` 阻塞到响应头到达，
`response.read()` 阻塞到 body 结束或 socket 超时。模型请求那条路
（ChatClient）早就用"worker 线程 + socket shutdown"解决了，工具这条路没跟上。
于是一个不可路由的地址、或者一个慢吞吞吐 body 的服务器，会把这一轮卡满
timeout（默认 30s，最大 300s），期间停止按钮形同虚设。

这条测试守住四件事：
  1. 连接阶段挂起时，停止后能迅速退出（不是等满 timeout）；
  2. 读 body 阶段挂起时，同样能迅速退出；
  3. 取消时给出明确的错误，不是含糊的网络错误；
  4. 不取消时，正常请求照常返回，行为没变。

两个坑都只用本机可控的方式复现，不依赖外网：
  - 连接阶段：监听一个端口但永不 accept，用 listen backlog 塞满它；
  - 读 body 阶段：服务器发完响应头后一点点挤 body。

Run: python tests/test_http_request_cancel.py
"""
import importlib.util
import os
import shutil
import socket
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

home = tempfile.mkdtemp(prefix="http-cancel-")
os.environ["HOME"] = home
os.environ["USERPROFILE"] = home
os.environ["BENBEN_CONFIG"] = os.path.join(home, "config.json")
os.environ["BENBEN_HOME"] = home

spec = importlib.util.spec_from_file_location("agent", str(ROOT / "benben-agent.py"))
agent = importlib.util.module_from_spec(spec)
spec.loader.exec_module(agent)

failures = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else f"  {detail}"))
    if not cond:
        failures.append(name)


class SlowBodyHandler(BaseHTTPRequestHandler):
    """声明一个很大的 body，然后一点一点挤出来。

    不处理的话 `read()` 会一直等到 socket 超时，正好模拟用户遇到的卡住。
    """

    def log_message(self, *args):
        pass

    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", "1000000")
        self.end_headers()
        try:
            for _ in range(200):
                self.wfile.write(b"x" * 10)
                self.wfile.flush()
                time.sleep(0.5)
        except Exception:  # noqa: BLE001 - client went away
            pass


slow_server = ThreadingHTTPServer(("127.0.0.1", 0), SlowBodyHandler)
slow_server.daemon_threads = True
threading.Thread(target=slow_server.serve_forever, daemon=True).start()
SLOW_URL = f"http://127.0.0.1:{slow_server.server_port}/"


def start_black_hole():
    """A socket that accepts TCP handshakes at kernel level but never answers.

    ``listen`` with a tiny backlog and no ``accept`` loop keeps the connection
    in SYN_RECV/ESTABLISHED-from-the-client's-point-of-view without ever
    producing a response, so the client blocks reading the status line --
    which is exactly what a dead server does. Doing it locally means the test
    behaves the same on every machine, unlike an unroutable IP whose timeout
    depends on the network.
    """
    hole = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    hole.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    hole.bind(("127.0.0.1", 0))
    hole.listen(0)
    return hole, f"http://127.0.0.1:{hole.getsockname()[1]}/"


hole, DEAD_URL = start_black_hole()

workspace = agent.Workspace(tempfile.mkdtemp(prefix="http-ws-", dir=home))
workspace.approval = lambda *args, **kwargs: True


def run_cancelled(url, stop_after, timeout=60.0, budget=5.0):
    """在设置过 ContextVar 的线程里发起请求，中途停止。

    返回 (停止到退出的耗时, 结果字符串, 线程是否还活着)。
    """
    cancel = threading.Event()
    box = {}

    def run():
        token = agent._current_cancel_event.set(cancel)
        try:
            try:
                result = workspace.http_request(url=url, timeout_seconds=timeout)
                box["result"] = "ok: " + result.splitlines()[0][:60]
            except Exception as exc:  # noqa: BLE001 - the point is what it raises
                box["result"] = f"{type(exc).__name__}: {exc}"
        finally:
            agent._current_cancel_event.reset(token)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    time.sleep(stop_after)
    stop_at = time.monotonic()
    cancel.set()
    thread.join(timeout=budget + 15)
    return time.monotonic() - stop_at, box.get("result", "(没返回)"), thread.is_alive()


print("== 连接阶段被停止 ==")
stopped_in, result, alive = run_cancelled(DEAD_URL, stop_after=1.5)
check("停止后线程退出了", not alive, f"仍在阻塞，退出耗时 {stopped_in:.1f}s")
check("退出很迅速（不是等满 timeout）", stopped_in < 5.0, f"{stopped_in:.2f}s")
check("错误信息说明是用户取消", "cancel" in result.lower(), result)

print("\n== 读 body 阶段被停止 ==")
stopped_in, result, alive = run_cancelled(SLOW_URL, stop_after=1.5)
check("停止后线程退出了", not alive, f"仍在阻塞，退出耗时 {stopped_in:.1f}s")
check("退出很迅速", stopped_in < 5.0, f"{stopped_in:.2f}s")
check("错误信息说明是用户取消", "cancel" in result.lower(), result)

class QuickHandler(BaseHTTPRequestHandler):
    """立即返回一个完整的小响应，用来确认正常路径没被改动影响。"""

    def log_message(self, *args):
        pass

    def do_GET(self):
        body = b"hello"
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


quick_server = ThreadingHTTPServer(("127.0.0.1", 0), QuickHandler)
quick_server.daemon_threads = True
threading.Thread(target=quick_server.serve_forever, daemon=True).start()
QUICK_URL = f"http://127.0.0.1:{quick_server.server_port}/"


print("\n== 不取消时行为不变 ==")
normal = {}
try:
    normal["text"] = workspace.http_request(url=QUICK_URL, timeout_seconds=10.0)
except Exception as exc:  # noqa: BLE001
    normal["error"] = f"{type(exc).__name__}: {exc}"
check("正常请求拿到响应", "HTTP 200" in normal.get("text", ""), normal)
check("响应体完整", "hello" in normal.get("text", ""), normal)

print("\n== 没有 cancel_event 时退回原来的同步路径 ==")
plain = {}
try:
    plain["text"] = workspace.http_request(url=QUICK_URL, timeout_seconds=10.0)
except Exception as exc:  # noqa: BLE001
    plain["error"] = f"{type(exc).__name__}: {exc}"
check("None 时照常工作", "HTTP 200" in plain.get("text", ""), plain)

print("\n== 连接被拒绝时立刻报错（不会挂住） ==")
refused = {}
started = time.monotonic()
try:
    workspace.http_request(url="http://127.0.0.1:1/", timeout_seconds=10.0)
except Exception as exc:  # noqa: BLE001
    refused["error"] = f"{type(exc).__name__}: {exc}"
elapsed = time.monotonic() - started
check("拒绝连接会报错", "error" in refused, refused)
check("不会卡满 timeout", elapsed < 5.0, f"{elapsed:.2f}s")

slow_server.shutdown()
quick_server.shutdown()
hole.close()
shutil.rmtree(home, ignore_errors=True)

print()
if failures:
    print(f"FAILURES: {len(failures)}")
    for name in failures:
        print("  - " + name)
    sys.exit(1)
print("all checks passed")
