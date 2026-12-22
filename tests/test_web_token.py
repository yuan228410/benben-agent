"""Web token 默认启用，--no-web-token 可显式关闭。

默认页面要 ?token=，API 要 X-Token，缺了或不对都 403；--no-web-token 时
本机 UI/API 直接可用。配置 defaults.web.token 也可覆盖默认值。
"""
import http.client
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import unquote, urlsplit

AGENT = str(Path(__file__).resolve().parents[1] / "benben-agent.py")
failures = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else f" {detail}"))
    if not cond:
        failures.append(name)


def request(url, token_header=None, method="GET", payload=None):
    """Return (status, body) without following redirects or raising on 4xx."""
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, method=method)
    if token_header is not None:
        req.add_header("X-Token", token_header)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", "replace")
    except (urllib.error.URLError, OSError) as exc:
        return None, str(exc)


def call(url, method="GET", headers=None, payload=None):
    """Return (status, lowercased headers, body) without raising on 4xx."""
    parts = urlsplit(url)
    target = parts.path or "/"
    if parts.query:
        target += "?" + parts.query
    body = None
    hdrs = dict(headers or {})
    if payload is not None:
        body = json.dumps(payload).encode("utf-8")
        hdrs.setdefault("Content-Type", "application/json")
    conn = http.client.HTTPConnection(parts.hostname, parts.port, timeout=10)
    try:
        conn.request(method, target, body=body, headers=hdrs)
        resp = conn.getresponse()
        text = resp.read().decode("utf-8", "replace")
        return resp.status, {k.lower(): v for k, v in resp.getheaders()}, text
    finally:
        conn.close()


def start(extra_args, home):
    workspace = tempfile.mkdtemp(prefix="web-token-ws-")
    env = dict(
        os.environ,
        HOME=home,
        BENBEN_CONFIG=os.path.join(home, ".benben-agent", "config.json"),
    )
    proc = subprocess.Popen(
        [sys.executable, AGENT, "--web", "--no-env", "--port", "0",
         "--base-url", "http://127.0.0.1:1/v1", "--api-key", "k", "-m", "m",
         "--cwd", workspace, *extra_args],
        cwd=os.path.dirname(AGENT),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
    )
    url = ""
    deadline = time.time() + 40
    while time.time() < deadline:
        line = proc.stdout.readline()
        if not line:
            if proc.poll() is not None:
                break
            continue
        match = re.search(r"web ui: (\S+)", line)
        if match:
            url = match.group(1)
            break
    return proc, url


def stop(proc):
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()


# ---------- 默认：需要 token ----------
home = tempfile.mkdtemp(prefix="web-token-default-")
os.makedirs(os.path.join(home, ".benben-agent"), exist_ok=True)
proc, url = start([], home)
try:
    check("default server started", bool(url), url or "(no url line)")
    if url:
        check("default url carries token", "token=" in url, url)
        token = url.rsplit("token=", 1)[1]
        base = url.split("?")[0].rstrip("/")
        status, _ = request(base + "/")
        check("default page rejects missing", status == 403, status)
        status, _ = request(base + "/?token=" + token)
        check("default page accepts correct", status == 200, status)
        status, _ = request(base + "/api/settings")
        check("default api rejects missing", status == 403, status)
        status, _ = request(base + "/api/settings", token_header=token)
        check("default api accepts correct", status == 200, status)
        status, body = request(base + "/api/terminal", token_header=token)
        terminal = json.loads(body) if status == 200 else {}
        check(
            "default terminal is enabled",
            status == 200 and terminal.get("token_required") is True
            and terminal.get("local_available") is True,
            terminal,
        )
finally:
    stop(proc)

# ---------- --no-web-token：本机免 token ----------
home_off = tempfile.mkdtemp(prefix="web-notoken-")
os.makedirs(os.path.join(home_off, ".benben-agent"), exist_ok=True)
proc, url = start(["--no-web-token"], home_off)
try:
    check("no-token server started", bool(url), url or "(no url line)")
    if url:
        check("no-token url has no token param", "token=" not in url, url)
        base = url.rstrip("/")
        status, _ = request(base + "/")
        check("no-token page open", status == 200, status)
        status, _ = request(base + "/api/settings")
        check("no-token api open", status == 200, status)
        status, _ = request(base + "/api/settings", token_header="anything")
        check("no-token ignores token header", status == 200, status)
        status, body = request(base + "/api/terminal")
        terminal = json.loads(body) if status == 200 else {}
        check(
            "no-token terminal stays available",
            status == 200 and terminal.get("token_required") is False,
            terminal,
        )
        if terminal.get("local_available"):
            status, body = request(
                base + "/api/terminal/open",
                method="POST",
                payload={"kind": "local", "cols": 80, "rows": 24},
            )
            opened = json.loads(body) if status == 200 else {}
            terminal_id = (opened.get("terminal") or {}).get("id")
            check(
                "no-token terminal opens without header",
                status == 200 and bool(terminal_id),
                opened,
            )
            if terminal_id:
                request(
                    base + "/api/terminal/close",
                    method="POST",
                    payload={"id": terminal_id},
                )
