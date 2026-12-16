from pathlib import Path
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

AGENT = str(Path(__file__).resolve().parents[1] / "benben-agent.py")
spec = importlib.util.spec_from_file_location("agent", AGENT)
agent = importlib.util.module_from_spec(spec)
spec.loader.exec_module(agent)

failures = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else f" {detail}"))
    if not cond:
        failures.append(name)


class Handler(BaseHTTPRequestHandler):
    requests = []
    mode = "plain"

    def log_message(self, *args):
        pass

    def do_POST(self):
        raw = self.rfile.read(int(self.headers["Content-Length"]))
        payload = json.loads(raw)
        Handler.requests.append(payload)
        if Handler.mode == "reasoning":
            message = {"role": "assistant", "content": "ok", "reasoning_content": "thinking"}
            usage = {
                "prompt_tokens": 5,
                "completion_tokens": 3,
                "total_tokens": 8,
                "completion_tokens_details": {"reasoning_tokens": 2},
            }
        else:
            message = {"role": "assistant", "content": "ok"}
            usage = {"prompt_tokens": 5, "completion_tokens": 1, "total_tokens": 6}
        body = json.dumps({
            "choices": [{"message": message, "finish_reason": "stop"}],
            "usage": usage,
        }).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
threading.Thread(target=server.serve_forever, daemon=True).start()
BASE = f"http://127.0.0.1:{server.server_port}/v1"


def parse(value):
    return agent._parse_reasoning(value)


def payload(value):
    return agent.reasoning_payload(parse(value))


print("== mapping ==")
check("generic low label", parse("low").label == "low")
check("generic low chat", payload("low") == {"reasoning_effort": "low"})
check("generic minimal chat", payload("minimal") == {"reasoning_effort": "minimal"})
check("generic medium chat", payload("medium") == {"reasoning_effort": "medium"})
check("generic high chat", payload("high") == {"reasoning_effort": "high"})
check("generic max chat", payload("max") == {"reasoning_effort": "high"})
check("generic off chat", payload("off") == {"reasoning_effort": "none"})
check("generic none alias", parse("none").level == "off")
# Session metadata stores an explicit reasoning level (including explicit 默认).
persist_dir = tempfile.mkdtemp(prefix="reason-session-")
persist_path = os.path.join(persist_dir, "session.jsonl")
try:
    agent._append_session_reasoning(persist_path, "high")
except agent.SessionError:
    check("missing transcript stays absent", not os.path.exists(persist_path))
else:
    check("missing transcript rejects append", False)
with open(persist_path, "x", encoding="utf-8") as transcript:
    transcript.write('{"_type":"meta"}\n')
agent._append_session_reasoning(persist_path, "high")
found, persisted = agent._session_reasoning_override(persist_path)
check("session reasoning persisted", found and persisted == "high", (found, persisted))
agent._append_session_reasoning(persist_path, None)
found, persisted = agent._session_reasoning_override(persist_path)
check("session reasoning clear persisted", found and persisted is None, (found, persisted))
shutil.rmtree(persist_dir, ignore_errors=True)

for value in ("bogus", "none:low", "deepseek:low", "openai:high"):
    try:
        parse(value)
        check(f"reject {value}", False)
    except agent.ReasoningError:
        check(f"reject {value}", True)

print("== request payload ==")
ws = agent.Workspace(tempfile.mkdtemp(prefix="benben-workspace-"))
for value, expected in [
    ("off", {"reasoning_effort": "none"}),
    ("minimal", {"reasoning_effort": "minimal"}),
    ("low", {"reasoning_effort": "low"}),
    ("medium", {"reasoning_effort": "medium"}),
    ("high", {"reasoning_effort": "high"}),
    ("max", {"reasoning_effort": "high"}),
]:
    Handler.requests.clear()
    client = agent.ChatClient(BASE, "", "m", timeout=5, reasoning=parse(value))
    client.chat([{"role": "user", "content": "hi"}], [])
    sent = Handler.requests[-1]
    ok = all(sent.get(key) == val for key, val in expected.items())
    check(f"inject {value}", ok, sent)
    check(f"no extra temp {value}", "temperature" not in sent, sent)

