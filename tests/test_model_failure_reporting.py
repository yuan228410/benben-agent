"""模型请求失败（ChatError）要说明白是「失败」而不是「中断」。

三件事一起验证（真起 Web 服务，连接指向没人监听的端口，max_retries=0）：
  * SSE 里发一条 error 事件（前端据此给会话行打红圈、状态栏「请求失败」）；
  * done.outcome 是 "error"，任务中心 run.phase 是 "failed"（不是 interrupted）；
  * 服务端 stderr 打印 `[chat] model request failed: ...`（控制台能查到原因）。

Run: python3 tests/test_model_failure_reporting.py
"""
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
AGENT = os.path.join(ROOT, "benben-agent.py")
failures = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else f"  {detail}"))
    if not cond:
        failures.append(name)


home = tempfile.mkdtemp(prefix="model-failure-")
workspace = os.path.join(home, "ws")
os.makedirs(workspace, exist_ok=True)
config_path = os.path.join(home, "config.json")
with open(config_path, "w", encoding="utf-8") as handle:
    json.dump({
        "version": 2,
        "active": "dead",
        "defaults": {"max_retries": 0},
        "connections": {"dead": {
            "provider": "custom",
            "base_url": "http://127.0.0.1:9/v1",
            "api_format": "openai-chat-completions",
            "model": "m",
            "api_key": "k",
        }},
    }, handle)

log_path = os.path.join(home, "stderr.log")
log_handle = open(log_path, "w+", encoding="utf-8")
process = subprocess.Popen(
    [sys.executable, AGENT, "--web", "--web-token", "--port", "0",
     "--config", config_path, "--cwd", workspace, "-m", "m"],
    stdout=log_handle, stderr=log_handle, text=True,
    env=dict(os.environ, HOME=home, BENBEN_CONFIG=config_path),
)

url = None
for _ in range(200):
    log_handle.flush()
    match = re.search(r"http://\S+\?token=[\w-]+", open(log_path, encoding="utf-8").read())
    if match:
        url = match.group(0)
        break
    if process.poll() is not None:
        break
    time.sleep(0.1)
check("server started", url is not None, open(log_path, encoding="utf-8").read()[-600:])


def read_event(response):
    data_lines = []
    while True:
        raw = response.readline()
        if not raw:
            return None
        line = raw.decode("utf-8").rstrip("\n")
        if line == "":
            if not data_lines:
                continue
            payload = "\n".join(data_lines)
            data_lines = []
            if payload.startswith("data: "):
                return json.loads(payload[6:])
            continue
        if line.startswith("data: "):
            data_lines.append(line)


try:
    if url:
        token = url.rsplit("token=", 1)[1]
        base = url.split("?", 1)[0].rstrip("/")

        def post(path, body):
            req = urllib.request.Request(
                base + path, data=json.dumps(body).encode(),
                headers={"Content-Type": "application/json", "X-Token": token},
                method="POST")
            with urllib.request.urlopen(req, timeout=60) as resp:
                return json.loads(resp.read().decode() or "{}")

        session = post("/api/new", {"workspace": workspace})["session"]
        events = []
        req = urllib.request.Request(
            base + "/api/chat/stream",
            data=json.dumps({"message": "hi", "images": [], "session": session}).encode(),
            headers={"Content-Type": "application/json", "X-Token": token},
            method="POST")
        with urllib.request.urlopen(req, timeout=120) as resp:
            while True:
                event = read_event(resp)
                if event is None:
                    break
                events.append(event)
                if event.get("type") == "done":
                    break
        types = [e.get("type") for e in events]
        check("发了 error 事件（前端红圈+请求失败）", "error" in types, types)
        done = next((e for e in events if e.get("type") == "done"), None)
        check("done.outcome 是 error", done is not None and done.get("outcome") == "error", done)
        check("done.ok 是 false", done is not None and done.get("ok") is False, done)

        run = post("/api/tasks", {"session": session, "action": "show"})["run"]
        check("任务中心 phase 是 failed（不是 interrupted）", run.get("phase") == "failed", run.get("phase"))
        check("任务中心 live=False", run.get("live") is False, run.get("live"))
        # max_retries=0 时不该出现重试记录：证明配置真的传到了客户端。
        retries = [e for e in (run.get("timeline") or []) if e.get("kind") == "retry"]
        check("max_retries=0 时没有重试", not retries, retries)
    log_handle.flush()
    log_text = open(log_path, encoding="utf-8").read()
    check("服务端 stderr 打了失败原因", "[chat] model request failed" in log_text, log_text[-800:])
finally:
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()

print()
if failures:
    print(f"FAILURES: {len(failures)}")
    for name in failures:
        print("  - " + name)
    sys.exit(1)
print("all model failure reporting checks passed")
