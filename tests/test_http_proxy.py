# http_request 的代理支持。
#
#   * 工具参数 proxy：按次指定；校验只认 http://；审批详情里摆出代理地址。
#   * 配置项 defaults.http_proxy：设置页/CLI --http-proxy/config.json 三条路
#     都能设；是工具的默认值，参数可以覆盖；非法值在 _normalize_defaults 拦下。
#   * 都没给时保持 urllib 默认：读 HTTPS_PROXY/HTTP_PROXY 环境变量。
#
# 代理用本机起的一个真 HTTP 代理（记录收到的请求行，回固定内容）验证，
# 不靠 mock：ProxyHandler 到底有没有生效，只有代理那边收到了请求才算。
#
# Run: python3 tests/test_http_proxy.py
from __future__ import annotations

import importlib.util
import json
import os
import sys
import tempfile
import threading
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
AGENT = ROOT / "benben-agent.py"
failures = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else f" {detail}"))
    if not cond:
        failures.append(name)


spec = importlib.util.spec_from_file_location("agent_proxy_mod", AGENT)
mod = importlib.util.module_from_spec(spec)
sys.argv = ["benben-agent.py"]
spec.loader.exec_module(mod)


# ---- 目标服务：回一个带标记的 JSON ----
class Target(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        self._reply({"from": "target", "path": self.path})

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        self.rfile.read(length)
        self._reply({"from": "target", "path": self.path, "post": True})

    def _reply(self, payload):
        body = json.dumps(payload).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):  # noqa: D102
        pass


# ---- 代理：记录请求行（代理收到的是绝对 URL），回另一个标记 ----
proxy_hits: list[str] = []