Handler.requests.clear()
client = agent.ChatClient(BASE, "", "m", timeout=5)
client.chat([{"role": "user", "content": "hi"}], [])
sent = Handler.requests[-1]
check("no config sends nothing", "reasoning_effort" not in sent and "thinking" not in sent, sent)

print("== generic payloads across protocols ==")
resp = agent.ResponsesClient(
    BASE, "", "m", timeout=5, reasoning=parse("medium")
)
resp_payload = resp._build_payload([{"role": "user", "content": "hi"}], [])
check(
    "responses generic medium",
    resp_payload.get("reasoning") == {"effort": "medium"},
    resp_payload,
)
resp_off = agent.ResponsesClient(
    BASE, "", "m", timeout=5, reasoning=parse("off")
)
resp_off_payload = resp_off._build_payload([{"role": "user", "content": "hi"}], [])
check(
    "responses generic off",
    resp_off_payload.get("reasoning") == {"effort": "none"},
    resp_off_payload,
)
anth = agent.AnthropicClient(
    BASE, "", "claude", timeout=5, reasoning=parse("high"), temperature=0.2
)
anth_payload = anth._build_payload([{"role": "user", "content": "hi"}], [])
anth_thinking = anth_payload.get("thinking") or {}
check(
    "anthropic generic high",
    anth_thinking.get("type") == "enabled"
    and anth_thinking.get("budget_tokens") == 6144,
    anth_payload,
)
check(
    "anthropic thinking drops temperature",
    "temperature" not in anth_payload,
    anth_payload,
)
anth_off = agent.AnthropicClient(
    BASE, "", "claude", timeout=5, reasoning=parse("off")
)
anth_off_payload = anth_off._build_payload([{"role": "user", "content": "hi"}], [])
check(
    "anthropic generic off",
    anth_off_payload.get("thinking") == {"type": "disabled"},
    anth_off_payload,
)
anth_small = agent.AnthropicClient(
    BASE, "", "claude", timeout=5, reasoning=parse("low"), max_tokens=1024
)
try:
    anth_small._build_payload([{"role": "user", "content": "hi"}], [])
    check("anthropic small max_tokens rejected", False)
except agent.ChatError:
    check("anthropic small max_tokens rejected", True)

print("== ignored off warning ==")
Handler.mode = "reasoning"
client_off = agent.ChatClient(BASE, "", "m", timeout=5, reasoning=parse("off"))
messages = [{"role": "system", "content": "SYS"}, {"role": "user", "content": "hi"}]
events = []
ok = agent.run_turn(client_off, ws, messages, 2, emit=lambda kind, text: events.append((kind, text)))
check("turn ok", ok)
check("ignored flag", client_off.last_reasoning_ignored is True)
warnings = [text for kind, text in events if kind == "warning"]
check("one warning", len(warnings) == 1, warnings)
check("warning text", warnings and "忽略" in warnings[0], warnings)

client_low = agent.ChatClient(BASE, "", "m", timeout=5, reasoning=parse("low"))
events2 = []
agent.run_turn(client_low, ws, [{"role": "system", "content": "SYS"}, {"role": "user", "content": "hi"}], 2,
               emit=lambda kind, text: events2.append((kind, text)))
check("no warning for low", not any(kind == "warning" for kind, _ in events2), events2)
Handler.mode = "plain"

print("== CLI validation ==")
home = tempfile.mkdtemp(prefix="reasoning-home-")
env = dict(os.environ, HOME=home)
for bad in ("bogus", "deepseek:low", "openai:high"):
    result = subprocess.run(
        [sys.executable, AGENT, "--reasoning", bad, "hi"],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30, env=env,
    )
    check(f"invalid reasoning {bad} exit", result.returncode == 2, result.returncode)
    check(f"invalid reasoning {bad} message", "invalid reasoning level" in result.stderr, result.stderr[-200:])

