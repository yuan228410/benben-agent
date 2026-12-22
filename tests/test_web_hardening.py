"""检查 Web 服务的健壮性：畸形请求不能挂起线程，未预期异常要返回 500。

历史问题：
- do_POST 用 rfile.read(Content-Length) 直接阻塞读取，客户端声明一个很大的
  长度却不发送数据时，handler 线程会永久卡住。每个连接一个线程，几个这样的
  请求就能耗尽服务。
- do_GET / do_POST 没有顶层异常兜底，未预期的内部异常会让连接直接断开，
  客户端拿到 reset 而不是可读的错误。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import socket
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


home = tempfile.mkdtemp(prefix="web-hardening-")
log_path = os.path.join(home, "web.log")
log_handle = open(log_path, "w+", encoding="utf-8")
# 缩短体读取超时，让测试跑得快
env = dict(
    os.environ,
    HOME=home,
    OPENAI_API_KEY="dummy",
    BENBEN_WEB_BODY_TIMEOUT="1",
)
process = subprocess.Popen(
    [sys.executable, str(AGENT), "--web", "--web-token", "--port", "0", "--host", "127.0.0.1"],
    stdout=log_handle,
    stderr=log_handle,
    env=env,
    cwd=home,
)

try:
    port = token = None
    for _ in range(600):
        log_handle.flush()
        text = open(log_path, encoding="utf-8").read()
        match = re.search(r"http://127\.0\.0\.1:(\d+)/\?token=([\w-]+)", text)
        if match:
            port, token = int(match.group(1)), match.group(2)
            break
        time.sleep(0.05)

    check("web server started", port is not None, open(log_path, encoding="utf-8").read()[:300])

    if port:
        def raw(method, path, body=b"", headers=None, timeout=10):
            sock = socket.create_connection(("127.0.0.1", port), timeout=timeout)
            hdrs = {"Host": "127.0.0.1", "X-Token": token}
            if headers:
                hdrs.update(headers)
            if body and "Content-Length" not in hdrs:
                hdrs["Content-Length"] = str(len(body))
            req = f"{method} {path} HTTP/1.1\r\n"
            req += "".join(f"{k}: {v}\r\n" for k, v in hdrs.items())
            req += "\r\n"
            try:
                sock.sendall(req.encode() + body)
                # 响应头和正文可能分多个 TCP 段到达，循环读到连接结束或
                # 攒够 Content-Length，避免只 recv 一次拿到空体。
                data = b""
                deadline = time.time() + timeout
                while time.time() < deadline:
                    try:
                        chunk = sock.recv(4096)
                    except socket.timeout:
                        break
                    if not chunk:
                        break
                    data += chunk
                    head, sep, rest = data.partition(b"\r\n\r\n")
                    if sep:
                        match = re.search(rb"Content-Length:\s*(\d+)", head, re.I)
                        if match and len(rest) >= int(match.group(1)):
                            break
                        if not match:
                            break
            except socket.timeout:
                return None, b""
            finally:
                sock.close()
            if not data:
                return None, b""
            head, _, rest = data.partition(b"\r\n\r\n")
            status = head.split(b"\r\n")[0]
            return status, rest

        # --- Content-Length 撒谎必须被超时打断，而不是挂住线程 ---
        started = time.time()
        status, body = raw(
            "POST", "/api/chat", b"{'a':",
            headers={"Content-Length": "100", "Content-Type": "application/json"},
            timeout=20,
        )
        elapsed = time.time() - started
        check("lying Content-Length answers within timeout",
              status is not None, f"no response after {elapsed:.1f}s")
        if status:
            check("lying Content-Length returns 408",
                  b"408" in status, status)
            check("lying Content-Length explains why",
                  b"timed out" in body.lower(), body[:120])
        # 体读取超时是 1 秒；留出余量以吸收并行测试时的调度抖动
        check("lying Content-Length released the thread quickly",
              elapsed < 12, f"{elapsed:.1f}s")

        # --- 负数 Content-Length 直接拒绝 ---
        status, body = raw(
            "POST", "/api/chat", b"",
            headers={"Content-Length": "-1"},
        )
        check("negative Content-Length rejected", status is not None and b"400" in status, status)

        # --- 非数字 Content-Length ---
        status, body = raw(
            "POST", "/api/chat", b"",
            headers={"Content-Length": "abc"},
        )
        check("non-numeric Content-Length rejected",
              status is not None and b"400" in status, status)

        # --- 正常请求仍然通过（畸形参数应被业务校验拒绝，而不是连接层挂掉） ---
        status, body = raw(
            "POST", "/api/chat", json.dumps({"message": 123}).encode(),
            headers={"Content-Type": "application/json"},
        )
        check("normal request still works",
              status is not None and b"400" in status, f"{status} {body[:120]}")
        check("normal request returns a JSON error body",
              b"error" in body.lower(), body[:120])

        # --- 大量半开连接不应该拖死服务 ---
        idle = []
        for _ in range(15):
            try:
                sock = socket.create_connection(("127.0.0.1", port), timeout=2)
                sock.sendall(
                    f"POST /api/chat HTTP/1.1\r\nHost: x\r\nX-Token: {token}\r\n"
                    f"Content-Length: 500000\r\n\r\n".encode()
                )
                idle.append(sock)
            except OSError:
                pass
        check("half-open sockets established", len(idle) >= 10, len(idle))
        started = time.time()
        try:
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/health", headers={"X-Token": token}
            )
            with urllib.request.urlopen(req, timeout=8) as resp:
                healthy = resp.status == 200
        except Exception as exc:  # noqa: BLE001
            healthy = False
            print(f"     health check failed: {exc!r}")
        check("server stays responsive with idle sockets",
              healthy, f"{time.time() - started:.1f}s")
        for sock in idle:
            sock.close()

        # --- 顶层异常兜底：handler 里应该定义了 handle_one_request ---
    source = AGENT.read_text(encoding="utf-8")
    check("handler overrides handle_one_request",
          "def handle_one_request(self)" in source)
    if "def handle_one_request(self)" in source:
        block = source.split("def handle_one_request(self)", 1)[1][:2000]
        check("catch-all handles arbitrary exceptions",
              "except Exception" in block, "")
        check("catch-all returns a 500", "500" in block, "")
        # 顶层兜底的 500 现在统一走 _internal_error()：它打 traceback、记 id，
        # 回给客户端的只有 id（不回显异常原文）。
        check("catch-all logs the traceback",
              "traceback.print_exc" in block
              or ("_internal_error(" in block
                  and "traceback.print_exc" in source.split("def _internal_error", 1)[-1][:2000]),
              "")
        check("socket timeout set before dispatching",
              "settimeout(" in block, "")
    check("body reader rejects negative length",
          "if length < 0:" in source)
    check("body reader guards short reads",
          "incomplete request body" in source)

    # SSE 写入必须捕获 socket.timeout。它不是 ConnectionError 的子类，
    # 只捕获 ConnectionError 时异常会穿透到 chat 工作线程，导致
    # chat_state["active"] 一直为 True，前端表现为"显示已停止但按钮永久置灰"。
    check("sse write catches socket.timeout via OSError",
          re.search(r"except \(ConnectionError, OSError\):\s*\n\s*# socket\.timeout",
                    source) is not None,
          "sse handler still catches only ConnectionError")
    senders = re.findall(r"except \(ConnectionError, OSError\):", source)
    old_form = re.findall(r"^\s+except ConnectionError:$", source, re.M)
    check("every response writer tolerates socket timeouts",
          not old_form, old_form)
    check("all response writers were converted", len(senders) >= 4, len(senders))

finally:
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
    log_handle.close()
    log = open(log_path, encoding="utf-8").read()
    check("no unhandled traceback in server log",
          "Traceback" not in log,
          log[log.find("Traceback"):log.find("Traceback") + 500] if "Traceback" in log else "")
    shutil.rmtree(home, ignore_errors=True)

print()

# ---------- Host 头白名单：挡 DNS rebinding，但别挡住正常访问 ----------
# rebinding 里 Origin 和 Host 都是攻击者域名，Origin 对比天然放行，只能靠
# Host 白名单。反过来说，--host 非回环就是为了让别的机器访问，此时用户会用
# 网卡 IP 当 Host——那个 IP 枚举不完（Docker/VPN 随时新增网卡），不能一律拒。
def host_status(port_, host_header, path="/"):
    sock = socket.create_connection(("127.0.0.1", port_), timeout=10)
    try:
        request = f"GET {path} HTTP/1.1\r\nHost: {host_header}\r\nConnection: close\r\n\r\n"
        sock.sendall(request.encode())
        data = sock.recv(4096)
    except OSError as exc:
        return f"error: {exc!r}"
    finally:
        sock.close()
    return data.split(b"\r\n", 1)[0].decode("latin-1") if data else ""


def start_bound(bind_host, prefix, extra_env=None):
    """Start a no-token server on *bind_host*; return (proc, port, cleanup)."""
    bind_home = tempfile.mkdtemp(prefix=prefix)
    bind_log = os.path.join(bind_home, "web.log")
    bind_handle = open(bind_log, "w+", encoding="utf-8")
    bind_proc = subprocess.Popen(
        [sys.executable, str(AGENT), "--web", "--no-web-token", "--port", "0",
         "--host", bind_host],
        stdout=bind_handle,
        stderr=bind_handle,
        env=dict(os.environ, HOME=bind_home, **(extra_env or {})),
        cwd=bind_home,
    )
    found = None
    for _ in range(600):
        bind_handle.flush()
        match = re.search(r"http://[\d.]+:(\d+)/", open(bind_log, encoding="utf-8").read())
        if match:
            found = int(match.group(1))
            break
        time.sleep(0.05)

    def cleanup():
        bind_proc.terminate()
        try:
            bind_proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            bind_proc.kill()
        bind_handle.close()
        shutil.rmtree(bind_home, ignore_errors=True)

    return bind_proc, found, cleanup


loop_proc, loop_port, loop_cleanup = start_bound("127.0.0.1", "web-host-loop-")
try:
    check("loopback-bound server started", loop_port is not None)
    if loop_port:
        check("loopback bind rejects a foreign IP Host",
              "403" in host_status(loop_port, f"10.1.2.3:{loop_port}"),
              host_status(loop_port, f"10.1.2.3:{loop_port}"))
        check("loopback bind rejects a foreign domain Host",
              "403" in host_status(loop_port, "rebind.attacker.test"),
              host_status(loop_port, "rebind.attacker.test"))
        check("loopback bind still accepts localhost",
              "200" in host_status(loop_port, f"localhost:{loop_port}"),
              host_status(loop_port, f"localhost:{loop_port}"))
finally:
    loop_cleanup()

lan_proc, lan_port, lan_cleanup = start_bound("0.0.0.0", "web-host-lan-")
try:
    check("lan-bound server started", lan_port is not None)
    if lan_port:
        check("lan bind accepts loopback Host",
              "200" in host_status(lan_port, f"127.0.0.1:{lan_port}"),
              host_status(lan_port, f"127.0.0.1:{lan_port}"))
        check("lan bind accepts a NIC IP Host",
              "200" in host_status(lan_port, f"10.1.2.3:{lan_port}"),
              host_status(lan_port, f"10.1.2.3:{lan_port}"))
        check("lan bind still refuses a domain Host",
              "403" in host_status(lan_port, "rebind.attacker.test"),
              host_status(lan_port, "rebind.attacker.test"))
finally:
    lan_cleanup()

# 行为断言：导入模块后验证「同一 app 的第二个请求不再触发 getaddrinfo」。
# 以前这里是两条源码字符串匹配，改个变量名就红、真的重复计算反而抓不到。
import importlib.util
_spec = importlib.util.spec_from_file_location("agent_for_hostcheck", str(AGENT))
agent = importlib.util.module_from_spec(_spec)
import sys as _sys
_sys.modules["agent_for_hostcheck"] = agent
_spec.loader.exec_module(agent)
_addrinfo_calls = []
_real_addrinfo = socket.getaddrinfo
def _counting_addrinfo(*args, **kwargs):
    _addrinfo_calls.append(args)
    return _real_addrinfo(*args, **kwargs)
try:
    socket.getaddrinfo = _counting_addrinfo
    first = agent._web_allowed_hosts("127.0.0.1")
    second = agent._web_allowed_hosts("127.0.0.1")
finally:
    socket.getaddrinfo = _real_addrinfo
check("host whitelist is stable across calls", first == second, sorted(first ^ second))
check("whitelist helper itself does not blow up on empty bind",
      bool(agent._web_allowed_hosts("")), sorted(agent._web_allowed_hosts(""))[:5])
# Handler._allowed_hosts 的 app 级缓存：第二个请求不吃 getaddrinfo。
class _StubApp:
    allowed_hosts = None
    bind_host = "127.0.0.1"
_stub = agent.Handler.__new__(agent.Handler)
_stub.app = _StubApp()
_addrinfo_calls.clear()
try:
    socket.getaddrinfo = _counting_addrinfo
    a1 = _stub._allowed_hosts()
    calls_after_first = len(_addrinfo_calls)
    a2 = _stub._allowed_hosts()
    cached_ok = len(_addrinfo_calls) == calls_after_first and a1 == a2
finally:
    socket.getaddrinfo = _real_addrinfo
check("app caches the whitelist across requests", cached_ok)

# 反向代理（nginx/caddy 默认转发 Host: <域名>）与自定义域名：域名一律 403 会把
# 这类部署全挡掉，所以留了一个显式声明的口子。
proxy_proc, proxy_port, proxy_cleanup = start_bound(
    "127.0.0.1", "web-host-proxy-",
    {"BENBEN_WEB_ALLOWED_HOSTS": "agent.example.com,proxy.internal:8443"},
)
try:
    check("proxy-host server started", proxy_port is not None)
    if proxy_port:
        check("declared domain Host is accepted",
              "200" in host_status(proxy_port, "agent.example.com"),
              host_status(proxy_port, "agent.example.com"))
        check("declared Host ignores the port and case",
              "200" in host_status(proxy_port, "PROXY.internal:8443"),
              host_status(proxy_port, "PROXY.internal:8443"))
        check("undeclared domain is still refused",
              "403" in host_status(proxy_port, "rebind.attacker.test"),
              host_status(proxy_port, "rebind.attacker.test"))
finally:
    proxy_cleanup()

if failures:
    print("FAILURES: %s" % ", ".join(failures))
    raise SystemExit(1)
print("all web hardening checks passed")