class Proxy(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        self._reply()

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        self.rfile.read(length)
        self._reply()

    def _reply(self):
        proxy_hits.append(self.path)
        body = json.dumps({"from": "proxy", "request_line": self.path}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):  # noqa: D102
        pass


target = HTTPServer(("127.0.0.1", 0), Target)
proxy = HTTPServer(("127.0.0.1", 0), Proxy)
for srv in (target, proxy):
    threading.Thread(target=srv.serve_forever, daemon=True).start()
target_url = f"http://127.0.0.1:{target.server_port}/thing"
proxy_url = f"http://127.0.0.1:{proxy.server_port}"

# 测试期间不让环境里的代理设置干扰。
for name in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
    os.environ.pop(name, None)

ws = mod.Workspace(tempfile.mkdtemp(prefix="benben-proxy-"))
# 审批详情：GET 是只读的不问，所以下面看审批的断言都用 POST + confirm=True，
# 通过 approval_handler 截获 (action, detail)。
approvals: list[str] = []
ws.confirm = True
ws.approval_handler = lambda action, detail: approvals.append(detail) or True  # noqa: E731

print("== 1. 工具参数 proxy ==")
proxy_hits.clear()
got = ws.http_request(url=target_url, proxy=proxy_url)
check("explicit proxy routes the request through the proxy", len(proxy_hits) == 1, proxy_hits)
check("the proxy saw the absolute URL", proxy_hits and proxy_hits[0] == target_url, proxy_hits)
check("the response is the proxy's body", '"from": "proxy"' in got, got[:200])
approvals.clear()
ws.http_request(url=target_url, method="POST", body='{"a":1}', proxy=proxy_url)
check("approval detail names the proxy", approvals and f"via proxy {proxy_url}" in approvals[-1], approvals[-1:])
check("approval detail still leads with the method and url", approvals and approvals[-1].startswith(f"POST {target_url}"), approvals[-1:])

proxy_hits.clear()
got = ws.http_request(url=target_url)
check("without proxy the request goes direct", not proxy_hits, proxy_hits)
check("direct response is the target's body", '"from": "target"' in got, got[:200])
approvals.clear()
ws.http_request(url=target_url, method="POST", body='{"a":1}')
check("no proxy line in the approval when direct", approvals and "via proxy" not in approvals[-1], approvals[-1:])

proxy_hits.clear()
got = ws.http_request(url=target_url, proxy="")
check("an empty proxy string means direct", not proxy_hits, proxy_hits)

print("== 2. 配置默认 http_proxy ==")
ws.http_proxy = proxy_url
proxy_hits.clear()
got = ws.http_request(url=target_url)
check("the workspace default routes through the proxy", len(proxy_hits) == 1, proxy_hits)
approvals.clear()
ws.http_request(url=target_url, method="POST", body='{"a":1}')
check("the default shows up in the approval too", approvals and f"via proxy {proxy_url}" in approvals[-1], approvals[-1:])

# 参数优先于默认：默认指向代理 A，参数指向代理 B，B 必须收到、A 必须没收到。
other_hits: list[str] = []


class OtherProxy(Proxy):
    def _reply(self):
        other_hits.append(self.path)
        body = json.dumps({"from": "other-proxy", "request_line": self.path}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


other = HTTPServer(("127.0.0.1", 0), OtherProxy)
threading.Thread(target=other.serve_forever, daemon=True).start()
other_url = f"http://127.0.0.1:{other.server_port}"
proxy_hits.clear(); other_hits.clear(); approvals.clear()
got = ws.http_request(url=target_url, method="POST", body='{"a":1}', proxy=other_url)
check("the parameter wins over the default", other_hits == [target_url] and not proxy_hits, (other_hits, proxy_hits))
check("the approval names the parameter's proxy, not the default", approvals and f"via proxy {other_url}" in approvals[-1], approvals[-1:])
other.shutdown()
ws.http_proxy = ""

print("== 3. 校验 ==")
for bad in ("socks5://127.0.0.1:1080", "https://127.0.0.1:1", "file:///etc/passwd", "127.0.0.1:7890", "http://", "http://:80"):
    try:
        ws.http_request(url=target_url, proxy=bad)
        check(f"rejects proxy {bad!r}", False, "no error raised")
    except mod.ToolError as exc:
        check(f"rejects proxy {bad!r}", "proxy must be an http:// URL" in str(exc), str(exc))
try:
    ws.http_request(url=target_url, proxy=5)
    check("rejects a non-string proxy", False, "no error raised")
except mod.ToolError as exc:
    check("rejects a non-string proxy", "proxy must be a string" in str(exc), str(exc))
proxy_hits.clear()
check("rejected proxies never reached the network", not proxy_hits, proxy_hits)
approvals.clear()
try:
    ws.http_request(url=target_url, method="POST", body='{"a":1}', proxy="socks5://x:1")
except mod.ToolError:
    pass
check("rejections happen before approval", not approvals, approvals)

check("credentials are accepted and left as given",
      mod._normalize_http_proxy("http://u:p@127.0.0.1:7890") == "http://u:p@127.0.0.1:7890")
check("whitespace is trimmed", mod._normalize_http_proxy("  http://127.0.0.1:1  ") == "http://127.0.0.1:1")
check("None means unset", mod._normalize_http_proxy(None) == "")

print("== 4. 环境变量仍然有效（urllib 默认）==")
os.environ["HTTP_PROXY"] = proxy_url
os.environ["NO_PROXY"] = ""
try:
    proxy_hits.clear()
    ws.http_request(url=target_url)
    check("HTTPS_PROXY/HTTP_PROXY env still applies when nothing is set", len(proxy_hits) == 1, proxy_hits)
finally:
    os.environ.pop("HTTP_PROXY", None)
    os.environ.pop("NO_PROXY", None)

print("== 5. 配置项 defaults.http_proxy ==")
errors: list[str] = []
ok = mod._normalize_defaults({"http_proxy": proxy_url}, errors)
check("_normalize_defaults accepts a valid proxy", ok.get("http_proxy") == proxy_url and not errors, (ok.get("http_proxy"), errors))
ok = mod._normalize_defaults({"http_proxy": ""}, errors)
check("an empty string is a valid unset value", ok.get("http_proxy") == "" and not errors, (ok.get("http_proxy"), errors))
ok = mod._normalize_defaults({"http_proxy": None}, errors)
check("null is a valid unset value", ok.get("http_proxy") == "" and not errors, (ok.get("http_proxy"), errors))
errors.clear()
ok = mod._normalize_defaults({"http_proxy": "socks5://x:1"}, errors)
check("an invalid proxy is reported", errors and "http_proxy" in errors[0], errors)
check("an invalid proxy falls back to the default (empty)", ok.get("http_proxy") == "", ok.get("http_proxy"))
errors.clear()
ok = mod._normalize_defaults({"http_proxy": 42}, errors)
check("a non-string proxy is reported", errors and "http_proxy must be" in errors[0], errors)
check("http_proxy is in the builtin defaults", mod.default_settings().get("http_proxy") == "", mod.default_settings().get("http_proxy"))
check("http_proxy applies live (no restart)", "http_proxy" in mod.LIVE_DEFAULT_KEYS)

# load_config：写一个 config.json 读回来
home = tempfile.mkdtemp(prefix="benben-proxy-cfg-")
cfg = os.path.join(home, "config.json")
Path(cfg).write_text(json.dumps({"version": mod.CONFIG_VERSION, "defaults": {"http_proxy": proxy_url}}), encoding="utf-8")
loaded = mod.load_config(cfg)
check("load_config reads defaults.http_proxy", loaded.get("defaults", {}).get("http_proxy") == proxy_url, loaded.get("defaults", {}).get("http_proxy"))
Path(cfg).write_text(json.dumps({"version": mod.CONFIG_VERSION, "defaults": {"http_proxy": "socks5://x:1"}}), encoding="utf-8")
import contextlib, io
stderr = io.StringIO()
with contextlib.redirect_stderr(stderr):
    loaded = mod.load_config(cfg)
check("load_config drops an invalid proxy to empty", loaded.get("defaults", {}).get("http_proxy") == "", loaded.get("defaults", {}).get("http_proxy"))
check("load_config warns about the invalid proxy on stderr", "http_proxy" in stderr.getvalue() and "socks" in stderr.getvalue(), stderr.getvalue()[-200:])

print("== 6. CLI --http-proxy ==")
parser = mod._build_arg_parser() if hasattr(mod, "_build_arg_parser") else None
if parser is not None:
    args = parser.parse_args(["--http-proxy", proxy_url])
    check("--http-proxy is parsed", getattr(args, "http_proxy", None) == proxy_url, getattr(args, "http_proxy", None))
    args = parser.parse_args([])
    check("--http-proxy defaults to None (so config/env decide)", getattr(args, "http_proxy", None) is None, getattr(args, "http_proxy", None))
else:
    check("--http-proxy exists in the parser source", "--http-proxy" in AGENT.read_text(encoding="utf-8"))

print("== 7. 设置页保存：POST /api/settings 立即生效 ==")
# 起真实服务：/api/settings 是闭包，只有从 HTTP 进去才走得到 apply_live_settings。
import re
import subprocess
import time
import urllib.error

web_home = tempfile.mkdtemp(prefix="benben-proxy-web-")
config_path = os.path.join(web_home, "config.json")
log_path = os.path.join(web_home, "web.log")
log_handle = open(log_path, "w+", encoding="utf-8")
env = dict(os.environ, HOME=web_home, BENBEN_CONFIG=config_path)
for name in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
    env.pop(name, None)
web = subprocess.Popen(
    [sys.executable, str(AGENT), "--web", "--web-token", "--port", "0",
     "--config", config_path, "--base-url", "http://127.0.0.1:9/v1",
     "--api-key", "k", "-m", "m"],
    stdout=log_handle, stderr=log_handle, text=True, env=env,
)
url = None
for _ in range(100):
    log_handle.flush()
    with open(log_path, encoding="utf-8") as reader:
        text = reader.read()
    match = re.search(r"http://\S+\?token=[\w-]+", text)
    if match:
        url = match.group(0)
        break
    if web.poll() is not None:
        break
    time.sleep(0.1)
check("web started", url is not None, open(log_path, encoding="utf-8").read()[-400:])
if url:
    token = url.rsplit("token=", 1)[1]
    base = url.split("?", 1)[0].rstrip("/")

    def api(path, body=None):
        data = None if body is None else json.dumps(body).encode()
        headers = {"X-Token": token}
        if data is not None:
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(base + path, data=data, headers=headers, method="POST" if data else "GET")
        with urllib.request.urlopen(req, timeout=30) as resp:
            payload = resp.read()
        return json.loads(payload) if payload else {}

    def api_status(path, body):
        req = urllib.request.Request(base + path, data=json.dumps(body).encode(), method="POST",
                                     headers={"X-Token": token, "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return resp.status
        except urllib.error.HTTPError as exc:
            return exc.code

    snap = api("/api/settings")
    check("GET /api/settings shows http_proxy unset by default", snap["defaults"].get("http_proxy") == "", snap["defaults"].get("http_proxy"))
    check("http_proxy is listed as a live key", "http_proxy" in snap.get("live_keys", []), snap.get("live_keys"))
    saved = api("/api/settings", {"defaults": {"http_proxy": proxy_url}})
    check("saving http_proxy applies it live",
          saved["defaults"].get("http_proxy") == proxy_url and "http_proxy" in saved.get("applied", []),
          (saved["defaults"].get("http_proxy"), saved.get("applied")))
    check("saving http_proxy needs no restart", "http_proxy" not in saved.get("restart_required", []), saved.get("restart_required"))
    check("the value is persisted to config.json",
          json.load(open(config_path, encoding="utf-8")).get("defaults", {}).get("http_proxy") == proxy_url,
          json.load(open(config_path, encoding="utf-8")).get("defaults"))
    check("an invalid proxy is rejected with 400", api_status("/api/settings", {"defaults": {"http_proxy": "socks5://x:1"}}) == 400)
    check("the rejected value was not persisted",
          json.load(open(config_path, encoding="utf-8")).get("defaults", {}).get("http_proxy") == proxy_url)
    cleared = api("/api/settings", {"defaults": {"http_proxy": ""}})
    check("clearing http_proxy applies live", cleared["defaults"].get("http_proxy") == "" and "http_proxy" in cleared.get("applied", []),
          (cleared["defaults"].get("http_proxy"), cleared.get("applied")))

    web.terminate()
    try:
        web.wait(timeout=10)
    except subprocess.TimeoutExpired:
        web.kill()

print("== 8. schema ==")
schema = next(t for t in mod.TOOL_SCHEMAS if t["function"]["name"] == "http_request") if hasattr(mod, "TOOL_SCHEMAS") else None
if schema is not None:
    props = schema["function"]["parameters"]["properties"]
    check("the schema declares proxy as a string", props.get("proxy", {}).get("type") == "string", props.get("proxy"))
    check("the schema says socks is unsupported", "socks" in props.get("proxy", {}).get("description", ""), props.get("proxy"))

target.shutdown()
proxy.shutdown()

print()
if failures:
    print(f"FAILURES: {len(failures)}: " + "; ".join(failures))
    raise SystemExit(1)
print("all http proxy checks passed")
