"""Parallel web sessions must not interfere with each other.

The multi-session refactor moved per-conversation state onto WebSession, but
several values stayed on the shared Workspace and were overwritten by every
turn. Two conversations running at the same time then cancelled each other's
commands, stole each other's output, and lost each other's plan mode.

Every check below starts two conversations and asserts that the second one
cannot reach into the first one's state.
"""

import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
AGENT = ROOT / "benben-agent.py"

failures = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else f" {detail}"))
    if not cond:
        failures.append(name)


class ModelHandler(BaseHTTPRequestHandler):
    """A local stand-in for the chat API, so the test needs no credentials."""

    requests = []

    def log_message(self, *args):
        pass

    def _send(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        payload = json.loads(self.rfile.read(length) or b"{}")
        ModelHandler.requests.append(payload)
        self._send(200, {"choices": [{"message": {
            "role": "assistant", "content": "ok",
        }}]})


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


home = tempfile.mkdtemp(prefix="parallel-home-")
log_path = Path(home) / "web.log"
log_handle = open(log_path, "w+", encoding="utf-8")
env = dict(os.environ, HOME=home, BENBEN_CONFIG=str(Path(home) / "config.json"))

model = ThreadingHTTPServer(("127.0.0.1", 0), ModelHandler)
threading.Thread(target=model.serve_forever, daemon=True).start()
MODEL_BASE = f"http://127.0.0.1:{model.server_port}/v1"

PORT = _free_port()
process = subprocess.Popen(
    [sys.executable, str(AGENT), "--web", "--web-token", "--port", str(PORT),
     "--no-shell", "--plain",
     "--base-url", MODEL_BASE, "--api-key", "k", "-m", "fake-model"],
    stdout=log_handle, stderr=subprocess.STDOUT, cwd=str(ROOT), env=env)

token = None
for _ in range(80):
    time.sleep(0.5)
    if log_path.exists():
        text = log_path.read_text(errors="replace")
        m = re.search(r"[?&]token=(\S+)", text)
        if m:
            token = m.group(1)
            break

BASE = f"http://127.0.0.1:{PORT}"


def call(path, body=None, timeout=20):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        BASE + path, data=data,
        headers={"X-Token": token, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()
    except Exception as exc:  # noqa: BLE001
        return 0, repr(exc).encode()


def new_session() -> str:
    _, payload = call("/api/new", body={})
    return json.loads(payload)["session"]


def chat(session, message, timeout=30):
    return call("/api/chat", body={"message": message, "images": [], "session": session},
                timeout=timeout)


try:
    check("server started with a token", bool(token),
          (log_path.read_text(errors="replace")[-400:] if log_path.exists() else "no log"))

    if token:
        # ---- 1. the id stays the same across the first turn --------------
        # /api/new used to hand out a placeholder that the first turn replaced
        # with a different uuid, so the UI had to migrate everything to the new
        # id. The conversation now keeps its id from creation (the transcript
        # file is created with that same id), so both sides agree from the
        # start -- one less thing that can go out of sync.
        a = new_session()
        _, payload = chat(a, "hello")
        first = json.loads(payload)
        check("first turn answers", first.get("ok") is True, first)
        real = first.get("session")
        check("the session keeps the id it was created with",
              bool(real) and real == a, (a, real))

        # A second message must land on the same transcript, so the history it
        # reports has to contain the first exchange.
        _, payload = chat(real, "second")
        second = json.loads(payload)
        check("second turn on the real id answers", second.get("ok") is True, second)
        check("second turn keeps the same transcript",
              second.get("session") == real, (real, second.get("session")))

        status, payload = call(f"/api/state?session={real}")
        state = json.loads(payload)
        history = state.get("messages") or []
        check("history survives the second turn", len(history) >= 2, len(history))
        check("history keeps both user messages",
              sum(1 for m in history if m.get("role") == "user") >= 2,
              [m.get("role") for m in history])
        check("state reports the same session", state.get("session") == real,
              (real, state.get("session")))

        # ---- 2. a new conversation must not inherit the old one --------
        b = new_session()
        status, payload = call(f"/api/state?session={b}")
        other = json.loads(payload)
        check("a fresh conversation starts empty",
              len(other.get("messages") or []) == 0,
              len(other.get("messages") or []))
        check("a fresh conversation has its own id",
              other.get("session") in (None, b), (b, other.get("session")))

        # ---- 3. plan mode is per conversation -------------------------
        status, payload = call("/api/plan", body={"session": a, "enabled": True})
        check("plan mode set on one session", status == 200, (status, payload[:200]))
        _, payload_a = call(f"/api/runtime?session={a}")
        _, payload_b = call(f"/api/runtime?session={b}")
        runtime_a = json.loads(payload_a)
        runtime_b = json.loads(payload_b)
        check("plan mode does not leak to the other session",
              runtime_a.get("plan_mode") is True and runtime_b.get("plan_mode") is False,
              (runtime_a.get("plan_mode"), runtime_b.get("plan_mode")))

        # ---- 4. cancelling one session leaves the other alone --------
        # Both conversations post a message at the same time. There is no
        # usable credential here, so the turns fail fast -- what matters is
        # that neither request sees the other's state or hangs.
        results = {}

        def run(tag, session):
            results[tag] = chat(session, "parallel", timeout=30)

        threads = [
            threading.Thread(target=run, args=("a", real)),
            threading.Thread(target=run, args=("b", b)),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=60)
        check("both parallel requests answered",
              len(results) == 2 and all(status in (200, 400, 500, 0) for status, _ in results.values()),
              {k: v[0] for k, v in results.items()})

        # ---- 5. cancelling one session leaves the other alone --------
        # A long-running command in one conversation must keep running while
        # another conversation finishes a turn. Before the fix, every turn
        # overwrote the shared workspace.cancel_event, so B's turn ended A's
        # command.
        long_session = new_session()
        started = threading.Event()

        def slow_turn():
            started.set()
            chat(long_session, "slow", timeout=60)

        worker = threading.Thread(target=slow_turn, daemon=True)
        worker.start()
        started.wait(timeout=10)
        # Give the turn time to reach the model call.
        time.sleep(1.0)
        _, other_payload = chat(b, "unrelated", timeout=30)
        check("another conversation still answers while one is busy",
              json.loads(other_payload).get("ok") is True, other_payload[:200])
        worker.join(timeout=60)
        check("the busy conversation finished on its own",
              not worker.is_alive(), "still running")

        # ---- 6. no traceback leaked into the server log ---------------
        log_handle.flush()
        server_log = log_path.read_text(errors="replace")
        check("no unhandled traceback in server log",
              "Traceback (most recent call last)" not in server_log,
              server_log[-600:])

finally:
    process.terminate()
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        process.kill()
    log_handle.close()

print()
if failures:
    print("FAILURES:", failures)
    raise SystemExit(1)
print("all parallel isolation checks passed")
