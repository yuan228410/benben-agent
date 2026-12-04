"""基于历史会话分析出的内置工具修补：只读判定认 cd、参数别名、job_output 阻塞等待。

每条规则都来自 ~/.benben-agent/sessions 的真实调用统计（见各段注释），
测试既覆盖"修好了的情况"，也覆盖"原本就危险的情况仍然被拒"。
"""
from __future__ import annotations

import importlib.util
import os
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
AGENT = ROOT / "benben-agent.py"
failures = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else f" {detail}"))
    if not cond:
        failures.append(name)


spec = importlib.util.spec_from_file_location("agent_tools_mod", AGENT)
mod = importlib.util.module_from_spec(spec)
sys.argv = ["benben-agent.py"]
spec.loader.exec_module(mod)

shell = mod.detect_shell_state().current
base = tempfile.mkdtemp(prefix="benben-tools-")
try:
    with open(os.path.join(base, "a.txt"), "w", encoding="utf-8") as handle:
        handle.write("hello\n")

    # ------------------------------------------------------------------
    # 1. 只读判定：`cd <dir> && <readonly>` 现在算只读
    #    历史：2817 条 run_command 里 94% 以 `cd <workspace> &&` 开头，
    #    改前全部被判为写操作（confirm 模式弹审批，只读模式直接拒）。
    # ------------------------------------------------------------------
    print("== read-only judgement with cd ==")
    read_only_cases = [
        "cd /home/x && ls -la",
        "cd /home/x && grep -n foo bar.py | head -5",
        "cd /home/x && sed -n '1,10p' a.py",
        "cd ~/proj && ls",
        "cd /a && cd /b && ls",
        "cd",
        "cd -L /x && ls",
        "pushd /x && ls && popd",
        "dirs",
        "cd -- /x && ls",
    ]
    write_cases = [
        "cd /home/x && python3 tests/run_all.py",
        "cd /home/x && cat f.txt > out.txt",
        "cd /home/x && rm -rf build",
        "cd $(pwd) && ls",
        "cd `pwd` && ls",
        "cd /x && ls & rm -rf /",
        "cd -foo && ls",
        "cd /x; rm -rf y",
        "cd /x && touch y",
    ]
    # 有些命令在两种 shell 里语义不同，判定自然也不同：
    # 反引号在 POSIX 是命令替换（危险），在 PowerShell 是转义（无害）；
    # `cd -foo` 两边都是非法参数，只是保守程度不同。
    # 这些按各 shell 自己的语义断言，不屏蔽。
    platform_verdict = {
        "cd `pwd` && ls": shell.kind == "powershell",
        "cd -foo && ls": shell.kind == "powershell",
    }
    for command in read_only_cases:
        got = mod.is_read_only_command(command, shell.kind, shell_name=shell.name)
        check(f"read-only: {command}", got is True)
    for command in write_cases:
        expected = platform_verdict.get(command, False)
        got = mod.is_read_only_command(command, shell.kind, shell_name=shell.name)
        check(f"read-only verdict: {command}", got is expected, got)

    # confirm 模式下不再弹窗
    prompts: list[tuple[str, str]] = []
    ws_confirm = mod.Workspace(base, allow_shell=True, confirm=True)
    ws_confirm.approval_handler = lambda action, detail: (prompts.append((action, detail)), True)[1]
    ws_confirm.dispatch("run_command", {"command": "cd /tmp && ls", "timeout_seconds": 5})
    check("confirm: 'cd /tmp && ls' does not prompt", prompts == [], prompts)
    prompts.clear()
    marker = os.path.join(base, "written.txt")
    ws_confirm.dispatch(
        "run_command", {"command": f"cd {base!r} && touch written.txt", "timeout_seconds": 5}
    )
    check("confirm: 'cd X && touch' still prompts",
          [p[0] for p in prompts] == ["run_command"], prompts)

    # 只读模式是工具级禁用 run_command（既有设计），和只读判定无关；这里只确认它仍被拒
    ws_ro = mod.Workspace(base, allow_shell=True)
    ws_ro.read_only = True
    try:
        ws_ro.dispatch("run_command", {"command": "cd /tmp && ls", "timeout_seconds": 5})
        check("read-only mode: run_command stays disabled", False)
    except mod.ToolError as exc:
        check("read-only mode: run_command stays disabled", "disabled" in str(exc), str(exc))

    # ------------------------------------------------------------------
    # 2. 参数/工具名别名
    #    历史：run_command 收到 timeout 9 次、cmd 4 次、timeout_ms 1 次，
    #    read_command 8 次，每次都是 unknown tool / unexpected keyword。
    # ------------------------------------------------------------------
    print("\n== tool/argument aliases ==")
    normalize_cases = [
        ("run_command", {"cmd": "ls", "timeout_seconds": 30},
         ("run_command", {"command": "ls", "timeout_seconds": 30})),
        ("run_command", {"command": "ls", "timeout": 30},
         ("run_command", {"command": "ls", "timeout_seconds": 30})),
        ("run_command", {"command": "ls", "timeout_ms": 30000},
         ("run_command", {"command": "ls", "timeout_seconds": 30})),
        ("run_command", {"command": "ls", "timeout": 30, "timeout_seconds": 60},
         ("run_command", {"command": "ls", "timeout_seconds": 60})),
        ("run_command", {"command": "ls", "timeout_ms": 5000, "timeout_seconds": 60},
         ("run_command", {"command": "ls", "timeout_seconds": 60})),
        ("read_file", {"file": "a.txt"}, ("read_file", {"path": "a.txt"})),
        ("write_file", {"path": "x", "text": "T"}, ("write_file", {"path": "x", "content": "T"})),
        ("search", {"query": "hello", "dir": "."}, ("search", {"pattern": "hello", "path": "."})),
        ("glob", {"pattern": "*.txt", "directory": "."}, ("glob", {"pattern": "*.txt", "path": "."})),
        ("read_command", {"command": "ls", "timeout_seconds": 5},
         ("run_command", {"command": "ls", "timeout_seconds": 5})),
        ("unknown_tool", {"x": 1}, ("unknown_tool", {"x": 1})),
        ("run_command", "notadict", ("run_command", "notadict")),
        # 正确拼写的参数不动
        ("read_file", {"path": "a.txt", "limit": 5}, ("read_file", {"path": "a.txt", "limit": 5})),
    ]
    for name, args, expected in normalize_cases:
        got = mod._normalize_tool_call(name, args)
        check(f"normalize {name} {args}", got == expected, got)

    ws = mod.Workspace(base, allow_shell=True, confirm=False)
    out = ws.dispatch("run_command", {"command": "echo aliased", "timeout": 5})
    check("dispatch: 'timeout' alias executes", "aliased" in out and "exit code: 0" in out, out[:80])
    out = ws.dispatch("run_command", {"cmd": "echo via-cmd", "timeout_seconds": 5})
    check("dispatch: 'cmd' alias executes", "via-cmd" in out, out[:80])
    out = ws.dispatch("read_command", {"command": "echo via-read-command", "timeout_seconds": 5})
    check("dispatch: read_command alias executes", "via-read-command" in out, out[:80])
    check("dispatch: read_file 'file' alias", "hello" in ws.dispatch("read_file", {"file": "a.txt"}))
    # read_command 映射到 run_command 后，只读模式仍然拒绝
    try:
        ws_ro.dispatch("read_command", {"command": "ls"})
        check("read_command rejected in read-only mode", False)
    except mod.ToolError as exc:
        check("read_command rejected in read-only mode", "run_command" in str(exc), str(exc))
    # plan guard 下别名与原名行为一致（只读放行、写操作拦截）
    ws_plan = mod.Workspace(base, allow_shell=True)
    ws_plan.plan_mode = True
    ws_plan.plan_guard = "deny"
    try:
        ws_plan.dispatch("read_command", {"command": "touch nope", "timeout_seconds": 5})
        check("read_command blocked by plan guard like run_command", False)
    except mod.ToolError as exc:
        check("read_command blocked by plan guard like run_command", "plan guard" in str(exc), str(exc))
    out = ws_plan.dispatch("read_command", {"command": "echo fine", "timeout_seconds": 5})
    check("read_command read-only command passes plan guard", "exit code: 0" in out, out[:60])
    # 未知工具仍然报错
    try:
        ws.dispatch("no_such_tool", {})
        check("unknown tool still errors", False)
    except mod.ToolError as exc:
        check("unknown tool still errors", "unknown tool" in str(exc), str(exc))

    # run_command 描述明确说了不要 cd
    schema = next(t for t in mod.tool_schemas(ws) if t["function"]["name"] == "run_command")
    check("run_command description discourages cd prefix",
          "do not prefix it with cd" in schema["function"]["description"],
          schema["function"]["description"])

    # ------------------------------------------------------------------
    # 3. job_output(wait_seconds)
    #    历史：24 次 job_output 里 14 次拿到 running，每次都是一轮模型调用。
    # ------------------------------------------------------------------
    print("\n== job_output wait_seconds ==")
    job = ws.run_command("sleep 1.2; echo done-marker", timeout_seconds=10, background=True).split()[1]
    started = time.perf_counter()
    out = ws.job_output(id=job, wait_seconds=10)
    elapsed = time.perf_counter() - started
    check("waits for a short job and returns its output",
          "exited" in out.splitlines()[0] and "done-marker" in out, out[:120])
    check("wait lasted about the job's runtime (1.2s)", 1.1 <= elapsed < 3.0, f"{elapsed:.2f}s")

    job2 = ws.run_command("sleep 3; echo later", timeout_seconds=10, background=True).split()[1]
    started = time.perf_counter()
    out = ws.job_output(id=job2, wait_seconds=0.5)
    elapsed = time.perf_counter() - started
    check("returns 'running' after wait_seconds elapses",
          "running" in out.splitlines()[0] and 0.45 <= elapsed < 1.5, f"{elapsed:.2f}s {out.splitlines()[0]}")

    cancel = threading.Event()
    cancel.set()
    ws.cancel_event = cancel
    started = time.perf_counter()
    out = ws.job_output(id=job2, wait_seconds=30)
    elapsed = time.perf_counter() - started
    ws.cancel_event = None
    check("cancel_event interrupts the wait", elapsed < 0.5, f"{elapsed:.2f}s")

    started = time.perf_counter()
    out = ws.job_output(id=job, wait_seconds=60)
    elapsed = time.perf_counter() - started
    check("finished job returns immediately even with wait_seconds", elapsed < 0.1, f"{elapsed:.2f}s")

    out = ws.job_output(id=job, wait_seconds="abc")
    check("non-numeric wait_seconds is ignored", "exited" in out.splitlines()[0], out[:80])
    out = ws.job_output(id=job, wait_seconds=-5)
    check("negative wait_seconds is ignored", "exited" in out.splitlines()[0], out[:80])
    out = ws.job_output(id=job2, wait_seconds=10_000)
    check("wait_seconds capped at JOB_OUTPUT_MAX_WAIT (job finishes first anyway)",
          "later" in out or "running" in out, out[:80])
    ws.background_jobs.stop_all()
    job_schema = next(t for t in mod.TOOL_SCHEMAS if t["function"]["name"] == "job_output")
    check("job_output schema exposes wait_seconds",
          "wait_seconds" in job_schema["function"]["parameters"]["properties"])
    check("job_output description mentions wait_seconds",
          "wait_seconds" in job_schema["function"]["description"])
finally:
    shutil.rmtree(base, ignore_errors=True)

print()
if failures:
    print("FAILURES:", ", ".join(failures))
    sys.exit(1)
print("all tool-fix checks passed")
