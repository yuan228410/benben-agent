"""Changing the stream timeouts in the web settings must apply immediately.

The two values live on the chat client, and switching models replaces that
client, so there are three things to check:
  * saving a new value updates the live client,
  * a model switch keeps the values instead of resetting them to the defaults,
  * the keys are advertised as live so the UI does not tell the user to restart.

The defaults themselves are pinned too: one 300 second value used to cover both
waits, and a connect wait that long made a gateway which never answered look
like a frozen interface.
"""

import importlib.util
import json
import os
import re
import subprocess
import sys
import time
import tempfile
import threading
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
AGENT = os.path.join(ROOT, "benben-agent.py")

failures = []


def check(name, cond, detail=""):
    if cond:
        print(f"ok   {name}")
    else:
        print(f"FAIL {name} {detail}")
        failures.append(name)


# ---------- the two waits are separate values ----------

spec = importlib.util.spec_from_file_location("agent_t", AGENT)
agent = importlib.util.module_from_spec(spec)
sys.argv = ["benben-agent.py"]
spec.loader.exec_module(agent)

defaults = agent.default_settings()
check(
    "connect timeout is shorter than the idle timeout",
    defaults["stream_connect_timeout"] < defaults["stream_idle_timeout"],
    (defaults["stream_connect_timeout"], defaults["stream_idle_timeout"]),
)
check(
    "defaults are 30/60, not one 300 second value",
    defaults["stream_connect_timeout"] == 30
    and defaults["stream_idle_timeout"] == 60,
    (defaults["stream_connect_timeout"], defaults["stream_idle_timeout"]),
)
fresh = agent.ChatClient("http://127.0.0.1:9/v1", "", "m")
check(
    "client defaults match the settings defaults",
    fresh.stream_connect_timeout == 30.0 and fresh.stream_idle_timeout == 60.0,
    (fresh.stream_connect_timeout, fresh.stream_idle_timeout),
)
check(
    "both keys are live-updatable",
    "stream_connect_timeout" in agent.LIVE_DEFAULT_KEYS
    and "stream_idle_timeout" in agent.LIVE_DEFAULT_KEYS,
    sorted(agent.LIVE_DEFAULT_KEYS),
)
# 重试次数也做成可配置：默认 10，客户端默认跟着走，并且是可热更新的键。
check(
    "retry budget default is 10",
    defaults["max_retries"] == 10 and fresh.max_retries == 10,
    (defaults["max_retries"], fresh.max_retries),
)
check(
    "retry budget is live-updatable",
    "max_retries" in agent.LIVE_DEFAULT_KEYS,
    sorted(agent.LIVE_DEFAULT_KEYS),
)
_retry_errors = []
_retry_defaults = agent._normalize_defaults({"max_retries": 2}, _retry_errors)
check(
    "retry budget reads from config",
    _retry_defaults["max_retries"] == 2 and not _retry_errors,
    (_retry_defaults.get("max_retries"), _retry_errors),
)
_bad_retry = []
agent._normalize_defaults({"max_retries": 99}, _bad_retry)
check(
    "out-of-range retry budget warns",
    any("max_retries" in item for item in _bad_retry),
    _bad_retry,
)

# 重试次数是全局的（RETRY_SETTINGS）：build_client 不给就用它，子代理、
# 图片工具都走这条路；主会话显式传的优先。
_conn = agent.Connection(
    base_url="https://offline.invalid/v1", api_key="", model="m",
    api_format="openai-chat-completions",
)
agent.configure_max_retries(7)
try:
    check(
        "build_client follows the global retry budget",
        agent.build_client(_conn).max_retries == 7,
        agent.build_client(_conn).max_retries,
    )
    _ws_tmp = tempfile.mkdtemp(prefix="retry-budget-")
    check(
        "subtask client follows the same budget",
        agent.Workspace(_ws_tmp)._make_subagent_client(_conn).max_retries == 7,
        agent.Workspace(_ws_tmp)._make_subagent_client(_conn).max_retries,
    )
    check(
        "explicit max_retries still wins",
        agent.build_client(_conn, max_retries=0).max_retries == 0,
    )
    agent.configure_max_retries(99)
    check("out-of-range global budget is clamped", agent.retry_budget() == 10,
          agent.retry_budget())
finally:
    agent.configure_max_retries(agent.DEFAULT_MAX_RETRIES)

# 任何失败都重试到次数用完（不再按状态码过滤）：用本地 400 服务数请求次数。
import http.server
import json as _json
import threading as _threading

_hits = []


class _Err(http.server.BaseHTTPRequestHandler):
    code = 400

    def log_message(self, *args):
        pass

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        _hits.append(1)
        body = _json.dumps({"error": {"message": "boom", "type": "invalid_request_error",
                                      "param": "", "code": None}}).encode()
        self.send_response(type(self).code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


_err = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Err)
_threading.Thread(target=_err.serve_forever, daemon=True).start()
_retry_delay_was = agent._retry_delay
agent._retry_delay = lambda retry_after, attempt: 0.0   # 别真等退避
try:
    # 400 参数错这类「重发结果不会变」的不该重试：只发一次就抛。
    _c = agent.ChatClient(f"http://127.0.0.1:{_err.server_port}/v1", "", "m",
                          timeout=5, max_retries=2)
    try:
        _c.chat([{"role": "user", "content": "hi"}], [])
    except agent.ChatError:
        pass
    check("a 400 is not retried", len(_hits) == 1, len(_hits))

    # 5xx 才重试到次数用完（max_retries=2 → 共 3 次）。
    _hits.clear()
    _Err.code = 500
    try:
        _c.chat([{"role": "user", "content": "hi"}], [])
    except agent.ChatError:
        pass
    check("a 500 is retried up to max_retries", len(_hits) == 3, len(_hits))
