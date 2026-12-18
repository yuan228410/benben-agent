#!/usr/bin/env python3
"""Web Goal API, quick-entry markup and Plan/Goal mutual exclusion."""
from pathlib import Path
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = Path(__file__).resolve().parents[1]
AGENT = str(ROOT / "benben-agent.py")

failures = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else f"  {detail}"))
    if not cond:
        failures.append(name)


class ModelHandler(BaseHTTPRequestHandler):
    def do_POST(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        payload = json.loads(raw) if raw else {}
        body = json.dumps({
            "choices": [{
                "message": {"role": "assistant", "content": "ok"},
                "finish_reason": "stop",
            }],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
        }).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format, *args):
        return


model = ThreadingHTTPServer(("127.0.0.1", 0), ModelHandler)
threading.Thread(target=model.serve_forever, daemon=True).start()

home = tempfile.mkdtemp(prefix="goal-web-")
config = os.path.join(home, "config.json")
log_path = os.path.join(home, "web.log")
log = open(log_path, "w+", encoding="utf-8")
env = dict(os.environ, HOME=home, BENBEN_CONFIG=config)
web = subprocess.Popen(
    [
        sys.executable, AGENT, "--web", "--web-token", "--port", "0",
        "--config", config,
        "--base-url", f"http://127.0.0.1:{model.server_port}/v1",
        "--api-key", "cli-key",
        "-m", "m1",
    ],
    stdout=log, stderr=log, text=True, env=env,
)

url = None
for _ in range(100):
    log.flush()
    with open(log_path, encoding="utf-8") as reader:
        text = reader.read()
    match = re.search(r"http://\S+\?token=[\w-]+", text)
    if match:
        url = match.group(0)
        break
    if web.poll() is not None:
        break
    time.sleep(0.1)
check("web started", url is not None, open(log_path, encoding="utf-8").read()[-500:])

_session = None


def web_api(path, body=None):
    token = url.rsplit("token=", 1)[1]
    base = url.split("?", 1)[0].rstrip("/")
    global _session
    if _session is None:
        req = urllib.request.Request(
            base + "/api/new", data=b"{}",
            headers={"Content-Type": "application/json", "X-Token": token},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=30) as response:
            _session = json.loads(response.read())["session"]
    if isinstance(body, dict) and "session" not in body:
        body = {**body, "session": _session}
    if body is None and path.startswith(("/api/runtime", "/api/state", "/api/open")):
        path = path + ("&" if "?" in path else "?") + "session=" + _session
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(
        base + path, data=data,
        headers={"Content-Type": "application/json", "X-Token": token},
        method="POST" if body is not None else "GET",
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return 200, response.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8")


try:
    with urllib.request.urlopen(url, timeout=10) as response:
        html = response.read().decode("utf-8")
    check("goal quick button exists", 'id="goal-quick"' in html, "missing goal-quick")
    check("goal popover exists", 'id="goal-popover"' in html, "missing goal-popover")
    check("goal dock exists", 'id="goal-dock"' in html, "missing goal-dock")
    check("goal command handler exists", "handleGoalCommand" in html, "missing handler")
    check("goal renderer exists", "renderGoalDock" in html, "missing renderer")
    check("goal help exists", "/goal start" in html, "missing help")
    check("goal retention setting exists", 'id="set-goal-days"' in html)
    check("goal API is session-scoped",
          re.search(r"SESSION_SCOPED_PATHS\s*=.*?\"/api/goal\"", html, re.S) is not None)

    code, text = web_api('/api/tasks', {'action':'todo','version':0,'value':[{'title':'web任务'}]})
    check('web task created',code==200 and json.loads(text)['todo']['version']==1,text)
    code, text = web_api('/api/tasks', {'action':'todo','version':0,'value':[{'title':'stale'}]})
    check('web task stale version',code==409,text)
    code, text = web_api('/api/tasks', {'action':'todo','version':1,'value':[{'id':'t1','status':'cancelled','reason':'停止'}]})
    check('web user cancellation',code==200 and json.loads(text)['todo']['items'][0]['user_cancelled'],text)
    code, text = web_api('/api/tasks', {'action':'show'})
    check('web task snapshot',code==200 and 'run' in json.loads(text) and 'todo' in json.loads(text),text)
    code, text = web_api('/api/tasks', {'action':'files'})
    check('removed files action rejected',code==400,text)
    code, text = web_api('/api/tasks', {'action':'pause','turn':'wrong'})
    check('web task stale run',code==409,text)
    code, text = web_api("/api/goal", {"action": "start", "objective": "修复测试"})
    check("goal start status", code == 200, f"{code} {text}")
    data = json.loads(text)
    check("goal start active", data["goal"]["status"] == "active", data)
    check("goal start persists objective", data["goal"]["objective"] == "修复测试", data)

    code, text = web_api("/api/runtime")
    runtime = json.loads(text)
    check("runtime reports goal", runtime["goal"]["objective"] == "修复测试", runtime)
    check("runtime goal status", runtime["goal_status"] == "active", runtime)

    code, text = web_api("/api/goal", {"action": "start", "objective": "另一个"})
    check("second active goal rejected", code == 400, f"{code} {text}")

    code, text = web_api("/api/goal", {"action": "pause"})
    check("goal pause status", code == 200, text)
    data = json.loads(text)
    check("goal pause state", data["goal"]["status"] == "paused", data)

    code, text = web_api("/api/plan", {"enabled": True})
    check("plan enable status", code == 200, text)
    data = json.loads(text)
    check("plan pauses goal", data["goal"]["status"] == "paused", data)
    check("plan enable returns goal", data["goal_status"] == "paused", data)

    code, text = web_api("/api/goal", {"action": "resume"})
    check("resume blocked by plan", code == 400, f"{code} {text}")

    code, text = web_api("/api/plan", {"enabled": False})
    check("plan disable status", code == 200, text)
    code, text = web_api("/api/goal", {"action": "resume"})
    check("goal resume after plan", code == 200, text)
    data = json.loads(text)
    check("goal resume active", data["goal"]["status"] == "active", data)

    code, text = web_api("/api/goal", {"action": "confirm"})
    check("confirm active rejected", code == 400, f"{code} {text}")

    code, text = web_api("/api/goal", {"action": "cancel"})
    check("goal cancel status", code == 200, text)
    data = json.loads(text)
    check("goal cancelled", data["goal"]["status"] == "cancelled", data)

    code, text = web_api("/api/open", {})
    opened = json.loads(text)
    check("open returns goal", opened["goal"]["status"] == "cancelled", opened)
    check("open returns goal status", opened["goal_status"] == "cancelled", opened)

    code, text = web_api("/api/goal", {"action": "bogus"})
    check("bad goal action rejected", code == 400, f"{code} {text}")
    code, text = web_api("/api/goal", {"action": "start", "objective": ""})
    check("empty objective rejected", code == 400, f"{code} {text}")
finally:
    web.terminate()
    try:
        web.wait(timeout=10)
    except subprocess.TimeoutExpired:
        web.kill()
    log.close()
    model.shutdown()

print()
if failures:
    print("FAILURES: " + ", ".join(failures))
    raise SystemExit(1)
print("all goal web checks passed")
