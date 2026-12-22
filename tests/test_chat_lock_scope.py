"""检查对话回合不持有全局锁，且锁的范围是"每个会话"而不是进程级。

历史问题（单会话时代）：`_handle_chat_inner` 的 `with lock` 覆盖了 149 行，
把整个 run_turn 和每一次 SSE 写入都锁在里面。一个回合可能持续几分钟，这
期间 /api/open、/api/runtime（前端每 5 秒轮询）、/api/compact 全部阻塞；
_sse 往半开连接写入时还会阻塞到 socket 超时（30 秒），整个 Web 服务挂起。

多会话之后结论不变，但锁的归属变了：每个会话有自己的锁
（WebSession._lock），它只包住"准备回合"和"收尾"，run_turn 与事件推送在
锁外执行。同一个会话靠 _active 保证同时只有一个回合；不同会话之间完全不
互相阻塞。
"""
from __future__ import annotations

import ast
import json
import os
import re
import shutil
import socket as _socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
AGENT = ROOT / "benben-agent.py"
failures = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else f" {detail}"))
    if not cond:
        failures.append(name)


source = AGENT.read_text(encoding="utf-8")
tree = ast.parse(source)


def find_func(name, container=None):
    scope = container if container is not None else tree
    for node in ast.walk(scope):
        if isinstance(node, ast.FunctionDef) and node.name == name:
            return node
    return None


def find_class(name):
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and node.name == name:
            return node
    return None


print("== 静态检查：不存在进程级对话锁 ==")

# 老的进程级单例必须已经消失，否则"多会话并行"只是表面功夫。
for legacy in ("chat_state", "approval_state", "SessionRuntime"):
    check(f"{legacy} is gone", legacy not in source, legacy)

check("SessionRegistry exists", find_class("SessionRegistry") is not None)
check("WebSession exists", find_class("WebSession") is not None)
check(
    "per-session run slot instead of a global one",
    "_active" in source and "def begin_turn" in source,
)

print("\n== 静态检查：会话锁的范围 ==")

web_session = find_class("WebSession")
check("WebSession class found", web_session is not None)

inner = find_func("_handle_chat_inner")
check("_handle_chat_inner exists", inner is not None)

# 在 _handle_chat_inner 里，run_turn 和 SSE 写入都不能发生在会话锁内。
lock_blocks = []
run_turn_line = None
sse_lines = []
if inner is not None:
    for node in ast.walk(inner):
        if isinstance(node, ast.With) and node.items:
            for item in node.items:
                expr = item.context_expr
                name = getattr(expr, "attr", None) or getattr(expr, "id", None)
                if name in ("lock", "_lock"):
                    lock_blocks.append((node.lineno, node.end_lineno))
        if (isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "run_turn"):
            run_turn_line = node.lineno
        if isinstance(node, ast.Attribute) and node.attr == "_sse":
            sse_lines.append(node.lineno)

check("run_turn is called from _handle_chat_inner", run_turn_line is not None,
      run_turn_line)
check("no lock is held inside _handle_chat_inner", not lock_blocks, lock_blocks)
if run_turn_line and lock_blocks:
    inside = [b for b in lock_blocks if b[0] <= run_turn_line <= b[1]]
    check("run_turn runs outside the session lock", not inside,
          f"line {run_turn_line} inside {inside}")
if sse_lines and lock_blocks:
    inside_sse = [ln for ln in sse_lines
                  if any(b[0] <= ln <= b[1] for b in lock_blocks)]
    check("SSE writes happen outside the session lock", not inside_sse,
          inside_sse)

# 会话锁只在 WebSession 自己的方法里使用，处理器不应直接抓它。
handler = find_class("Handler")
if handler is not None:
    direct = [
        node.lineno
        for node in ast.walk(handler)
        if isinstance(node, ast.Attribute)
        and node.attr == "lock"
        and isinstance(node.value, ast.Name)
        and node.value.id in ("session", "runtime_state", "live_state")
    ]
    check("handler does not reach into a session's lock", not direct, direct)

print("\n== 静态检查：准备回合在会话内部完成 ==")
check("prepare_turn owns the append+compact", "def prepare_turn" in source)
check(
    "prepare_turn runs under the session lock",
    web_session is not None and find_func("prepare_turn", web_session) is not None,
)
prep = find_func("prepare_turn", web_session) if web_session is not None else None
if prep is not None:
    has_lock = any(
        isinstance(node, ast.With)
        and any(getattr(item.context_expr, "attr", "") == "_lock"
                for item in node.items)
        for node in ast.walk(prep)
    )
    check("prepare_turn takes _lock", has_lock)

print("\n== 运行时检查：会话并行不互相阻塞 ==")

home = tempfile.mkdtemp(prefix="benben-lock-")
log_path = Path(home) / "server.log"
log_handle = open(log_path, "w")
env = dict(os.environ)
env["HOME"] = home
env["BENBEN_AGENT_HOME"] = str(Path(home) / ".benben-agent")
# max_retries=0：这个服务没配真实模型，回合必然连接失败；默认 5 次退避重试
# 会把整个文件从 3 秒拖到 35 秒。这里验的是会话锁范围，不是重试。
# BENBEN_CONFIG 必须一起覆盖：runner 会传一个指向自己沙箱的 BENBEN_CONFIG，
# 它的优先级比 BENBEN_AGENT_HOME 高，不覆盖的话下面这份 config 读不到。
_agent_home = Path(home) / ".benben-agent"
_agent_home.mkdir(parents=True, exist_ok=True)
_config_path = _agent_home / "config.json"
_config_path.write_text('{"defaults": {"max_retries": 0}}', encoding="utf-8")
env["BENBEN_CONFIG"] = str(_config_path)