finally:
    stop(proc)

# ---------- --web-token：和以前一样 ----------
home2 = tempfile.mkdtemp(prefix="web-token-")
os.makedirs(os.path.join(home2, ".benben-agent"), exist_ok=True)
proc, url = start(["--web-token"], home2)
try:
    check("token server started", bool(url), url or "(no url line)")
    if url:
        check("token url carries token param", "token=" in url, url)
        token = url.rsplit("token=", 1)[1]
        base = url.split("?")[0].rstrip("/")
        status, _ = request(base + "/")
        check("token page rejects missing", status == 403, status)
        status, _ = request(base + "/?token=" + token)
        check("token page accepts correct", status == 200, status)
        status, _ = request(base + "/?token=wrong")
        check("token page rejects wrong", status == 403, status)
        status, _ = request(base + "/api/settings")
        check("token api rejects missing", status == 403, status)
        status, _ = request(base + "/api/settings", token_header=token)
        check("token api accepts correct", status == 200, status)
        status, _ = request(base + "/api/settings", token_header="wrong")
        check("token api rejects wrong", status == 403, status)
        # healthz 一直免 token，监控要用。
        status, _ = request(base + "/healthz")
        check("healthz stays open", status == 200, status)
finally:
    stop(proc)

# ---------- 地址栏抹掉 token 后刷新仍要能用（鉴权 cookie） ----------
# 前端拿到 token 就 replaceState 把 ?token= 抹掉（防复制/收藏/Referer 泄露），
# 浏览器原地刷新带不回 query。首次带合法 token 打开页面时下发 HttpOnly
# cookie，刷新和 API 请求靠它继续工作。
home6 = tempfile.mkdtemp(prefix="web-token-cookie-")
os.makedirs(os.path.join(home6, ".benben-agent"), exist_ok=True)
proc, url = start(["--web-token"], home6)
try:
    check("cookie server started", bool(url), url or "(no url line)")
    if url:
        token = url.rsplit("token=", 1)[1]
        base = url.split("?")[0].rstrip("/")
        port = urlsplit(base).port
        # cookie 名带端口：同一台机器开两个 --web 时互不覆盖。
        cookie_name = f"benben_web_token_{port}"
        status, headers, _ = call(base + "/?token=" + token)
        check("page load with token succeeds", status == 200, status)
        cookie_header = headers.get("set-cookie", "")
        check("page load sets the auth cookie",
              cookie_header.startswith(cookie_name + "="), cookie_header)
        check("cookie is HttpOnly", "httponly" in cookie_header.lower(), cookie_header)
        check("cookie is SameSite=Strict", "samesite=strict" in cookie_header.lower(), cookie_header)
        value = cookie_header.split(cookie_name + "=", 1)[-1].split(";", 1)[0]
        cookie = cookie_name + "=" + value
        check("cookie carries the token", unquote(value) == token, (unquote(value), token))
        # 刷新：没有 query，只带 cookie
        status, headers_refresh, body = call(base + "/", headers={"Cookie": cookie})
        check("refresh with cookie serves the page", status == 200 and "<html" in body.lower(), status)
        # 已经靠 cookie 进来的请求不必每次重发 Set-Cookie：只在 URL 里的 token
        # 真的证明过身份时下发一次。
        check("refresh does not re-send Set-Cookie",
              "set-cookie" not in {key.lower() for key in headers_refresh},
              headers_refresh.get("set-cookie", ""))
        # 同名 cookie 可能有多条（不同 Path / 旧版本残留），排在前面的废值不能
        # 把好 cookie 挡住。
        status, _, _ = call(
            base + "/", headers={"Cookie": cookie_name + "=stale; " + cookie}
        )
        check("stale duplicate cookie does not block the good one", status == 200, status)
        status, _, _ = call(base + "/api/settings", headers={"Cookie": cookie})
        check("api accepts the cookie", status == 200, status)
        # cookie 不能变成万能的：错的、没有的、别的端口名的都还是 403
        status, _, _ = call(base + "/", headers={"Cookie": cookie_name + "=wrong"})
        check("wrong cookie rejected", status == 403, status)
        status, _, _ = call(base + "/api/settings", headers={"Cookie": cookie_name + "=wrong"})
        check("wrong cookie rejected by api", status == 403, status)
        status, _, _ = call(
            base + "/", headers={"Cookie": f"benben_web_token_{port + 1}={token}"}
        )
        check("a cookie named after another port is ignored", status == 403, status)
        status, _, _ = call(base + "/")
        check("no cookie, no token still rejected", status == 403, status)
        # 跨站请求即使能带上 cookie（SameSite 已挡大部分）也要被 Origin 检查拒
        status, _, _ = call(
            base + "/api/chat",
            method="POST",
            headers={"Cookie": cookie, "Origin": "http://evil.example"},
            payload={"message": "hi"},
        )
        check("cross-origin POST with cookie refused", status == 403, status)
