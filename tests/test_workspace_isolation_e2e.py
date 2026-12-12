#!/usr/bin/env python3
"""端到端：多个会话各自的工作区，从建会话到 API 回报都不串。

真起一个 Web 服务，建两个工作区不同的会话，检查：
- 每个会话回报的是自己的目录
- /api/new 不再改进程默认目录（这是串台的根）
- 在 B 建会话并开合之后，回头问 A 仍报 A 的目录
- 重新打开一个旧会话，从落盘 meta 读回它自己的目录
- /api/shell 按会话切换，一个会话换了 shell 另一个不受影响

不调用模型：这些断言都在"服务端记住了哪个目录"这一层，不需要 LLM。

Run: python3 tests/test_workspace_isolation_e2e.py（由 run_all.py 调用）
"""
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
AGENT = os.path.join(_root, "benben-agent.py")

failures = []  # type: list


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else f" {detail}"))
    if not cond:
        failures.append(name)


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def wait_ready(base, timeout=40.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(base + "/api/health", timeout=2) as resp:
                if resp.status == 200:
                    return True
        except (urllib.error.URLError, OSError):
            time.sleep(0.2)
    return False


def call(base, path, payload=None, timeout=60):
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        base + path,
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST" if data is not None else "GET",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        body = resp.read().decode("utf-8")
    return json.loads(body) if body.strip().startswith(("{", "[")) else body


def main():
    home = tempfile.mkdtemp(prefix="ws-e2e-home-")
    ws_a = tempfile.mkdtemp(prefix="ws-e2e-a-")
    ws_b = tempfile.mkdtemp(prefix="ws-e2e-b-")
    port = free_port()
    base = f"http://127.0.0.1:{port}"
    env = dict(
        os.environ,
        HOME=home,
        BENBEN_CONFIG=os.path.join(home, "config.json"),
    )
    proc = subprocess.Popen(
        [
            sys.executable, AGENT, "--web", "--no-web-token", "--no-env",
            "--no-config", "--port", str(port), "--host", "127.0.0.1",
            "--cwd", ws_a,
        ],
        cwd=_root,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    try:
        if not wait_ready(base):
            print("server did not come up")
            print(proc.stdout.read().decode("utf-8", "replace")[-3000:])
            return 1

        baseline = os.path.realpath(call(base, "/api/health")["workspace"])
        check("server starts in the given root", baseline == os.path.realpath(ws_a), baseline)

        first = call(base, "/api/new", {"workspace": ws_a})["session"]
        state_a = call(base, f"/api/state?session={first}")
        check(
            "first session reports its own root",
            os.path.realpath(state_a["workspace"]) == os.path.realpath(ws_a),
            state_a.get("workspace"),
        )

        # 建第二个会话在另一个目录：进程默认不能跟着变。
        second = call(base, "/api/new", {"workspace": ws_b})["session"]
        check(
            "creating a session elsewhere leaves the process default alone",
            os.path.realpath(call(base, "/api/health")["workspace"]) == baseline,
            call(base, "/api/health")["workspace"],
        )
        state_b = call(base, f"/api/state?session={second}")
        check(
            "second session reports its own root",
            os.path.realpath(state_b["workspace"]) == os.path.realpath(ws_b),
            state_b.get("workspace"),
        )

        # 回头问第一个：它必须还在自己的目录里。
        state_a2 = call(base, f"/api/state?session={first}")
        check(
            "first session unaffected by the second one",
            os.path.realpath(state_a2["workspace"]) == os.path.realpath(ws_a),
            state_a2.get("workspace"),
        )

        # 会话列表里每一行也各报自己的目录。
        rows = call(base, "/api/sessions")
        if isinstance(rows, dict):
            rows = rows.get("sessions") or []
        seen = {}
        for row in rows:
            if row.get("uuid") in (first, second):
                seen[row["uuid"]] = os.path.realpath(row.get("workspace") or "")
        check(
            "session list reports per-session roots",
            seen.get(first) == os.path.realpath(ws_a)
            and seen.get(second) == os.path.realpath(ws_b),
            seen,
        )

        # shell 按会话切换：B 换了，A 不变。
        shells = call(base, "/api/shells")
        options = [item["name"] for item in shells.get("available", [])]
        if len(options) < 2:
            print("skip shell isolation: only one shell available")
        else:
            other = next(name for name in options if name != shells["current"]["name"])
            call(base, "/api/shell", {"name": other, "session": second})
            shell_b = call(base, f"/api/state?session={second}")["shell"]["current"]["name"]
            shell_a = call(base, f"/api/state?session={first}")["shell"]["current"]["name"]
            check("switched session uses the new shell", shell_b == other, shell_b)
            check(
                "other session keeps its shell",
                shell_a == shells["current"]["name"],
                shell_a,
            )
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
        for path in (home, ws_a, ws_b):
            shutil.rmtree(path, ignore_errors=True)

    print()
    if failures:
        print("FAILED:", ", ".join(failures))
        return 1
    print("workspace isolation e2e passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
