# 裸 -c 只恢复本工作区的会话。
#
# 以前 latest_session_uuid() 扫所有工作区的会话挑最新的：cd 到 A 项目敲
# `benben-agent -c`，如果最近用的是 B 项目，就把 B 的会话打开、工作空间也
# 跟着切到 B——两条项目串线。TUI 的注释一直写着"只挑本工作区的"，实现
# 却没这么做。
#
# 现在：裸 -c 只在当前工作区里挑；本工作区没有会话就提示并按新会话启动，
# 不去碰别的工作区。--resume <uuid> 是用户点名，跨工作区照旧切。
#
# Run: python3 tests/test_resume_scope.py
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
AGENT = ROOT / "benben-agent.py"
failures = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else f" {detail}"))
    if not cond:
        failures.append(name)


spec = importlib.util.spec_from_file_location("agent_resume_scope", AGENT)
agent = importlib.util.module_from_spec(spec)
sys.argv = ["benben-agent.py"]
spec.loader.exec_module(agent)

home = tempfile.mkdtemp(prefix="resume-scope-")
os.environ["HOME"] = home
os.environ["BENBEN_CONFIG"] = os.path.join(home, "config.json")
# 模块级常量在 import 时就算好了（SESSION_DIR 等），测试里改 HOME 没用，
# 直接改模块属性。
agent.SESSION_DIR = os.path.join(home, ".benben-agent")
agent.SESSIONS_DIR = os.path.join(agent.SESSION_DIR, "sessions")
agent.WORKSPACES_FILE = os.path.join(agent.SESSION_DIR, "workspaces.json")
with open(os.environ["BENBEN_CONFIG"], "w", encoding="utf-8") as handle:
    json.dump({"defaults": {"max_retries": 0}}, handle)

ws_a = os.path.join(home, "project-a")
ws_b = os.path.join(home, "project-b")
for path in (ws_a, ws_b):
    os.makedirs(path, exist_ok=True)


def make_session(workspace: str, uuid: str, sequence: int, date: str = "20260101") -> str:
    """Write a transcript into the per-workspace directory the runtime uses."""
    real = os.path.realpath(workspace)
    directory = os.path.join(agent.SESSIONS_DIR, agent._workspace_dir_name(real))
    os.makedirs(directory, exist_ok=True)
    records = [
        {"_type": "meta", "version": 1, "uuid": uuid, "sequence": 1,
         "created": "2026-01-01T00:00:00", "model": "m", "workspace": real},
        {"role": "user", "content": "hi", "_ts": "t"},
        {"role": "assistant", "content": "hello", "_ts": "t"},
    ]
    path = os.path.join(directory, f"{sequence:03d}-{date}-{uuid}.jsonl")
    with open(path, "w", encoding="utf-8") as handle:
        for record in records:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    return path


# A 的会话更早（sequence 1），B 的更新（sequence 2）。全局最新是 B。
make_session(ws_a, "aaaa0001", 1, "20260101")
make_session(ws_b, "bbbb0002", 2, "20260102")

print("== latest_session_uuid ==")
check("unscoped still returns the global newest (other callers unaffected)",
      agent.latest_session_uuid() == "bbbb0002", agent.latest_session_uuid())
check("scoped to A returns A's session", agent.latest_session_uuid(ws_a) == "aaaa0001",
      agent.latest_session_uuid(ws_a))
check("scoped to B returns B's session", agent.latest_session_uuid(ws_b) == "bbbb0002",
      agent.latest_session_uuid(ws_b))
check("scope tolerates a trailing slash / unexpanded path",
      agent.latest_session_uuid(ws_a + "/") == "aaaa0001")
check("scoped to a workspace without sessions returns None",
      agent.latest_session_uuid(os.path.join(home, "nowhere")) is None)
check("scoped to an empty string behaves like unscoped",
      agent.latest_session_uuid("") == "bbbb0002", agent.latest_session_uuid(""))

print("== CLI: 裸 -c ==")


def run_cli(cwd: str, *extra: str, stdin: str = "/exit\n") -> subprocess.CompletedProcess:
    env = dict(os.environ, HOME=home, BENBEN_CONFIG=os.environ["BENBEN_CONFIG"])
    return subprocess.run(
        [sys.executable, str(AGENT), "--no-env", "--base-url", "http://127.0.0.1:1/v1",
         "--api-key", "k", "-m", "m", "--yes", *extra],
        cwd=cwd, input=stdin, text=True, encoding="utf-8", errors="replace",
        capture_output=True, env=env, timeout=60,
    )


# 在 A 目录下裸 -c：必须恢复 A 的会话，不能是 B 的、不能切工作空间。
run = run_cli(ws_a, "-c")
check("bare -c in A resumes A's session", "aaaa0001" in run.stdout + run.stderr or "最近 1 轮" in run.stdout,
      (run.stdout + run.stderr)[-500:])
check("bare -c in A does not mention B's session", "bbbb0002" not in run.stdout + run.stderr,
      (run.stdout + run.stderr)[-500:])
check("bare -c in A does not switch the workspace", "switched workspace" not in run.stdout + run.stderr,
      (run.stdout + run.stderr)[-500:])

# 在没有会话的目录下裸 -c：提示本工作区没有会话，不碰别的项目。
ws_c = os.path.join(home, "project-c")
os.makedirs(ws_c, exist_ok=True)
run = run_cli(ws_c, "-c")
check("bare -c in an empty workspace says so, naming the workspace",
      "no saved sessions in project-c" in run.stderr, run.stderr[-500:])
check("bare -c in an empty workspace does not resume B", "bbbb0002" not in run.stdout + run.stderr,
      (run.stdout + run.stderr)[-500:])
check("bare -c in an empty workspace does not switch", "switched workspace" not in run.stdout + run.stderr,
      (run.stdout + run.stderr)[-500:])

print("== CLI: -c <uuid> 仍可跨工作区 ==")
run = run_cli(ws_a, "-c", "bbbb0002")
check("an explicit uuid from another workspace resumes it",
      "bbbb0002" in run.stdout + run.stderr or "最近 1 轮" in run.stdout,
      (run.stdout + run.stderr)[-500:])
check("an explicit cross-workspace uuid switches the workspace",
      "project-b" in run.stdout + run.stderr, (run.stdout + run.stderr)[-500:])

print()
if failures:
    print(f"FAILURES: {len(failures)}: " + "; ".join(failures))
    raise SystemExit(1)
print("all resume-scope checks passed")