finally:
    stop(proc)

# ---------- 同一台机器上两个 --web 各存各的 cookie ----------
# cookie 按 host 隔离、不按 port 隔离；同名的话后打开的那个会把前一个的凭据
# 顶掉，另一个标签刷新就 403。
home7 = tempfile.mkdtemp(prefix="web-token-two-a-")
home8 = tempfile.mkdtemp(prefix="web-token-two-b-")
for home_i in (home7, home8):
    os.makedirs(os.path.join(home_i, ".benben-agent"), exist_ok=True)
proc_a, url_a = start(["--web-token"], home7)
proc_b, url_b = start(["--web-token"], home8)
try:
    check("two cookie servers started", bool(url_a) and bool(url_b), (url_a, url_b))
    if url_a and url_b:
        token_a = url_a.rsplit("token=", 1)[1]
        base_a = url_a.split("?")[0].rstrip("/")
        token_b = url_b.rsplit("token=", 1)[1]
        base_b = url_b.split("?")[0].rstrip("/")
        name_a = "benben_web_token_" + str(urlsplit(base_a).port)
        name_b = "benben_web_token_" + str(urlsplit(base_b).port)
        check("cookie names differ per port", name_a != name_b, (name_a, name_b))
        _, headers_a, _ = call(base_a + "/?token=" + token_a)
        _, headers_b, _ = call(base_b + "/?token=" + token_b)
        cookie_a = name_a + "=" + headers_a.get("set-cookie", "").split(name_a + "=", 1)[-1].split(";", 1)[0]
        cookie_b = name_b + "=" + headers_b.get("set-cookie", "").split(name_b + "=", 1)[-1].split(";", 1)[0]
        status, _, _ = call(base_a + "/", headers={"Cookie": cookie_a})
        check("first instance cookie keeps working", status == 200, status)
        status, _, _ = call(base_b + "/", headers={"Cookie": cookie_b})
        check("second instance cookie works too", status == 200, status)
        status, _, _ = call(base_a + "/", headers={"Cookie": name_a + "=" + token_b})
        check("second instance token does not open the first", status == 403, status)
finally:
    stop(proc_a)
    stop(proc_b)

# ---------- 前端不能因为 token 为空就拒绝工作 ----------
# 默认无 token 时页面自身必须能跑：早期版本有 4 处 `if (!token)` 前置检查，
# 会让页面停在“缺少 token”，一个会话都加载不出来。
frontend = (Path(AGENT).read_text(encoding="utf-8")).split("<script>")[-1]
check(
    "frontend has no 'missing token' guards",
    "缺少 token" not in frontend,
    [line.strip() for line in frontend.splitlines() if "缺少 token" in line],
)
check(
    "frontend still reads token from the URL",
    'get("token")' in frontend,
)

# ---------- 配置里也能开 ----------
home3 = tempfile.mkdtemp(prefix="web-token-cfg-")
cfgdir = os.path.join(home3, ".benben-agent")
os.makedirs(cfgdir, exist_ok=True)
json.dump(
    {"version": 3, "defaults": {"web": {"host": "127.0.0.1", "port": 0, "token": True}}},
    open(os.path.join(cfgdir, "config.json"), "w", encoding="utf-8"),
)
proc, url = start([], home3)
try:
    check("config token server started", bool(url), url or "(no url line)")
    if url:
        check("config token is honoured", "token=" in url, url)
finally:
    stop(proc)

# ---------- 命令行优先于配置 ----------
home4 = tempfile.mkdtemp(prefix="web-token-off-")
cfgdir4 = os.path.join(home4, ".benben-agent")
os.makedirs(cfgdir4, exist_ok=True)
json.dump(
    {"version": 3, "defaults": {"web": {"host": "127.0.0.1", "port": 0, "token": True}}},
    open(os.path.join(cfgdir4, "config.json"), "w", encoding="utf-8"),
)
proc, url = start(["--no-web-token"], home4)
try:
    check("cli overrides config token", bool(url) and "token=" not in url, url or "(none)")
