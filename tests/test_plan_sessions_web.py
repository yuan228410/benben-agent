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

AGENT = str(Path(__file__).resolve().parents[1] / "benben-agent.py")
failures = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else f" {detail}"))
    if not cond:
        failures.append(name)


class ModelHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        payload = json.loads(raw) if raw else {}
        messages = payload.get("messages") or []
        last = messages[-1] if messages else {}
        text = last.get("content") or ""
        if isinstance(text, list):
            text = " ".join(
                str(part.get("text") or "")
                for part in text
                if isinstance(part, dict)
            )
        if "fail step" in text:
            # 两步：先把 s1 置 running，再失败 —— 计划随之进入 failed。
            message = {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {
                        "id": "call_run",
                        "type": "function",
                        "function": {
                            "name": "update_plan_step",
                            "arguments": json.dumps({"step_id": "s1", "status": "running"}),
                        },
                    },
                    {
                        "id": "call_fail",
                        "type": "function",
                        "function": {
                            "name": "update_plan_step",
                            "arguments": json.dumps({"step_id": "s1", "status": "failed",
                                                     "note": "boom"}),
                        },
                    },
                ],
            }
            finish = "tool_calls"
            body = json.dumps({
                "choices": [{"message": message, "finish_reason": finish}],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1},
            }).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if "replan now" in text:
            message = {
                "role": "assistant",
                "content": "",
                "tool_calls": [{
                    "id": "call_replan",
                    "type": "function",
                    "function": {
                        "name": "replan_plan",
                        "arguments": json.dumps({
                            "plan": "Session A plan v2",
                            "objective": "Session A objective v2",
                            "steps": [{"id": "s1", "title": "One again"}],
                            "reason": "retry",
                        }),
                    },
                }],
            }
            finish = "tool_calls"
            body = json.dumps({
                "choices": [{"message": message, "finish_reason": finish}],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1},
            }).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if "make plan" in text:
            message = {
                "role": "assistant",
                "content": "",
                "tool_calls": [{
                    "id": "call_plan",
                    "type": "function",
                    "function": {
                        "name": "submit_plan",
                        "arguments": json.dumps({
                            "plan": "Session A plan",
                            "objective": "Session A objective",
                            "steps": [
                                {"id": "s1", "title": "One"},
                                {"id": "s2", "title": "Two"},
                            ],
                            "questions": [{"id": "q1", "text": "Which library?"}],
                            "acceptance_commands": [],
                        }),
                    },
                }],
            }
            finish = "tool_calls"
        else:
            message = {"role": "assistant", "content": "ok"}
            finish = "stop"
        body = json.dumps({
            "choices": [{"message": message, "finish_reason": finish}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1},
        }).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


model = ThreadingHTTPServer(("127.0.0.1", 0), ModelHandler)
threading.Thread(target=model.serve_forever, daemon=True).start()
model_base = f"http://127.0.0.1:{model.server_port}/v1"

home = tempfile.mkdtemp(prefix="plan-sessions-web-")
workspace = os.path.join(home, "workspace")
os.makedirs(workspace)
config_path = os.path.join(home, "config.json")
log_path = os.path.join(home, "web.log")
log_handle = open(log_path, "w+", encoding="utf-8")
env = dict(
    os.environ,
    HOME=home,
    BENBEN_CONFIG=config_path,
    OPENAI_MODEL="env-model",
)
process = subprocess.Popen(
    [
        sys.executable, AGENT, "--web", "--web-token", "--port", "0",
        "--config", config_path,
        "--cwd", workspace,
        "--base-url", model_base,
        "--api-key", "test-key",
        "-m", "m1",
    ],
    stdout=log_handle,
    stderr=log_handle,
    text=True,
    env=env,
)
url = None
for _ in range(150):
    log_handle.flush()
    with open(log_path, encoding="utf-8") as reader:
        text = reader.read()
    match = re.search(r"http://\S+\?token=[\w-]+", text)
    if match:
        url = match.group(0)
        break
    if process.poll() is not None:
        break
    time.sleep(0.1)
check("plan sessions web started", url is not None, open(log_path, encoding="utf-8").read()[-800:])

token = url.rsplit("token=", 1)[1]
base = url.split("?", 1)[0].rstrip("/")
# 多会话：先开一个会话，后续请求都带上它。
_session_req = urllib.request.Request(
    base + "/api/new", data=b"{}",
    headers={"Content-Type": "application/json", "X-Token": token}, method="POST",
)
with urllib.request.urlopen(_session_req, timeout=30) as _resp:
    SESSION = json.loads(_resp.read())["session"]


