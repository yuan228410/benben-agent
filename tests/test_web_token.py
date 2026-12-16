"""Web token 默认启用，--no-web-token 可显式关闭。

默认页面要 ?token=，API 要 X-Token，缺了或不对都 403；--no-web-token 时
本机 UI/API 直接可用。配置 defaults.web.token 也可覆盖默认值。
"""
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
finally:
    stop(proc)

print()
if failures:
    print("FAILURES:", ", ".join(failures))
    raise SystemExit(1)
print("all web token checks passed")
