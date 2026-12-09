#!/usr/bin/env python3
"""真模型并发验证：多个会话同时跑，工作区互不串台。

和其它测试不同，这个用真实连接（读 ~/.benben-agent/config.json），
因为要验证的是"模型实际收到了哪个工作区"，只有端到端才算数。

覆盖：
1. 两个会话各自在不同目录，并发发消息，各自拿到自己的 pwd
2. 会话数 > 2 时的并发交错
3. 并发期间 /api/state 始终报告各自的目录
4. 并发结束后回头问第一个，仍然是它自己的目录
5. 并发期间进程默认目录从不改变

跑法（**需要真实模型凭据，不会进 run_all**）：
    BENBEN_LIVE_LLM=1 python3 tests/manual_workspace_concurrent_llm.py

没设 BENBEN_LIVE_LLM=1 时直接跳过并返回 0。
"""
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
AGENT = os.path.join(ROOT, "benben-agent.py")

failures = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else f" {detail}"))
    if not cond:
        failures.append(name)


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def call(base, path, payload=None, timeout=600):
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        base + path, data=data,
        headers={"Content-Type": "application/json"},
        method="POST" if data is not None else "GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        return {"_http_error": exc.code, "_body": exc.read().decode("utf-8", "replace")[:800]}
    try:
        return json.loads(body)
    except json.JSONDecodeError:
        return {"_raw": body}


def main():
    if not os.environ.get("BENBEN_LIVE_LLM"):
        print("skip: 需要真实模型；设 BENBEN_LIVE_LLM=1 才跑")
        return 0
    real_config = os.path.expanduser("~/.benben-agent/config.json")
    if not os.path.exists(real_config):
        print("skip: no real config at", real_config)
        return 0

    home = tempfile.mkdtemp(prefix="conc-home-")
    # 配置必须在 $HOME/.benben-agent/ 下，服务端只认这个位置。
    os.makedirs(os.path.join(home, ".benben-agent"), exist_ok=True)
    shutil.copy(real_config, os.path.join(home, ".benben-agent", "config.json"))

    workspaces = [tempfile.mkdtemp(prefix=f"conc-ws-{i}-") for i in range(3)]
    port = free_port()
    base = f"http://127.0.0.1:{port}"
    proc = subprocess.Popen(
        [sys.executable, AGENT, "--web", "--port", str(port), "--host", "127.0.0.1",
         "--cwd", workspaces[0]],
        cwd=ROOT, env=dict(os.environ, HOME=home),
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
    )
    try:
        deadline = time.time() + 40
        while time.time() < deadline:
            try:
                urllib.request.urlopen(base + "/api/health", timeout=2)
                break
            except Exception:
                time.sleep(0.3)
        else:
            print("server did not start")
            print(proc.stdout.read().decode("utf-8", "replace")[-2000:])
            return 1

        baseline = os.path.realpath(call(base, "/api/health")["workspace"])
        check("server starts in the given root", baseline == os.path.realpath(workspaces[0]), baseline)

        sessions = []
        for ws in workspaces:
            sessions.append(call(base, "/api/new", {"workspace": ws})["session"])

        # ---- 并发：三个会话同时问 pwd -------------------------------- #
        results = {}
        errors = {}
        barrier = threading.Barrier(len(sessions))

        def ask(index):
            uuid = sessions[index]
            expected = workspaces[index]
            try:
                barrier.wait(timeout=30)
                reply = call(base, "/api/chat", {
                    "session": uuid,
                    "message": "Run the shell command `pwd` and reply with only its output.",
                })
                results[index] = reply
            except Exception as exc:  # noqa: BLE001
                errors[index] = repr(exc)

        threads = [threading.Thread(target=ask, args=(i,)) for i in range(len(sessions))]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=600)

        check("no thread raised", not errors, errors)
        for i, ws in enumerate(workspaces):
            reply = results.get(i, {})
            text = json.dumps(reply, ensure_ascii=False)
            expected = os.path.realpath(ws)
            others = [os.path.realpath(w) for j, w in enumerate(workspaces) if j != i]
            check(
                f"concurrent session {i} answered from its own directory",
                expected in text,
                text[:400],
            )
            check(
                f"concurrent session {i} did not mention another workspace",
                not any(other in text for other in others),
                text[:400],
            )

        # ---- 并发期间进程默认不变 ------------------------------------ #
        check(
            "process default unchanged during concurrent turns",
            os.path.realpath(call(base, "/api/health")["workspace"]) == baseline,
            call(base, "/api/health")["workspace"],
        )

        # ---- 每格 state 仍报各自目录 --------------------------------- #
        for i, ws in enumerate(workspaces):
            state = call(base, f"/api/state?session={sessions[i]}")
            check(
                f"session {i} state reports its own root after the concurrent turns",
                os.path.realpath(state.get("workspace", "")) == os.path.realpath(ws),
                state.get("workspace"),
            )

        # ---- 并发结束后回头再问第一个 -------------------------------- #
        again = call(base, "/api/chat", {
            "session": sessions[0],
            "message": "Again: run `pwd` and reply with only its output.",
        })
        text = json.dumps(again, ensure_ascii=False)
        check(
            "first session still answers from its own directory afterwards",
            os.path.realpath(workspaces[0]) in text,
            text[:400],
        )
        check(
            "first session does not mention the other workspaces",
            not any(os.path.realpath(w) in text for w in workspaces[1:]),
            text[:400],
        )
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
        for path in [home] + workspaces:
            shutil.rmtree(path, ignore_errors=True)

    print()
    if failures:
        print("FAILED:", ", ".join(failures))
        return 1
    print("concurrent workspace isolation (real model) passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