interactive = subprocess.run(
    [sys.executable, AGENT, "--base-url", BASE, "--api-key", "t", "-m", "Kimi-K3.1-Pro"],
    input="/reasoning\n/reasoning low\n/reasoning\n/reasoning clear\n/reasoning\n/exit\n",
    capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30, env=env,
)
out = interactive.stdout
check("interactive default", "reasoning: default" in out, out[-500:])
check("interactive set", "reasoning: low" in out, out[-500:])
check("interactive clear", "reasoning: cleared" in out, out[-500:])
check("banner reasoning", "reasoning: default" in out, out[:500])

shutil.rmtree(home, ignore_errors=True)

print("== web ==")
home = tempfile.mkdtemp(prefix="reasoning-web-")
env = dict(os.environ, HOME=home, PYTHONUNBUFFERED="1")
Handler.requests.clear()
log_path = os.path.join(home, "web.log")
log_handle = open(log_path, "w+", encoding="utf-8")
web = subprocess.Popen(
    [sys.executable, AGENT, "--web", "--web-token", "--port", "0", "--base-url", BASE,
     "--api-key", "t", "-m", "Kimi-K3.1-Pro", "--reasoning", "low"],
    stdout=log_handle, stderr=log_handle, text=True, env=env,
)
url = None
for _ in range(100):
    log_handle.flush()
    with open(log_path, encoding="utf-8") as reader:
        text = reader.read()
    match = re.search(r"web ui: (http://\S+)", text)
    if match:
        url = match.group(1)
        break
    if web.poll() is not None:
        break
    time.sleep(0.1)
check("web started", url is not None, open(log_path, encoding="utf-8").read()[-300:])
if url:
    base = url.split("?", 1)[0].rstrip("/")
    token = url.rsplit("token=", 1)[1]
    # 多会话：先开一个新会话，之后的请求都带上它。
    _new = urllib.request.Request(
        base + "/api/new", data=b"{}",
        headers={"Content-Type": "application/json", "X-Token": token}, method="POST",
    )
    with urllib.request.urlopen(_new, timeout=30) as _resp:
        _SESSION = json.loads(_resp.read())["session"]

    req = urllib.request.Request(
        base + "/api/chat", data=json.dumps({"message": "hi", "images": [], "session": _SESSION}).encode(),
        headers={"Content-Type": "application/json", "X-Token": token}, method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as response:
        json.loads(response.read())
    sent = Handler.requests[-1]
    check("web inject", sent.get("reasoning_effort") == "low", sent)
    req = urllib.request.Request(
        base + "/api/model", data=json.dumps({"model": "MiniMax-M3.1-Flash", "session": _SESSION}).encode(),
        headers={"Content-Type": "application/json", "X-Token": token}, method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as response:
        data = json.loads(response.read())
    check("web model switch has no provider warning", "reasoning_warning" not in data, data)
    with open(log_path, encoding="utf-8") as reader:
        check("web reasoning log", "reasoning: low" in reader.read())
    req = urllib.request.Request(
        base + "/api/reasoning",
        data=json.dumps({"value": "medium", "session": _SESSION}).encode(),
        headers={"Content-Type": "application/json", "X-Token": token},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as response:
        generic_web = json.loads(response.read())
    check(
        "web generic reasoning",
        generic_web.get("reasoning", {}).get("label") == "medium",
        generic_web,
    )
    reasoning_persisted = False
    for walk_root, _dirs, files in os.walk(home):
        for filename in files:
            if not filename.endswith(".jsonl"):
                continue
            text = open(os.path.join(walk_root, filename), encoding="utf-8").read()
            if '"reasoning"' in text and '"level": "medium"' in text:
                reasoning_persisted = True
                break
    check("web reasoning saved in session metadata", reasoning_persisted)
web.terminate()
try:
    web.wait(timeout=5)
except subprocess.TimeoutExpired:
    web.kill()
log_handle.close()
shutil.rmtree(home, ignore_errors=True)
server.shutdown()

print()
print("FAILURES:", failures if failures else "none")
if failures:
    raise SystemExit(1)