def api(path, body=None, expect_error=False, session=None):
    if isinstance(body, dict) and "session" not in body:
        body = {**body, "session": SESSION}
    if body is None and path.startswith(("/api/runtime", "/api/state")):
        sid = session or SESSION
        path = path + ("&" if "?" in path else "?") + "session=" + sid
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        base + path,
        data=data,
        headers={"Content-Type": "application/json", "X-Token": token},
        method="POST" if body is not None else "GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as response:
            text = response.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        if expect_error:
            return exc.code, exc.read().decode("utf-8")
        raise RuntimeError(f"HTTP {exc.code}: {exc.read().decode('utf-8')}") from exc
    return 200, text


def api_json(path, body=None, expect_error=False, session=None):
    code, text = api(path, body, expect_error, session)
    if expect_error:
        return code, text
    return json.loads(text)


def chat_stream(message):
    req = urllib.request.Request(
        base + "/api/chat/stream",
        data=json.dumps({"message": message, "images": [], "session": SESSION}).encode(),
        headers={"Content-Type": "application/json", "X-Token": token},
        method="POST",
    )
    return urllib.request.urlopen(req, timeout=60)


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


def read_until_done(response, limit=200):
    events = []
    for _ in range(limit):
        event = read_event(response)
        if event is None:
            return None, events
        events.append(event)
        if event.get("type") == "done":
            return event, events
    return None, events


