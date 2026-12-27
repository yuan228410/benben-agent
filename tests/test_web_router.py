#!/usr/bin/env python3
"""Web 路由框架：注册表、路径参数、405 + Allow、前端路径契约。

路由不再是一条两千行的 if/else 链，而是显式注册表。这里同时守住三件事：

- Router 本身的匹配语义（精确、{param}、405、重复注册）；
- 源码里每一路由都来自 router.add，且没有重复；
- WEB_HTML 里的每个 /api 路径都能在注册表里找到对应路由。

Run: python3 tests/test_web_router.py
"""
import ast
import importlib.util
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
AGENT = str(ROOT / "benben-agent.py")

home = tempfile.mkdtemp(prefix="web-router-")
os.environ["HOME"] = home
os.environ["BENBEN_CONFIG"] = os.path.join(home, "config.json")

spec = importlib.util.spec_from_file_location("agent", AGENT)
agent = importlib.util.module_from_spec(spec)
sys.modules["agent"] = agent
spec.loader.exec_module(agent)

failures = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else f"  {detail}"))
    if not cond:
        failures.append(name)


# ---------------------------------------------------------------------------
print("== 1. Router 匹配语义 ==")
router = agent.Router()


def handler(app, request):
    return None


router.add("GET", "/api/plain", handler)
router.add("GET", "/api/skills/{action}", handler)
router.add("POST", "/api/plain", handler, body=True)

route, params = router.match("GET", "/api/plain")
check("exact match", route.path == "/api/plain" and params == {}, (route, params))
route, params = router.match("GET", "/api/skills/create")
check("param match", params == {"action": "create"}, params)
check("method isolation", router.match("POST", "/api/plain")[0].method == "POST")
check("unknown path is 404", router.match("GET", "/api/nope") is None)

try:
    router.match("DELETE", "/api/plain")
    check("wrong method is 405", False, "no error")
except agent.ApiError as exc:
    check("wrong method is 405", exc.status == 405, exc.status)
    check("405 carries Allow", exc.allowed == ("GET", "POST"), exc.allowed)

try:
    router.add("GET", "/api/plain", handler)
    check("duplicate route rejected", False, "no error")
except ValueError:
    check("duplicate route rejected", True)


# ---------------------------------------------------------------------------
print("\n== 2. 源码中的路由表 ==")
source = Path(AGENT).read_text(encoding="utf-8")
routes = re.findall(r'router\.add\("(GET|POST)", "([^"]+)"', source)
keys = [(method, path) for method, path in routes]
check("routes are registered", len(keys) >= 90, len(keys))
check("no duplicate method+path", len(keys) == len(set(keys)), len(keys) - len(set(keys)))
get_count = sum(1 for method, _path in keys if method == "GET")
post_count = sum(1 for method, _path in keys if method == "POST")
# 这两个数字是故意的：增删路由时在这里停下来确认一次。上次 `1d02e0a` 加了
# POST /api/checkpoints（撤销快照）却没同步，这条测试白挂了一整批提交。
check("GET routes present", get_count == 41, get_count)
# 81 → 83：定时任务面板的「新建 / 修改」（POST /api/schedules/create、/update）。
# 83 → 84：工作区的「新会话默认模型」（POST /api/workspace/model）。
check("POST routes present", post_count == 84, post_count)

samples = {
    ('POST', '/api/workspace/mkdir'),
    ('POST', '/api/workspace/browse'),
    ('POST', '/api/checkpoints'),
    ("GET", "/api/sessions"),
    ("POST", "/api/new"),
    ("POST", "/api/chat/stream"),
    ("POST", "/api/skills/{action}"),
    ("POST", "/api/ssh/{action}"),
    ("GET", "/api/chat/attach"),
}
check("key routes registered", samples <= set(keys), samples - set(keys))

