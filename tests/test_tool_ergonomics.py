"""工具在真实会话里暴露出来的几类失败，不能悄悄回来。

数据来自 ~/.benben-agent/sessions 里 027 那轮（5 个用户回合、304 次工具
调用），几个反复出现的模式：

1. `search`/`glob` 的 `path` 传文件名会被直接拒（"not a directory"），而
   这恰恰是想只搜一个文件时的自然写法。
2. `search` 收 Python 正则，模型却写 grep 的 `a\\|b`，于是静默返回
   "(no matches)"，模型会以为代码不存在——比报错更糟。
3. 86% 的 `run_command` 以 `cd <workspace> &&` 开头，纯属浪费 token。
4. `edit_file` 只回一句 "old_string not found"，模型只能重读文件盲试。
"""
import importlib.util
import os
import sys
import tempfile
import time
from pathlib import Path

AGENT_SCRIPT = Path(__file__).resolve().parents[1] / "benben-agent.py"
spec = importlib.util.spec_from_file_location("agent_tool_ergonomics", AGENT_SCRIPT)
agent = importlib.util.module_from_spec(spec)
sys.argv = ["benben-agent.py"]
spec.loader.exec_module(agent)

failures = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else f" {detail}"))
    if not cond:
        failures.append(name)


root = tempfile.mkdtemp(prefix="tool-ergonomics-")
workspace = agent.Workspace(root)

one = os.path.join(root, "one.py")
Path(one).write_text("def alpha():\n    return 1\n\ndef beta():\n    return 2\n",
                     encoding="utf-8")
Path(root, "other.py").write_text("def gamma():\n    return 3\n", encoding="utf-8")
Path(root, "notes.md").write_text("# Title\n", encoding="utf-8")

# ---------- 1. search / glob 接受单个文件 ----------
result = workspace.search(pattern="def al", path="one.py")
check("search: single file is accepted", "one.py:1:" in result, result)
check("search: single file does not leak other files", "gamma" not in result, result)

result = workspace.search(pattern="def ", path="one.py", output="lines")
check("search: lines mode on a single file", result.strip() == "one.py:1\none.py:4", result)

result = workspace.search(pattern="def ", path="notes.md")
check("search: file without matches says so", "(no matches)" in result, result)

result = workspace.glob(pattern="one.py", path="one.py")
check("glob: single file matches itself", "one.py" in result, result)

result = workspace.glob(pattern="*.md", path="one.py")
check("glob: single file that does not match says so", "(no matches)" in result, result)

try:
    workspace.search(pattern="x", path="does-not-exist")
    check("search: missing path still errors", False, "no error")
except agent.ToolError as exc:
    check("search: missing path error names the tool", "search" in str(exc), str(exc))

# ---------- 2. grep 方言不再静默漏搜 ----------
translated = agent._translate_bre_pattern
check("bre: a\\|b becomes a|b", translated(r"a\|b") == "a|b")
check("bre: a\\+b becomes a+b", translated(r"a\+b") == "a+b")
check("bre: plain regex untouched", translated("a|b") == "a|b")
check("bre: escape of a backslash is preserved", translated(r"\\|") == r"\\|")
check("bre: \\d+ is left alone", translated(r"\d+") == r"\d+")

result = workspace.search(pattern=r"def alpha\|def beta", path="one.py")
check("search: grep alternation now matches", "alpha" in result and "beta" in result, result)
check("search: grep alternation is called out", "[note]" in result, result)

result = workspace.search(pattern=r"zzznope\|qqq", path="one.py")
check("search: translated miss still reports no matches", "(no matches)" in result, result)
check("search: translated miss keeps the note", "[note]" in result, result)

result = workspace.search(pattern="def zzznope", path="one.py")
check("search: plain miss has no note", "[note]" not in result and "(no matches)" in result, result)