try:
    code, text = api("/api/plan", {"enabled": True})
    check("plan mode enabled", code == 200, text)

    response = chat_stream("make plan")
    try:
        done, events = read_until_done(response)
        plans = [event for event in events if event.get("type") == "plan"]
        check("session A plan event", bool(plans), events)
        check(
            "session A plan text",
            "Session A plan" in (plans[0].get("text") if plans else ""),
            plans,
        )
        check("session A done", done is not None, events[-5:])
        session_a = done.get("session") if done else None
        check("session A id", isinstance(session_a, str) and session_a, session_a)
    finally:
        response.close()

    runtime = api_json("/api/runtime")
    check("session A pending", runtime["plan_pending"] is True, runtime)
    check("session A mode", runtime["plan_mode"] is True, runtime)

    code, text = api("/api/new", {})
    check("new session ok", code == 200, text)
    new_id = json.loads(text)["session"]
    # 新会话是独立的一格，计划模式回到默认值；旧会话不受影响。
    runtime = api_json("/api/runtime", session=new_id)
    check("new session plan mode reset", runtime["plan_mode"] is False, runtime)
    check("new session plan cleared", runtime["plan_pending"] is False, runtime)
    code, text = api("/api/plan", {"enabled": True, "session": new_id})
    check("unsaved session plan on", code == 200, text)
    plans_dir = os.path.join(home, ".benben-agent", "plans")
    check("unsaved session writes no plan file",
          not os.path.exists(os.path.join(plans_dir, new_id + ".json")), new_id)
    code, text = api("/api/plan", {"enabled": False, "session": new_id})
    check("unsaved session plan off", code == 200, text)

    response = chat_stream("hello")
    try:
        done, events = read_until_done(response)
        check("new session done", done is not None, events[-5:])
        check(
            "new session no old plan",
            not any(event.get("type") == "plan" for event in events),
            events,
        )
    finally:
        response.close()

    code, text = api(
        "/api/open",
        {"session": session_a},
    )
    check("open session A ok", code == 200, text)
    runtime = api_json("/api/runtime")
    check("session A mode restored", runtime["plan_mode"] is True, runtime)
    check("session A pending restored", runtime["plan_pending"] is True, runtime)

    code, text = api("/api/delete", {"session": session_a})
    check("delete session A ok", code == 200, text)
    # 删除会把该会话从内存里摘掉，它的计划状态随之消失。
    deleted = json.loads(text)
    check("delete drops in-memory state", deleted["dropped"] is True, deleted)

    code, text = api("/api/session/restore", {"session": session_a})
    check("restore session A ok", code == 200, text)
    code, text = api("/api/open", {"session": session_a})
    check("reopen session A ok", code == 200, text)
    runtime = api_json("/api/runtime", session=session_a)
    check("deleted plan not restored", runtime["plan_pending"] is False, runtime)
    check("deleted plan mode not restored", runtime["plan_mode"] is False, runtime)

    # ---------- approval / rejection endpoints ----------
    code, text = api("/api/new", {})
    check("approval session new", code == 200, text)
    SESSION = json.loads(text)["session"]
    code, text = api("/api/plan", {"enabled": True})
    check("approval session plan on", code == 200, text)
    response = chat_stream("make plan")
    try:
        done, events = read_until_done(response)
        check("approval plan done", done is not None, events[-5:])
    finally:
        response.close()
    runtime = api_json("/api/runtime")
    plan = runtime.get("plan") or {}
    check("approval plan pending", runtime.get("plan_pending") is True, runtime)
    check("approval plan has structured step", bool(plan.get("steps")), plan)
    code, text = api("/api/plan/answer", {
        "plan_id": plan.get("id"),
        "revision": plan.get("revision"),
        "question_id": plan["questions"][0]["id"],
        "answer": "standard library",
    })
    check("answer endpoint status", code == 200, text)
    answered = json.loads(text)
    check("answer stored", answered["plan"]["questions"][0]["answer"] == "standard library", answered)
    code, text = api("/api/plan/approve", {
        "plan_id": plan.get("id"),
        "revision": plan.get("revision"),
        "mode": "steps",
        "step_ids": [plan["steps"][0]["id"]],
    })
    check("approve endpoint status", code == 200, text)
    approved = json.loads(text)
    check("approve clears pending", approved["plan_pending"] is False, approved)
    check("approve leaves plan mode", approved["plan_mode"] is False, approved)
    check("approve records selected step",
          approved["plan"]["approval"]["mode"] == "steps", approved["plan"])
    check("approve returns execution prompt",
          "已批准" in approved.get("execution", ""), approved.get("execution"))
    code, text = api("/api/open", {"session": SESSION})
    opened = json.loads(text)
    check("approved plan persists on open",
          (opened.get("plan") or {}).get("status") == "approved", opened.get("plan"))
    check("approved plan mode stays off", opened.get("plan_mode") is False, opened)

    code, text = api("/api/new", {})
    check("reject session new", code == 200, text)
    SESSION = json.loads(text)["session"]
    code, text = api("/api/plan", {"enabled": True})
    check("reject session plan on", code == 200, text)
    response = chat_stream("make plan")
    try:
        done, events = read_until_done(response)
        check("reject plan done", done is not None, events[-5:])
    finally:
        response.close()
    runtime = api_json("/api/runtime")
    plan = runtime.get("plan") or {}
    code, text = api("/api/plan/reject", {
        "plan_id": plan.get("id"),
        "revision": plan.get("revision"),
        "feedback": "please add a test step",
    })
    check("reject endpoint status", code == 200, text)
    rejected = json.loads(text)
    check("reject clears pending", rejected["plan_pending"] is False, rejected)
    check("reject keeps plan mode", rejected["plan_mode"] is True, rejected)
    check("reject stores status", rejected["plan"]["status"] == "rejected", rejected["plan"])
    check("reject stores feedback",
          rejected["plan"].get("feedback") == "please add a test step", rejected["plan"])
    response = chat_stream("make plan")
    try:
        done, events = read_until_done(response)
        check("replan after reject done", done is not None, events[-5:])
    finally:
        response.close()
    runtime = api_json("/api/runtime")
    plan = runtime.get("plan") or {}
    check("rejected drafts stay out of revision history",
          plan.get("history") == [], plan.get("history"))
    # 走一遍真实的"批准 → 失败 → replan"，历史修订里才会有可回滚的版本。
    code, text = api("/api/plan/approve", {
        "plan_id": plan.get("id"),
        "revision": plan.get("revision"),
        "mode": "all",
    })
    check("approve the reworked plan", code == 200, text)
    response = chat_stream("fail step")
    try:
        done, events = read_until_done(response)
        check("failed step turn done", done is not None, events[-5:])
    finally:
        response.close()
    runtime = api_json("/api/runtime")
    failed_plan = runtime.get("plan") or {}
    check("step failure marks the plan failed",
          failed_plan.get("status") == "failed", failed_plan.get("status"))
    response = chat_stream("replan now")
    try:
        done, events = read_until_done(response)
        check("replan turn done", done is not None, events[-5:])
    finally:
        response.close()
    runtime = api_json("/api/runtime")
    plan = runtime.get("plan") or {}
    check("replan keeps the failed version in history", bool(plan.get("history")), plan)
    # replan 之后不再回到"待批准"：批准范围沿用，重新进入执行。
    # 这里脚本化的模型不再更新步骤，于是随后按"停摆"规则又变成 failed，
    # 所以只看有没有重新走批准这一步。
    check("replan resumes without asking for approval",
          runtime.get("plan_pending") is False
          and bool((plan.get("approval") or {}).get("reapproved_at"))
          and plan.get("revision") == 3,
          (plan.get("status"), runtime.get("plan_pending"), plan.get("revision"),
           plan.get("approval")))
    kept = {step["id"]: step["status"] for step in plan.get("steps") or []}
    check("replan keeps finished work and the missed step",
          kept.get("s1") == "failed" and kept.get("s2") == "pending", kept)
    code, text = api("/api/plan/rollback", {
        "plan_id": plan.get("id"),
        "revision": plan["history"][0]["revision"],
    })
    check("rollback endpoint status", code == 200, text)
    rolled = json.loads(text)
    check("rollback creates pending revision", rolled["plan_pending"] is True, rolled)
    check("rollback re-enters plan mode", rolled["plan_mode"] is True, rolled)
    check("rollback increments revision",
          rolled["plan"]["revision"] > plan["revision"], rolled["plan"])
finally:
    process.terminate()
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        process.kill()
    log_handle.close()
    model.shutdown()

print()
if failures:
    print("FAILURES:", ", ".join(failures))
    raise SystemExit(1)
print("FAILURES: none")