finally:
    _Err.code = 400
    agent._retry_delay = _retry_delay_was
    _err.shutdown()

# ---------- the live web settings really apply ----------

home = os.environ["HOME"]
workspace = os.path.join(home, "ws")
os.makedirs(workspace, exist_ok=True)

# Two connections so a model switch can be exercised.
config = {
    "version": 2,
    "active": "alpha",
    "defaults": {"max_steps": 2},
    "connections": {
        "alpha": {
            "provider": "custom",
            "base_url": "http://127.0.0.1:9/v1",
            "api_format": "openai-chat-completions",
            "model": "m",
            "api_key": "x",
        },
        "beta": {
            "provider": "custom",
            "base_url": "http://127.0.0.1:9/v1",
            "api_format": "openai-chat-completions",
            "model": "m2",
            "api_key": "x",
        },
    },
}
config_path = os.path.join(home, "cfg.json")
with open(config_path, "w", encoding="utf-8") as fh:
    json.dump(config, fh)
os.chmod(config_path, 0o600)

proc = subprocess.Popen(
    [
        sys.executable, AGENT, "--web", "--web-token", "--port", "0", "--cwd", workspace,
        "--config", config_path, "--stream",
    ],
    cwd=ROOT,
    stdout=subprocess.PIPE,
    stderr=subprocess.STDOUT,
    text=True,
    env=dict(os.environ, BENBEN_CONFIG=config_path),
)

url_line = ""
deadline = time.monotonic() + 30
while time.monotonic() < deadline:
    line = proc.stdout.readline()
    if not line:
        break
    if "web ui:" in line:
        url_line = line.strip()
        break
if not url_line:
    print("FAIL web server did not start")
    proc.kill()
    raise SystemExit(1)

base = re.search(r"(http://[^\s]+)/\?", url_line).group(1)
token = re.search(r"token=([^\s&]+)", url_line).group(1)


def drain():
    for _line in proc.stdout:
        pass


threading.Thread(target=drain, daemon=True).start()


def call(path, payload=None):
    url = f"{base}{path}"
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(url, data=data, method="POST" if data else "GET")
    req.add_header("X-Token", token)
    if data:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", "replace")


status, settings = call("/api/settings")
check("settings readable", status == 200, settings)
live_keys = settings.get("live_keys") or []
check(
    "stream timeouts are advertised as live",
    "stream_idle_timeout" in live_keys and "stream_connect_timeout" in live_keys,
    live_keys,
)
check(
    "saved defaults show the new values",
    settings["defaults"]["stream_idle_timeout"] == 60
    and settings["defaults"]["stream_connect_timeout"] == 30,
    settings["defaults"],
)

status, body = call(
    "/api/settings",
    {"defaults": {"stream_idle_timeout": 90, "stream_connect_timeout": 45}},
)
check("save accepted", status == 200, body)
applied = (body.get("applied") or []) if isinstance(body, dict) else []
check(
    "save reports both keys applied",
    "stream_idle_timeout" in applied and "stream_connect_timeout" in applied,
    applied,
)

status, runtime = call("/api/runtime")
timeouts = runtime.get("stream_timeouts") if isinstance(runtime, dict) else None
check(
    "runtime reflects the new timeouts",
    timeouts == {"idle": 90, "connect": 45},
    timeouts,
)

# Switching connections rebuilds the client; the saved values must survive.
status, body = call("/api/connections/use", {"name": "beta"})
check("connection switch accepted", status == 200, body)
if status == 200:
    status, runtime = call("/api/runtime")
    timeouts = runtime.get("stream_timeouts") if isinstance(runtime, dict) else None
    check(
        "model switch keeps the saved timeouts",
        timeouts == {"idle": 90, "connect": 45},
        timeouts,
    )

# 重试次数走同一条 live 通道：保存后 applied 里有、不需要重启。
status, body = call("/api/settings", {"defaults": {"max_retries": 1}})
applied = (body.get("applied") or []) if isinstance(body, dict) else []
restart = (body.get("restart_required") or []) if isinstance(body, dict) else []
check("max_retries save accepted", status == 200, body)
check("max_retries applied live", "max_retries" in applied, applied)
check("max_retries needs no restart", "max_retries" not in restart, restart)
status, settings = call("/api/settings")
check(
    "max_retries persisted",
    settings["defaults"]["max_retries"] == 1,
    settings["defaults"].get("max_retries"),
)

proc.terminate()
try:
    proc.wait(timeout=5)
except subprocess.TimeoutExpired:
    proc.kill()

print()
if failures:
    print("FAILURES:", failures)
    raise SystemExit(1)
print("FAILURES: none")
