"""Web token 是可选项。

默认不起用 token：本机打开 UI 不用带一长串随机串。加 --web-token 恢复
原来的行为——页面要 ?token=，API 要 X-Token，缺了或不对都 403。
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


def request(url, token_header=None):
    """Return (status, body) without following redirects or raising on 4xx."""
    req = urllib.request.Request(url)
    if token_header is not None:
        req.add_header("X-Token", token_header)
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

# ---------- 非回环地址没有 token：拒绝启动 ----------
home5 = tempfile.mkdtemp(prefix="web-token-guard-")
env5 = dict(
    os.environ,
    HOME=home5,
    BENBEN_CONFIG=os.path.join(home5, ".benben-agent", "config.json"),
)
result = subprocess.run(
    [sys.executable, AGENT, "--web", "--no-web-token", "--host", "0.0.0.0",
     "--port", "0", "--no-env", "--base-url", "http://127.0.0.1:1/v1",
     "--api-key", "k", "-m", "m"],
    cwd=os.path.dirname(AGENT),
    capture_output=True,
    text=True,
    encoding="utf-8",
    errors="replace",
    env=env5,
    timeout=30,
)
combined = (result.stdout or "") + (result.stderr or "")
check("non-loopback without token refused", result.returncode != 0, result.returncode)
check("refusal explains the fix", "refusing" in combined and "--web-token" in combined, combined[-300:])

print()
if failures:
    print("FAILURES:", ", ".join(failures))
    raise SystemExit(1)
print("all web token checks passed")
