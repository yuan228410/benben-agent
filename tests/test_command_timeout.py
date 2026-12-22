import importlib.util
import os
import tempfile
import time
from pathlib import Path

spec = importlib.util.spec_from_file_location(
    "agent", str(Path(__file__).resolve().parents[1] / "benben-agent.py")
)
agent = importlib.util.module_from_spec(spec)
spec.loader.exec_module(agent)

failures = []


def check(name, cond, detail=""):
    if cond:
        print(f"ok   {name}")
    else:
        failures.append(name)
        print(f"FAIL {name} {detail}")


schema = next(
    item for item in agent.TOOL_SCHEMAS
    if item["function"]["name"] == "run_command"
)
check(
    "timeout required",
    "timeout_seconds" in schema["function"]["parameters"]["required"],
    schema,
)
check(
    "timeout description",
    "estimate from the actual task"
    in schema["function"]["parameters"]["properties"]["timeout_seconds"]["description"],
    schema["function"]["parameters"]["properties"]["timeout_seconds"],
)
check(
    "foreground rule lives in the tool description",
    "tail -f" in schema["function"]["description"],
)
check(
    "timeout behavior lives in the tool description",
    "report elapsed time and next step"
    in schema["function"]["parameters"]["properties"]["timeout_seconds"]["description"],
)
check(
    "command guidance is injected when the shell is on",
    "installed project tools" in agent.build_system_prompt(
        tempfile.mkdtemp(prefix="timeout-prompt-"), {}, None, "web"
    ),
)
check(
    "command guidance is dropped when the shell is off",
    "installed project tools"
    not in agent.build_system_prompt(
        tempfile.mkdtemp(prefix="timeout-prompt-"),
        {},
        None,
        "web",
        shell_enabled=False,
    ),
)
check(
    "timeout result guidance",
    "partial output is included below"
    in Path(agent.__file__).read_text(encoding="utf-8"),
)

workspace_dir = tempfile.mkdtemp(prefix="command-timeout-")
workspace = agent.Workspace(workspace_dir)
started = time.monotonic()
result = workspace.run_command("echo before-timeout; sleep 30", timeout_seconds=1)
elapsed = time.monotonic() - started
check("run_command timed out quickly", elapsed < 8, elapsed)
check("timeout note", "[timeout]" in result and "timed out after 1s" in result, result)
check("partial output kept", "before-timeout" in result, result)

if os.name != "nt":
    pid_path = os.path.join(workspace_dir, "child.pid")
    script = (
        "sleep 30 & "
        f"echo $! > {pid_path}; "
        "wait"
    )
    rc, stdout, stderr, truncated, timed_out, cancelled = agent._capture_process(
        ["bash", "-c", script],
        workspace_dir,
        1,
    )
    check("capture timed_out", timed_out is True, (rc, stdout, stderr, truncated, timed_out))
    check("capture not cancelled", cancelled is False, (rc, timed_out, cancelled))
    check("child pid file", os.path.exists(pid_path), (stdout, stderr))
    if os.path.exists(pid_path):
        child_pid = int(open(pid_path, encoding="utf-8").read().strip())
        alive = True
        for _ in range(20):
            try:
                os.kill(child_pid, 0)
            except ProcessLookupError:
                alive = False
                break
            except PermissionError:
                break
            time.sleep(0.1)
        check("child process killed", alive is False, child_pid)

    # shell 先退、孙进程还在同一进程组里：以前 _kill_process_tree 第一句
    # `if process.poll() is not None: return` 直接返回，os.killpg 永远不执行
    # → 超时/停止后这个组就稳定泄漏。去掉早退后要能清掉。
    orphan_pid_path = os.path.join(workspace_dir, "orphan.pid")
    shell = agent.subprocess.Popen(
        ["bash", "-c", f"sleep 30 & echo $! > {orphan_pid_path}; echo started"],
        start_new_session=True,
        stdout=agent.subprocess.PIPE,
        stderr=agent.subprocess.STDOUT,
        text=True,
    )
    shell.stdout.readline()  # 等 "started"
    for _ in range(100):
        if shell.poll() is not None:
            break
        time.sleep(0.05)
    check("shell exited early", shell.poll() is not None, shell.poll())
    orphan = int(open(orphan_pid_path, encoding="utf-8").read().strip())
    agent._kill_process_tree(shell)
    alive = True
    for _ in range(20):
        try:
            os.kill(orphan, 0)
        except ProcessLookupError:
            alive = False
            break
        except PermissionError:
            break
        time.sleep(0.1)
    check("orphan grandchild killed after shell exited", alive is False, orphan)
    check("_process_group_alive false after kill",
          agent._process_group_alive(shell.pid) is False, shell.pid)

# ---------- cancel_event kills a running command ----------
import threading

sleeper = Path(workspace_dir) / "cancel_sleeper.py"
sleeper.write_text(
    "import time\nprint('started', flush=True)\ntime.sleep(20)\nprint('FINISHED')\n",
    encoding="utf-8",
)
cancel_ws = agent.Workspace(workspace_dir)
cancel_ws.prompt_mode = "web"
cancel_event = threading.Event()
cancel_ws.cancel_event = cancel_event


def press_stop() -> None:
    time.sleep(0.6)
    cancel_event.set()


threading.Thread(target=press_stop, daemon=True).start()
started_at = time.monotonic()
cancelled_out = cancel_ws.run_command(
    f'"{agent.sys.executable}" "{sleeper}"',
    timeout_seconds=60,
)
cancel_elapsed = time.monotonic() - started_at
check(
    "cancel returns quickly",
    cancel_elapsed < 5,
    cancel_elapsed,
)
check(
    "cancel note shown",
    "[cancelled]" in cancelled_out,
    cancelled_out,
)
check(
    "cancel killed the command",
    "FINISHED" not in cancelled_out,
    cancelled_out,
)
check(
    "cancel keeps partial output",
    "started" in cancelled_out,
    cancelled_out,
)

print()
print("FAILURES:", failures if failures else "none")
if failures:
    raise SystemExit(1)
