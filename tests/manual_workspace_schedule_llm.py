#!/usr/bin/env python3
"""定时任务的工作区：建在哪个目录，就在哪个目录跑。

定时任务在自己的线程里执行，而 ContextVar 不跨线程传播——线程里读
workspace.root 会回落到进程默认。这里专门验证这条路径不会把任务带到
别的目录去，同时验证"任务运行期间另一个 Web 会话活跃"也不影响它。

用真实模型（读 ~/.benben-agent/config.json），因为要验证模型实际
执行命令时用哪个目录。

跑法（**需要真实模型凭据，不会进 run_all**）：
    BENBEN_LIVE_LLM=1 python3 tests/manual_workspace_schedule_llm.py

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
        print("skip: no real config")
        return 0

    home = tempfile.mkdtemp(prefix="sched-home-")
    os.makedirs(os.path.join(home, ".benben-agent"), exist_ok=True)
    shutil.copy(real_config, os.path.join(home, ".benben-agent", "config.json"))

    ws_a = tempfile.mkdtemp(prefix="sched-ws-a-")
    ws_b = tempfile.mkdtemp(prefix="sched-ws-b-")
    port = free_port()
    base = f"http://127.0.0.1:{port}"
    proc = subprocess.Popen(
        [sys.executable, AGENT, "--web", "--schedule", "--port", str(port),
         "--host", "127.0.0.1", "--cwd", ws_a],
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

        # 会话 A 绑在 ws_a，会话 B 绑在 ws_b。
        session_a = call(base, "/api/new", {"workspace": ws_a})["session"]
        session_b = call(base, "/api/new", {"workspace": ws_b})["session"]

        # 让 B 去建一个定时任务。任务的工作区应当记成 ws_b。
        created = call(base, "/api/chat", {
            "session": session_b,
            "message": (
                "Call create_schedule exactly once with name='pwdcheck', "
                "prompt='Run the shell command `pwd` and write its output verbatim.', "
                "and when='daily 03:00'. Then reply with the task id it returns."
            ),
        }, timeout=600)
        created_text = json.dumps(created, ensure_ascii=False)
        check("schedule was created (tool ran)", created.get("ok") is True, created_text[:500])
        # 工具的返回内容里必须真的有任务 id，不能只看模型的总结。
        check(
            "create_schedule returned a task id",
            "定时任务已创建" in created_text,
            created_text[:600],
        )

        tasks = call(base, "/api/schedules").get("tasks") or []
        mine = [t for t in tasks if t.get("name") == "pwdcheck"]
        check("task shows up in the schedule list", bool(mine), tasks)
        if mine:
            recorded = os.path.realpath(mine[0].get("workspace") or "")
            check(
                "task recorded B's workspace, not the process default",
                recorded == os.path.realpath(ws_b),
                f"recorded={recorded} expected={os.path.realpath(ws_b)} baseline={baseline}",
            )

            # 任务运行期间让 A 也发一轮，确认两边都不串。
            ran = {}
            run_error = {}

            def trigger():
                try:
                    ran["result"] = call(base, "/api/schedules/run", {"id": mine[0]["id"]}, timeout=600)
                except Exception as exc:  # noqa: BLE001
                    run_error["e"] = repr(exc)

            def ask_a():
                try:
                    ran["a"] = call(base, "/api/chat", {
                        "session": session_a,
                        "message": "Run the shell command `pwd` and reply with only its output.",
                    }, timeout=600)
                except Exception as exc:  # noqa: BLE001
                    run_error["a"] = repr(exc)

            t1 = threading.Thread(target=trigger)
            t2 = threading.Thread(target=ask_a)
            t1.start(); t2.start()
            t1.join(timeout=600); t2.join(timeout=600)

            check("no error while the task and session A ran together", not run_error, run_error)

            # /api/schedules/run 只是排队，立刻返回"已排队"。要等它真跑完再看
            # 历史，否则拿到的永远是空的——这不是产品问题，是接口语义。
            history_text = ""
            runs: list = []
            task_id = mine[0]["id"]
            deadline = time.time() + 300
            while time.time() < deadline:
                payload = call(base, "/api/schedules/history", {"id": task_id, "limit": 5})
                runs = payload.get("runs") or []
                history_text = json.dumps(payload, ensure_ascii=False)
                if runs:
                    break
                time.sleep(3)

            check(
                "the scheduled task actually produced a run record",
                bool(runs),
                history_text[:500],
            )
            check(
                "the scheduled task ran in B's workspace",
                os.path.realpath(ws_b) in history_text,
                history_text[:800],
            )
            check(
                "the scheduled task did not run in the process default",
                os.path.realpath(baseline) not in history_text
                or os.path.realpath(baseline) == os.path.realpath(ws_b),
                history_text[:800],
            )
            a_text = json.dumps(ran.get("a", {}), ensure_ascii=False)
            check(
                "session A still answered from its own workspace",
                os.path.realpath(ws_a) in a_text,
                a_text[:500],
            )
            check(
                "session A did not mention B's workspace",
                os.path.realpath(ws_b) not in a_text,
                a_text[:500],
            )

        check(
            "process default still unchanged",
            os.path.realpath(call(base, "/api/health")["workspace"]) == baseline,
            call(base, "/api/health")["workspace"],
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
    print("scheduled task workspace (real model) passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