finally:
    stop(proc)

# ---------- 非回环地址没有 token：按配置放行并警告 ----------
home5 = tempfile.mkdtemp(prefix="web-token-lan-")
proc, url = start(["--no-web-token", "--host", "0.0.0.0"], home5)
try:
    check("non-loopback without token starts", bool(url), url or "(no url line)")
    if url:
        check("non-loopback no-token url has no token", "token=" not in url, url)
        base = url.rstrip("/")
        status, _ = request(base + "/")
        check("non-loopback no-token page opens", status == 200, status)
        # 不要求 token 时不下发鉴权 cookie（否则会在浏览器里留一个无用凭据）
        status, headers, _ = call(base + "/")
        check("no-token server sets no auth cookie",
              "set-cookie" not in {key.lower() for key in headers}, headers.get("set-cookie", ""))
finally:
    stop(proc)

# ---------- 固定 token：--web-token=VALUE / 配置里的字符串 ----------
# 默认随机（重启即失效）是设计；但有人希望 URL 不随重启变——那就钉死一个值：
# 指定了用指定的，没指定还是随机。
PINNED = "pinned-token-123"
home_pin = tempfile.mkdtemp(prefix="web-token-pinned-")
os.makedirs(os.path.join(home_pin, ".benben-agent"), exist_ok=True)
proc, url = start(["--web-token=" + PINNED], home_pin)
try:
    check("pinned server started", bool(url), url or "(no url line)")
    if url:
        check("pinned token appears in the url", url.endswith("token=" + PINNED), url)
        base = url.split("?")[0].rstrip("/")
        status, _ = request(base + "/")
        check("pinned token page rejects missing", status == 403, status)
        status, _ = request(base + "/?token=" + PINNED)
        check("pinned token page opens", status == 200, status)
        status, _ = request(base + "/?token=wrong-token-x")
        check("other token rejected", status == 403, status)
finally:
    stop(proc)

# 重启后同一个值还管用（这就是“固定”的意义）
proc, url2 = start(["--web-token=" + PINNED], home_pin)
try:
    check("pinned token survives a restart",
          bool(url2) and url2.endswith("token=" + PINNED), url2 or "(no url line)")
finally:
    stop(proc)

# 不给值就是随机（和固定值无关）
home_rand = tempfile.mkdtemp(prefix="web-token-random-")
os.makedirs(os.path.join(home_rand, ".benben-agent"), exist_ok=True)
proc, url3 = start(["--web-token"], home_rand)
try:
    check("bare --web-token still generates a random token",
          bool(url3) and "token=" in url3 and not url3.endswith("token=" + PINNED),
          url3 or "(no url line)")
finally:
    stop(proc)

# 配置里写字符串 = 固定；命令行 --no-web-token 仍能覆盖它
home_cfg_pin = tempfile.mkdtemp(prefix="web-token-cfg-pin-")
cfgdir_pin = os.path.join(home_cfg_pin, ".benben-agent")
os.makedirs(cfgdir_pin, exist_ok=True)
json.dump(
    {"version": 3, "defaults": {"web": {"host": "127.0.0.1", "port": 0,
                                        "token": "config-pinned-token"}}},
    open(os.path.join(cfgdir_pin, "config.json"), "w", encoding="utf-8"),
)
proc, url4 = start([], home_cfg_pin)
try:
    check("config string token is used as a pinned token",
          bool(url4) and url4.endswith("token=config-pinned-token"), url4 or "(no url line)")
finally:
    stop(proc)
proc, url5 = start(["--no-web-token"], home_cfg_pin)
try:
    check("--no-web-token still overrides a pinned config token",
          bool(url5) and "token=" not in url5, url5 or "(none)")
finally:
    stop(proc)

# 不合格的固定值直接拒（太短会被穷举，带空白会破坏 URL）
short = subprocess.run(
    [sys.executable, AGENT, "--web", "--no-env", "--port", "0",
     "--base-url", "http://127.0.0.1:1/v1", "--api-key", "k", "-m", "m",
     "--web-token=abc"],
    cwd=os.path.dirname(AGENT),
    capture_output=True, text=True, encoding="utf-8", errors="replace",
    env=dict(os.environ, HOME=home_rand,
             BENBEN_CONFIG=os.path.join(home_rand, ".benben-agent", "config.json")),
    timeout=60,
)
check("too short pinned token is refused", short.returncode == 2, short.returncode)
check("refusal explains the minimum length",
      "at least 8" in (short.stdout + short.stderr), (short.stdout + short.stderr)[-300:])

print()
if failures:
    print("FAILURES:", ", ".join(failures))
    raise SystemExit(1)
print("all web token checks passed")
