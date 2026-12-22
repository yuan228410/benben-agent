"""Web hardening: no internals in 500s, failed-request log, CSRF guard, CSP.

Runs the real `Handler` against a tiny stub app (one router, no sessions) so
the checks stay in-process and can capture stderr.
"""

import contextlib
import importlib.util
import io
import json
import os
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
AGENT = os.path.join(ROOT, "benben-agent.py")
home = tempfile.mkdtemp(prefix="web-hardening-")
os.environ.setdefault("HOME", home)
spec = importlib.util.spec_from_file_location("agent_hardening", AGENT)
agent = importlib.util.module_from_spec(spec)
sys.argv = ["benben-agent.py"]
spec.loader.exec_module(agent)

failures = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else f"  {detail}"))
    if not cond:
        failures.append(name)


class _Registry:
    def evict_idle(self):
        pass


class _App:
    def __init__(self):
        self.registry = _Registry()
        self.router = agent.Router()
        self.client = None
        self.connection = None
        self.token = ""
        self.token_bytes = b""


def _boom(self, request):
    raise RuntimeError("secret /home/me/.benben-agent/config.json leaked")


def _echo(self, request):
    self._json(200, {"ok": True, "body": request.body})


app = _App()
app.router.add("GET", "/api/boom", _boom, auth="none")
app.router.add("GET", "/", agent.route_get_root, auth="none")
app.router.add("POST", "/api/echo", _echo, auth="header", body=True)

previous_app = getattr(agent.Handler, "app", None)
agent.Handler.app = app
server = ThreadingHTTPServer(("127.0.0.1", 0), agent.Handler)
threading.Thread(target=server.serve_forever, daemon=True).start()
base = f"http://127.0.0.1:{server.server_address[1]}"


def request(path, method="GET", body=None, headers=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(base + path, data=data, method=method)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    for key, value in (headers or {}).items():
        req.add_header(key, value)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, dict(resp.headers), resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers), exc.read().decode("utf-8", "replace")


try:
    # ---- 500 body must not echo the exception ------------------------------- #
    def wait_for_log(stream, needle, timeout=3.0):
        """等到某行日志出现在 stream 里再离开 redirect_stderr。

        `_access_log` 跑在 `_dispatch` 的 finally 里，比响应写完还晚一步：
        客户端收到响应就退出 redirect，那时日志可能还没打印，偶尔会抓不到。
        """
        deadline = time.time() + timeout
        while needle not in stream.getvalue() and time.time() < deadline:
            time.sleep(0.01)

    err = io.StringIO()
    with contextlib.redirect_stderr(err):
        status, _headers, body = request("/api/boom")
        wait_for_log(err, "[web] 500 GET /api/boom")
    log = err.getvalue()
    check("internal error is a 500", status == 500, status)
    payload = json.loads(body)
    message = str(payload.get("error"))
    check("500 does not leak the exception text", "secret" not in body and "RuntimeError" not in body, body)
    check("500 carries a short error id", "internal error (id " in message, message)
    check("traceback still reaches stderr", "RuntimeError" in log and "internal error id=" in log, log[-300:])
    check("failed request is logged", "[web] 500 GET /api/boom" in log, log[-300:])

    # ---- 404 logged, 200 not logged ---------------------------------------- #
    err = io.StringIO()
    with contextlib.redirect_stderr(err):
        status, _headers, _body = request("/api/nope")
        ok_status, _headers, _body = request("/api/echo", "POST", {"x": 1})
        wait_for_log(err, "[web] 404 GET /api/nope")
    log = err.getvalue()
    check("unknown path is 404", status == 404, status)
    check("404 is logged", "[web] 404 GET /api/nope" in log, log)
    check("successful POST is 200", ok_status == 200, ok_status)
    check("2xx is not logged", "200 POST" not in log, log)

    # ---- cross-origin POST is refused -------------------------------------- #
    status, _headers, body = request(
        "/api/echo", "POST", {"x": 1}, {"Origin": "http://evil.example"}
    )
    check("foreign Origin POST is 403", status == 403, status)
    check("refusal says why", "cross-origin" in body, body)
    status, _headers, _body = request(
        "/api/echo", "POST", {"x": 1}, {"Origin": base}
    )
    check("same-origin POST allowed", status == 200, status)
    status, _headers, body = request(
        "/api/echo", "POST", {"x": 1}, {"Sec-Fetch-Site": "cross-site"}
    )
    check("Sec-Fetch-Site cross-site refused", status == 403, status)
    status, _headers, _body = request("/api/echo", "POST", {"x": 1})
    check("no Origin header (curl) still allowed", status == 200, status)
    with contextlib.redirect_stderr(io.StringIO()):
        check("GET is unaffected by origin check", request("/api/boom")[0] == 500)

    # ---- CSP on the HTML page ---------------------------------------------- #
    status, headers, body = request("/")
    lowered = {key.lower(): value for key, value in headers.items()}
    check("root page is 200", status == 200, status)
    check("CSP header present", "content-security-policy" in lowered, sorted(lowered))
    csp = lowered.get("content-security-policy", "")
    check("CSP blocks foreign origins", "default-src 'self'" in csp, csp)
    check("CSP allows blob: scripts (xterm loader)", "script-src 'self' 'unsafe-inline' blob:" in csp, csp)
    check("CSP forbids framing", "frame-ancestors 'none'" in csp, csp)

    # ---- frontend reconnect storms are bounded ----------------------------- #
    html = agent.WEB_HTML
    check(
        "tcLoad action retry is bounded",
        "async function tcLoad(sid, params={}, retry=0)" in html
        and "params.action && retry < 1" in html,
    )
    check(
        "terminal stream reconnect backs off",
        "Math.min(10000, tab.reconnectDelay * 2)" in html,
    )
    # token 从 URL 读进来后立刻从地址栏抹掉，避免复制/收藏/Referer 泄露。
    check(
        "token is scrubbed from the address bar",
        'history.replaceState(null, "", location.pathname + location.hash)' in html
        and html.index("history.replaceState") < html.index("let currentSession"),
    )
finally:
    server.shutdown()
    if previous_app is not None:
        agent.Handler.app = previous_app

print()
if failures:
    print("FAILURES:", failures)
    raise SystemExit(1)
print("all web hardening checks passed")