# 旧的 if/else 派发必须已经消失：do_GET / do_POST 只调用 _dispatch。
tree = ast.parse(source)
handler = next(
    node for node in ast.walk(tree)
    if isinstance(node, ast.ClassDef) and node.name == "Handler"
)
for method in ("GET", "POST"):
    fn = next(
        node for node in handler.body
        if isinstance(node, ast.FunctionDef) and node.name == "do_" + method
    )
    body = ast.get_source_segment(source, fn) or ""
    check("%s is a thin adapter" % method, 'self._dispatch("%s")' % method in body, body[:200])
    check("%s has no path dispatch" % method, "parsed.path ==" not in body, body[:200])


# ---------------------------------------------------------------------------
print("\n== 3. WEB_HTML 路径契约 ==")
html = agent.WEB_HTML
frontend = set(re.findall(r'["\'`](/api/[^"\'`?\s]*)', html))


def route_matches(path):
    for method, pattern in keys:
        if "{" not in pattern:
            if pattern == path:
                return True
        elif re.fullmatch(pattern.replace("{action}", "([^/]+)"), path):
            return True
        elif pattern.endswith("{action}") and path == pattern[:-len("{action}")]:
            # 前端按 `"/api/git/" + action` 拼路径时，扫出来的只是前缀。
            # 这仍算「有路由」：动作名是运行期拼的，不是写死的路径。
            return True
    return False


missing = sorted(path for path in frontend if not route_matches(path))
check("frontend paths are all routed", not missing, missing)
check("frontend paths found", len(frontend) >= 90, len(frontend))

# 结构：路由 handler 和 HTTP Handler 都必须在模块级，run_web 只负责装配。
top_functions = {
    node.name for node in tree.body if isinstance(node, ast.FunctionDef)
}
top_classes = {
    node.name for node in tree.body if isinstance(node, ast.ClassDef)
}
check(
    "route handlers are module-level",
    "route_get_api_sessions" in top_functions and "route_post_api_chat" in top_functions,
    sorted(name for name in top_functions if name.startswith("route_"))[:5],
)
check("Handler is module-level", "Handler" in top_classes, sorted(top_classes))
run_web = next(
    node for node in tree.body
    if isinstance(node, ast.FunctionDef) and node.name == "run_web"
)
check("run_web is a thin assembly", run_web.end_lineno - run_web.lineno < 300,
      run_web.end_lineno - run_web.lineno)


# ---------------------------------------------------------------------------
print("\n== 4. 端到端：405 + Allow ==")


def start_server():
    workspace = tempfile.mkdtemp(prefix="web-router-ws-")
    env = dict(
        os.environ,
        HOME=tempfile.mkdtemp(prefix="web-router-home-"),
        BENBEN_CONFIG=os.path.join(home, "config.json"),
    )
    os.makedirs(os.path.dirname(env["BENBEN_CONFIG"]), exist_ok=True)
    proc = subprocess.Popen(
        [
            sys.executable, AGENT, "--web", "--web-token", "--no-env",
            "--port", "0", "--base-url", "http://127.0.0.1:1/v1",
            "--api-key", "k", "-m", "m", "--cwd", workspace,
        ],
        cwd=str(ROOT),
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
        found = re.search(r"web ui: (\S+)", line)
        if found:
            url = found.group(1)
            break
    return proc, url


def request(url, token=None, method="GET"):
    req = urllib.request.Request(url, method=method)
    if token is not None:
        req.add_header("X-Token", token)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, dict(resp.headers), resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers), exc.read().decode("utf-8", "replace")
    except (urllib.error.URLError, OSError) as exc:
        return None, {}, str(exc)


proc, url = start_server()
try:
    check("server started", bool(url), url or "(no url)")
    if url:
        token = re.search(r"token=([^&]+)", url)
        token = token.group(1) if token else ""
        base = url.split("?")[0].rstrip("/")
        status, headers, body = request(base + "/api/chat/stop", token=token)
        check("wrong method is 405 end-to-end", status == 405, status)
        check("Allow header present", headers.get("Allow") == "POST", headers)
        check("405 error body", "method not allowed" in body, body)
        status, _headers, body = request(base + "/api/does-not-exist", token=token)
        check("unknown path is 404 end-to-end", status == 404, status)
finally:
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()


print()
if failures:
    print("FAILURES: " + ", ".join(failures))
    raise SystemExit(1)
print("all web router checks passed")
