"""install_skill / remove_skill 的审批在 Web 上要弹审批框，不再藏在「技能」弹窗里。

真实起一个 Web 服务 + 假模型，模型调 install_skill 装一个带 scripts/ 的高风险
技能：以前的实现只把待批单写到磁盘、回一句 approval_required，Web 上既不弹窗
也不提示，用户不知道要去「技能」弹窗里点。现在它应该和 write_file 一样走审批
通道：SSE 里出现 approval 事件（action=install_skill、detail 里有来源与风险），
点「允许」就装上、点「拒绝」就丢弃。

Run: python3 tests/test_skill_install_approval_web.py
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

AGENT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "benben-agent.py")
failures = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else f"  {detail}"))
    if not cond:
        failures.append(name)


class ModelHandler(BaseHTTPRequestHandler):
    """第一轮发 install_skill，拿到工具结果后收尾。"""

    def log_message(self, *args):
        pass

    def do_POST(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        payload = json.loads(raw) if raw else {}
        messages = payload.get("messages") or []
        last = messages[-1] if messages else {}
        if last.get("role") == "tool":
            message = {"role": "assistant", "content": "final ok"}
            finish = "stop"
        else:
            tool = "install_skill" if "install" in json.dumps(payload) else "remove_skill"
            args = ({"source": ModelHandler.source} if tool == "install_skill"
                    else {"name": "risky-skill"})
            message = {
                "role": "assistant", "content": "",
                "tool_calls": [{
                    "id": "call_1", "type": "function",
                    "function": {"name": tool, "arguments": json.dumps(args)},
                }],
            }
            finish = "tool_calls"
        body = json.dumps({
            "choices": [{"message": message, "finish_reason": finish}],
            "usage": {"prompt_tokens": 5, "completion_tokens": 2},
        }).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    source = ""


model = ThreadingHTTPServer(("127.0.0.1", 0), ModelHandler)
threading.Thread(target=model.serve_forever, daemon=True).start()
model_base = f"http://127.0.0.1:{model.server_port}/v1"

home = tempfile.mkdtemp(prefix="skill-approval-web-")
workspace = os.path.join(home, "workspace")
os.makedirs(workspace)
# 高风险技能源：带 scripts/ 目录 → risk 至少 medium → 走审批。
source = os.path.join(home, "risky-skill-src")
os.makedirs(os.path.join(source, "scripts"))
with open(os.path.join(source, "SKILL.md"), "w", encoding="utf-8") as handle:
    handle.write("---\nname: risky-skill\ndescription: Needs approval.\n---\n# Risky\n")
with open(os.path.join(source, "scripts", "task.sh"), "w", encoding="utf-8") as handle:
    handle.write("#!/bin/sh\necho hi\n")
ModelHandler.source = source

config_path = os.path.join(home, "config.json")
log_path = os.path.join(home, "web.log")
log_handle = open(log_path, "w+", encoding="utf-8")
env = dict(os.environ, HOME=home, BENBEN_CONFIG=config_path, OPENAI_MODEL="env-model")
process = subprocess.Popen(
    [sys.executable, AGENT, "--web", "--web-token", "--port", "0",
     "--config", config_path, "--cwd", workspace,
     "--base-url", model_base, "--api-key", "test-key", "-m", "m1",
     "--skill"],
    stdout=log_handle, stderr=log_handle, text=True, env=env)

url = None
for _ in range(150):
    log_handle.flush()
    match = re.search(r"http://\S+\?token=[\w-]+", open(log_path, encoding="utf-8").read())
    if match:
        url = match.group(0)
        break
    if process.poll() is not None:
        break
    time.sleep(0.1)
check("web started", url is not None, open(log_path, encoding="utf-8").read()[-600:])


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


def read_until(response, wanted, limit=400):
    events = []
    for _ in range(limit):
        event = read_event(response)
        if event is None:
            return None, events
        events.append(event)
        if event.get("type") == wanted:
            return event, events
    return None, events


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

        def stream(message):
            req = urllib.request.Request(
                base + "/api/chat/stream",
                data=json.dumps({"message": message, "images": [], "session": session}).encode(),
                headers={"Content-Type": "application/json", "X-Token": token},
                method="POST")
            return urllib.request.urlopen(req, timeout=180)

        skill_dir = os.path.join(home, ".benben-agent", "skills", "risky-skill")

        # 1) 允许：审批框里出现 install_skill，点允许就装上
        response = stream("install skill please")
        try:
            approval_event, events = read_until(response, "approval")
            approval = json.loads(approval_event["text"]) if approval_event else None
            check("弹出了审批请求", approval is not None, events[-4:])
            check("审批的 action 是 install_skill",
                  approval is not None and approval.get("action") == "install_skill", approval)
            detail = (approval or {}).get("detail") or ""
            check("审批详情带来源", source in detail, detail)
            check("审批详情带风险级别", "风险" in detail and ("medium" in detail or "high" in detail), detail)
            check("审批详情带原因", "原因" in detail, detail)
            check("批准前没装上", not os.path.isdir(skill_dir))
            post("/api/approvals/respond", {"id": approval["id"], "allow": True, "session": session})
            done, rest = read_until(response, "done")
            events += rest
            check("允许后回合正常结束", done is not None and done.get("ok") is True, done)
            text = "\n".join(str(e.get("text") or "") for e in events if e.get("type") == "tool_result")
            check("工具结果显示已安装", "installed" in text or "updated" in text, text[:300])
            check("批准后技能在盘上", os.path.isdir(skill_dir), skill_dir)
            opened = urllib.request.Request(base + "/api/skills", headers={"X-Token": token})
            with urllib.request.urlopen(opened, timeout=30) as resp:
                listing = json.loads(resp.read().decode())
            check("没有残留待批单", not listing.get("pending"), listing.get("pending"))
        finally:
            response.close()

        # 2) 拒绝：丢掉暂存，也不留待批单
        shutil.rmtree(skill_dir, ignore_errors=True)
        response = stream("install skill again")
        try:
            approval_event, events = read_until(response, "approval")
            approval = json.loads(approval_event["text"]) if approval_event else None
            check("第二次也弹了审批", approval is not None, events[-4:])
            if approval:
                post("/api/approvals/respond", {"id": approval["id"], "allow": False, "session": session})
            done, rest = read_until(response, "done")
            events += rest
            check("拒绝后回合正常结束", done is not None, done)
            text = "\n".join(str(e.get("text") or "") for e in events if e.get("type") == "tool_result")
            check("工具结果显示被拒绝", "rejected" in text, text[:300])
            check("拒绝后没装上", not os.path.isdir(skill_dir))
        finally:
            response.close()
finally:
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
    model.shutdown()
    shutil.rmtree(home, ignore_errors=True)

print()
if failures:
    print(f"FAILURES: {len(failures)}")
    for name in failures:
        print("  - " + name)
    sys.exit(1)
print("all skill approval web checks passed")