# ---------- 3. 冗余 cd 前缀 ----------
strip = agent._strip_workspace_cd
check("cd: exact workspace prefix dropped", strip(f"cd {root} && echo hi", root) == "echo hi")
check("cd: quoted path dropped", strip(f"cd '{root}' && echo hi", root) == "echo hi")
check("cd: no spaces around && dropped", strip(f"cd {root}&&echo hi", root) == "echo hi")
check("cd: other directory is preserved", strip("cd /tmp && echo hi", root) == "cd /tmp && echo hi")
check("cd: subdirectory is preserved", strip(f"cd {root}/sub && echo hi", root) == f"cd {root}/sub && echo hi")
check("cd: command without cd untouched", strip("echo hi", root) == "echo hi")
check("cd: trailing empty command keeps the original", strip(f"cd {root} && ", root) == f"cd {root} && ")
check("cd: semicolon form is not touched", strip(f"cd {root}; echo hi", root) == f"cd {root}; echo hi")
# Windows shells are case-insensitive, so `CD` has to be recognized too.
check("cd: uppercase CD is dropped", strip(f"CD {root} && echo hi", root) == "echo hi")
check("cd: mixed case Cd is dropped", strip(f"Cd {root} && echo hi", root) == "echo hi")
check("cd: leading whitespace is tolerated", strip(f"  cd {root} && echo hi", root) == "echo hi")
check("cd: trailing slash still matches", strip(f"cd {root}/ && echo hi", root) == "echo hi")
check("cd: parent directory preserved", strip("cd .. && echo hi", root) == "cd .. && echo hi")
check("cd: ~ preserved (not expanded here)", strip("cd ~ && echo hi", root) == "cd ~ && echo hi")
check("cd: shell variable preserved", strip("cd $HOME && echo hi", root) == "cd $HOME && echo hi")
check("cd: cd - preserved", strip("cd - && echo hi", root) == "cd - && echo hi")
check("cd: cda is not cd", strip("cda /x && echo hi", root) == "cda /x && echo hi")
check("cd: only a leading cd counts", strip("echo cd /x && e", root) == "echo cd /x && e")
check("cd: second cd left alone", strip(f"cd {root} && cd /tmp && pwd", root) == "cd /tmp && pwd")

executed = workspace.run_command(f"cd {root} && echo workspace-cd-ok", timeout_seconds=30)
check("cd: stripped command still runs", "workspace-cd-ok" in executed, executed)
check("cd: stripping is reported", "dropped a redundant" in executed, executed)

other = workspace.run_command("cd /tmp && pwd", timeout_seconds=30)
check("cd: a real cd is not reported as stripped", "dropped a redundant" not in other, other)

# ---------- 4. edit_file 失败时给出线索 ----------
try:
    workspace.edit_file(one, "def gama():\n    return 3", "x")
    check("edit: missing snippet raises", False, "no error")
except agent.ToolError as exc:
    message = str(exc)
    check("edit: missing snippet names candidate lines", "closest lines" in message, message)
    check("edit: candidate includes the near match", "def alpha" in message or "def beta" in message, message)

try:
    workspace.edit_file(one, "zzzzzzzzzzzzzzzz", "x")
    check("edit: unrelated snippet raises", False, "no error")
except agent.ToolError as exc:
    check("edit: unrelated snippet has no bogus hint", "closest lines" not in str(exc), str(exc))

try:
    workspace.edit_file(one, "return", "yield")
    check("edit: ambiguous snippet raises", False, "no error")
except agent.ToolError as exc:
    message = str(exc)
    check("edit: ambiguous snippet lists line numbers", "around line" in message, message)
    check("edit: ambiguous snippet keeps the count", "2 times" in message, message)

# 大文件不能让一次失败的 edit 变成秒级卡顿（SequenceMatcher 逐行跑要 1.5-2.3s）
large = os.path.join(root, "large.py")
Path(large).write_text(
    "".join(f"def func_{i}():\n    return {i}\n" for i in range(10000)),
    encoding="utf-8",
)
started = time.monotonic()
try:
    workspace.edit_file(large, "def func_5000():\n    return 9999", "x")
except agent.ToolError as exc:
    hint = str(exc)
elapsed = time.monotonic() - started
check("edit: large file hint finds the near line", "closest lines" in hint, hint)
check("edit: large file hint stays fast", elapsed < 1.0, f"{elapsed:.3f}s")

# 正常编辑不受影响
ok = workspace.edit_file(one, "def beta():\n    return 2", "def beta():\n    return 22")
check("edit: normal edit still works", "1 replacement" in ok, ok)

# ---------- 5. 提示词把专用工具放在前面 ----------
prompt = agent.build_system_prompt(root, {}, workspace.shell_state, "web")
check(
    "prompt: read tools are preferred over grep",
    "不要用 grep/sed/cat 代替" in prompt,
)
check(
    "prompt: search dialect is spelled out",
    "不要写 grep 的" in prompt,
)
check(
    "prompt: search accepts a single file",
    "path` 能直接写某个文件" in prompt,
)

schema = {
    tool["function"]["name"]: tool["function"]
    for tool in agent.tool_schemas(workspace)
}
check(
    "schema: search says a file path is allowed",
    "single file" in schema["search"]["description"]
    and "File or directory" in schema["search"]["parameters"]["properties"]["path"]["description"],
    schema["search"]["parameters"]["properties"]["path"]["description"],
)
check(
    "schema: search warns about the grep dialect",
    "a\\|b" in schema["search"]["description"],
    schema["search"]["description"],
)
check(
    "schema: glob says a file path is allowed",
    "single file" in schema["glob"]["parameters"]["properties"]["path"]["description"],
    schema["glob"]["parameters"]["properties"]["path"]["description"],
)

print()
if failures:
    print("FAILURES:", ", ".join(failures))
    raise SystemExit(1)
print("all tool ergonomics checks passed")