def _free_port() -> int:
    """Pick a port nothing is listening on.

    A fixed port made this test flaky: when another test in the suite held it,
    the server failed to bind and every runtime check below failed for a reason
    that had nothing to do with the lock.
    """
    with _socket.socket(_socket.AF_INET, _socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


PORT = _free_port()

process = subprocess.Popen(
    [sys.executable, str(AGENT), "--web", "--web-token", "--port", str(PORT),
     "--no-shell", "--plain"],
    stdout=log_handle, stderr=subprocess.STDOUT, cwd=str(ROOT), env=env)

token = None
for _ in range(80):
    time.sleep(0.5)
    if log_path.exists():
        text = log_path.read_text(errors="replace")
        m = re.search(r"[?&]token=(\S+)", text)
        if m:
            token = m.group(1)
            break

BASE = f"http://127.0.0.1:{PORT}"


def call(path, body=None, timeout=15):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        BASE + path, data=data,
        headers={"X-Token": token, "Content-Type": "application/json"})
    started = time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return round((time.monotonic() - started) * 1000, 1), resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        return round((time.monotonic() - started) * 1000, 1), exc.code, exc.read()
    except Exception as exc:  # noqa: BLE001
        return -1, 0, repr(exc).encode()


def new_session() -> str:
    _, _, payload = call("/api/new", body={})
    return json.loads(payload)["session"]


try:
    check("server started with a token", bool(token),
          (log_path.read_text(errors="replace")[-400:]
           if log_path.exists() else "no log"))

    if token:
        print("      (busy 窗口由真实模型调用决定，可能极短；这里只验证")
        print("       端点可达且不发生锁死，不依赖抓到 busy 的瞬间)")

        a = new_session()
        b = new_session()

        # 空闲时三个端点都要正常，而且必须是"每个会话"各自可查。
        for path in (
            f"/api/runtime?session={a}",
            f"/api/state?session={a}",
            "/api/settings",
        ):
            ms, status, _ = call(path)
            check(f"{path.split('?')[0]} responds when idle",
                  status == 200 and 0 <= ms < 3000, f"{ms} ms status={status}")

        # 两个会话的 runtime 互不影响：一个 busy 不该让另一个也 busy。
        _, _, payload_a = call(f"/api/runtime?session={a}")
        _, _, payload_b = call(f"/api/runtime?session={b}")
        check("each session reports its own busy flag",
              b'"busy":false' in payload_a.replace(b" ", b"")
              and b'"busy":false' in payload_b.replace(b" ", b""),
              (payload_a[:80], payload_b[:80]))

        # 打开一个不存在的会话：路由可达，404 不挂住。
        ms, status, _ = call("/api/open", body={"session": "deadbeef"})
        check("/api/open answers (does not hang)", status in (404, 409),
              f"{status} in {ms} ms")

        # 同一会话的第二个回合会被拒绝。这里没有可用凭据，回合会立刻失败，
        # 抓不到 busy 窗口，所以直接检查服务端的互斥入口存在且被调用：
        #   begin_turn() 返回 False -> _error(409, "already has a running turn")
        check(
            "same-session guard is wired",
            "already has a running turn" in source
            and "if not session.begin_turn()" in source,
        )

        # 请求本身仍要能正常应答（失败也要是干净的失败，而不是挂住）。
        ms, status, payload = call(
            "/api/chat/stream", body={"message": "hello", "session": a}, timeout=25
        )
        check(
            "a turn answers or fails cleanly",
            status == 200 or 400 <= status < 600,
            f"{status} {payload[:120]}",
        )

        # 回合结束后 active 一定被清掉（finally 分支有效）。
        for _ in range(60):
            time.sleep(0.2)
            _, _, payload = call(f"/api/runtime?session={a}")
            if payload and b'"busy":false' in payload.replace(b" ", b""):
                break
        _, _, payload = call(f"/api/runtime?session={a}")
        busy_after = b'"busy":true' in (payload or b"").replace(b" ", b"")
        check("worker clears busy after a failed turn", not busy_after,
              payload[:120] if payload else "no response")

        # 另一个会话始终可用：并行不会把服务卡住。
        ms, status, _ = call(f"/api/runtime?session={b}")
        check("other session stays responsive", status == 200 and ms < 3000,
              f"{ms} ms status={status}")

    log_handle.flush()
    log = log_path.read_text(errors="replace")
    check("no unhandled traceback in server log", "Traceback" not in log,
          log[log.find("Traceback"):][:400] if "Traceback" in log else "")
finally:
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
    log_handle.close()
    shutil.rmtree(home, ignore_errors=True)

print()
if failures:
    print("FAILURES: %s" % ", ".join(failures))
    raise SystemExit(1)
print("all lock scope checks passed")
