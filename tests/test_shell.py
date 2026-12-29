from pathlib import Path
import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile

AGENT = str(Path(__file__).resolve().parents[1] / "benben-agent.py")
spec = importlib.util.spec_from_file_location("agent", AGENT)
agent = importlib.util.module_from_spec(spec)
spec.loader.exec_module(agent)

failures = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else f" {detail}"))
    if not cond:
        failures.append(name)


def make_executable(path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write("#!/bin/sh\nexit 0\n")
    os.chmod(path, 0o755)
    return path


def make_script(path, body):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(body)
    os.chmod(path, 0o755)
    return path


def which_from(mapping):
    return lambda name: mapping.get(name)


root = tempfile.mkdtemp(prefix="shell-test-")
win = os.path.join(root, "win")
pwsh = make_executable(os.path.join(win, "pwsh.exe"))
powershell = make_executable(os.path.join(win, "powershell.exe"))
cmd = make_executable(os.path.join(win, "cmd.exe"))
git = make_executable(os.path.join(win, "Git", "cmd", "git.exe"))
git_bash = make_executable(os.path.join(win, "Git", "bin", "bash.exe"))
wsl_bash = make_executable(os.path.join(win, "System32", "bash.exe"))
win_env = {
    "SystemRoot": win,
    "COMSPEC": cmd,
    "ProgramFiles": win,
    "LOCALAPPDATA": win,
}
win_map = {
    "pwsh": pwsh,
    "powershell": powershell,
    "cmd": cmd,
    "git": git,
}

# ---------- Windows order ----------
state = agent.detect_shell_state(
    "auto", platform_name="win32", which=which_from(win_map), environ=win_env
)
check("windows pwsh first", state.current.name == "pwsh", state.describe())
check(
    "windows order",
    [item.name for item in state.available] == ["pwsh", "powershell", "git-bash", "cmd"],
    state.describe(),
)

win_map.pop("pwsh")
state = agent.detect_shell_state(
    "auto", platform_name="win32", which=which_from(win_map), environ=win_env
)
check("windows powershell second", state.current.name == "powershell", state.describe())

win_map.pop("powershell")
state = agent.detect_shell_state(
    "auto", platform_name="win32", which=which_from(win_map), environ=win_env
)
check("windows git bash third", state.current.name == "git-bash", state.describe())

win_map.pop("git")
os.unlink(git_bash)
state = agent.detect_shell_state(
    "auto", platform_name="win32", which=which_from(win_map), environ=win_env
)
check("windows cmd last", state.current.name == "cmd", state.describe())
check("wsl bash ignored", "bash" not in [item.name for item in state.available], state.describe())

try:
    agent.select_shell("bash", platform_name="win32", which=which_from(win_map), environ=win_env)
    check("windows bash does not fall back to wsl", False)
except agent.ShellError:
    check("windows bash does not fall back to wsl", True)

# bash 是 Windows 上的 git-bash 别名：能解析出来，但名字要如实报出来
win2 = os.path.join(root, "win2")
os.makedirs(os.path.join(win2, "Git", "bin"), exist_ok=True)
g2 = make_executable(os.path.join(win2, "Git", "cmd", "git.exe"))
gb2 = make_executable(os.path.join(win2, "Git", "bin", "bash.exe"))
win2_map = {"git": g2, "pwsh": make_executable(os.path.join(win2, "pwsh.exe"))}
win2_env = {"SystemRoot": win2, "ProgramFiles": win2, "LOCALAPPDATA": win2}
alias_shell, _ = agent.select_shell(
    "bash", platform_name="win32", which=which_from(win2_map), environ=win2_env
)
check("windows bash 解析成 git-bash", alias_shell.name == "git-bash", alias_shell.describe())
try:
    agent.select_shell("zsx", platform_name="win32", which=which_from(win2_map), environ=win2_env)
    check("unknown shell 报错", False)
except agent.ShellError as exc:
    check("unknown shell 报错里提 bash 别名", "`bash` means Git Bash" in str(exc), str(exc))

try:
    agent.select_shell(
        "git-bash", platform_name="win32", which=which_from(win_map), environ=win_env
    )
    check("missing git bash raises", False)
except agent.ShellError:
    check("missing git bash raises", True)

# ---------- POSIX order ----------
posix_root = os.path.join(root, "posix")
bash = make_executable(os.path.join(posix_root, "bash"))
zsh = make_executable(os.path.join(posix_root, "zsh"))
sh = make_executable(os.path.join(posix_root, "sh"))
fish = make_executable(os.path.join(posix_root, "fish"))
posix_map = {"bash": bash, "zsh": zsh, "sh": sh, "fish": fish}

state = agent.detect_shell_state(
    "auto",
    platform_name="linux",
    which=which_from(posix_map),
    environ={"SHELL": zsh},
)
check("shell env wins on linux", state.current.name == "zsh", state.describe())
check("shell env marked", state.available[0].source == "SHELL", state.available[0].source)

state = agent.detect_shell_state(
    "auto", platform_name="linux", which=which_from(posix_map), environ={}
)
check("linux fallback bash", state.current.name == "bash", state.describe())

state = agent.detect_shell_state(
    "auto", platform_name="darwin", which=which_from(posix_map), environ={}
)
check("macos fallback zsh", state.current.name == "zsh", state.describe())

state = agent.detect_shell_state(
    "auto",
    platform_name="linux",
    which=which_from(posix_map),
    environ={"SHELL": fish},
)
check("fish not auto", state.current.name == "bash", state.describe())

state = agent.detect_shell_state(
    "auto",
    platform_name="darwin",
    which=which_from(posix_map),
    environ={"SHELL": bash},
)
check("shell env beats macos zsh", state.current.name == "bash", state.describe())

state = agent.detect_shell_state(
    "auto",
    platform_name="linux",
    which=which_from(posix_map),
    environ={"SHELL": sh},
)
check("shell env sh", state.current.name == "sh", state.describe())

try:
    agent.select_shell(
        "nope", platform_name="linux", which=which_from(posix_map), environ={}
    )
    check("unknown shell raises", False)
except agent.ShellError:
    check("unknown shell raises", True)

selected, _available = agent.select_shell(
    "zsh", platform_name="linux", which=which_from(posix_map), environ={}
)
check("explicit zsh", selected.name == "zsh" and selected.path == zsh)
selected, _available = agent.select_shell(
    zsh, platform_name="linux", which=which_from(posix_map), environ={}
)
check("explicit path", selected.name == "zsh")

# ---------- argv and encoding ----------
posix_info = agent.ShellInfo(sh, "sh", "posix")
check("posix argv", posix_info.command_argv("echo hi") == [sh, "-c", "echo hi"])
powershell_info = agent.ShellInfo(pwsh, "pwsh", "powershell")
argv = powershell_info.command_argv("Get-Date")
check("powershell argv", argv[1:5] == ["-NoLogo", "-NoProfile", "-NonInteractive", "-Command"], argv)
check("powershell utf8 prefix", "[Console]::OutputEncoding" in argv[-1], argv[-1])


def _ps_body(command: str) -> str:
    """The part of the -Command script after the UTF-8 encoding prefix."""
    text = powershell_info.command_argv(command)[-1]
    return text.split("$OutputEncoding=[Text.Encoding]::UTF8;", 1)[1]


# 老行为是「只要首字符是引号就加 &」，把 `"hello world"` 这种合法表达式
# 变成了「执行一个叫 hello world 的程序」，报错 '&: The term ... is not
# recognized'，再被当成 shell 不匹配去回退 git-bash，真实原因被埋掉。
check("ps bare quoted string is not a program",
      _ps_body('"hello world"') == '"hello world"', _ps_body('"hello world"'))
check("ps bare quoted string on the first line",
      not _ps_body('"hello world"\nWrite-Output next').startswith("& "),
      _ps_body('"hello world"\nWrite-Output next'))
check("ps single quoted string stays an expression",
      not _ps_body("'hello world'").startswith("& "), _ps_body("'hello world'"))
check("ps quoted string comparison stays an expression",
      not _ps_body('"a" -eq "a"').startswith("& "), _ps_body('"a" -eq "a"'))
check("ps unterminated quote is left to PowerShell",
      not _ps_body('"unterminated').startswith("& "), _ps_body('"unterminated'))
# 引号里的可执行文件 + 参数仍需要调用运算符，否则是 ParserError。
check("ps quoted exe path keeps the call operator",
      _ps_body('"C:\\Program Files\\x.exe" "arg"')
      == '& "C:\\Program Files\\x.exe" "arg"',
      _ps_body('"C:\\Program Files\\x.exe" "arg"'))
check("ps quoted exe name keeps the call operator",
      _ps_body('"prog.exe" -v') == '& "prog.exe" -v', _ps_body('"prog.exe" -v'))
check("ps quoted exe alone is still an expression",
      _ps_body('"C:\\tools\\run.exe"') == '"C:\\tools\\run.exe"',
      _ps_body('"C:\\tools\\run.exe"'))
check("ps non quoted command untouched",
      _ps_body("Get-Date") == "Get-Date", _ps_body("Get-Date"))
cmd_info = agent.ShellInfo(cmd, "cmd", "cmd")
cmd_argv = cmd_info.command_argv("dir")
check("cmd argv", cmd_argv[1:4] == ["/d", "/s", "/c"], cmd_argv)
check("cmd utf8 prefix", "chcp 65001>nul" in cmd_argv[-1], cmd_argv[-1])
check("powershell encoding", powershell_info.encoding == "utf-8")
check("cmd encoding", cmd_info.encoding == "utf-8")

check(
    "decode gbk fallback",
    agent.decode_output("中文".encode("gbk"), ["utf-8", "gbk"]) == "中文",
)
check(
    "decode utf8 bom",
    agent.decode_output("\ufeff中文".encode("utf-8"), ["utf-8"]) == "中文",
)
check(
    "decode utf16",
    agent.decode_output("中文".encode("utf-16-le"), ["utf-8", "utf-16-le"]) == "中文",
)
check(
    "decode invalid bytes",
    "\ufffd" in agent.decode_output(b"\xff\xfe\xff", ["utf-8"]),
)

# ---------- read-only and prompt ----------
check("posix read only", agent.is_read_only_command("ls -la"))
check(
    "powershell safe cmdlet read only",
    agent.is_read_only_command("Get-ChildItem", "powershell"),
)
check(
    "powershell destructive cmdlet blocked",
    not agent.is_read_only_command("Remove-Item x", "powershell"),
)
check("cmd never read only", not agent.is_read_only_command("dir", "cmd"))
check("posix multi", agent.is_read_only_command("ls | grep x"))

# ---------- read-only must not be fooled by hidden write channels ----------
# shlex treats \n and \r as whitespace, so a two-line command tokenizes into one
# innocent-looking segment while the shell runs both lines.
check("newline blocks read only", not agent.is_read_only_command("ls\nrm -rf /tmp/x"))
check("carriage return blocks read only", not agent.is_read_only_command("ls\rrm -rf /tmp/x"))
# sed can write or execute from inside its script text, without any -i flag.
check("sed e blocked", not agent.is_read_only_command("sed -n '1e touch /tmp/e' /etc/hostname"))
check("sed w blocked", not agent.is_read_only_command("sed -n 'w /tmp/w' /etc/hostname"))
check("sed s///w blocked", not agent.is_read_only_command("sed 's/a/b/w /tmp/w' f.txt"))
check("sed s///e blocked", not agent.is_read_only_command("sed 's/a/b/e' f.txt"))
check("sed -f blocked", not agent.is_read_only_command("sed -f script.sed f.txt"))
# git -c can point at config keys that make git run a program.
check(
    "git -c core.fsmonitor blocked",
    not agent.is_read_only_command("git -c core.fsmonitor='touch /tmp/g' status"),
)
check(
    "git -c core.pager blocked",
    not agent.is_read_only_command("git -c core.pager='id' log"),
)
check(
    "git -c filter.* blocked",
    not agent.is_read_only_command("git -c filter.x.clean='id' status"),
)
# The same commands in their honest form must stay read-only: over-blocking
# would make the confirmation prompt useless.
check("plain sed print still read only", agent.is_read_only_command("sed -n '1,10p' f.txt"))
check("plain sed substitute still read only", agent.is_read_only_command("sed 's/red/blue/' f.txt"))
check("sed regex address still read only", agent.is_read_only_command("sed -n '/error/p' log.txt"))
check("sed -e still read only", agent.is_read_only_command("sed -e 's/a/b/' f.txt"))
check(
    "git -c harmless key still read only",
    agent.is_read_only_command("git -c core.quotepath=false status"),
)
check(
    "git -c user.name still read only",
    agent.is_read_only_command("git -c user.name=test log --oneline"),
)
check("shell mismatch posix", agent._shell_mismatch("posix", 127, "", "foo: command not found"))
check("shell mismatch posix localized", agent._shell_mismatch("posix", 127, "", "foo: 未找到命令"))
check("shell mismatch real 127", not agent._shell_mismatch("posix", 127, "output", "done"))
check(
    "shell mismatch cmd chinese",
    agent._shell_mismatch("cmd", 1, "", "'foo' 不是内部或外部命令，也不是可运行的程序或批处理文件。"),
)
check(
    "shell mismatch powershell chinese",
    agent._shell_mismatch("powershell", 1, "", "无法将“foo”项识别为 cmdlet、函数、脚本文件或可运行程序的名称。"),
)
# 脚本已经打印出东西了，就说明 PowerShell 正常跑起来了：这条报错是脚本里
# 写错了命令名，不是「选错了 shell」。回退到 git-bash 只会把真错误埋掉。
check(
    "powershell mismatch needs empty stdout",
    not agent._shell_mismatch(
        "powershell", 1, "printed something",
        "&: The term 'hello world' is not recognized as the name of a cmdlet, function, "
        "script file, or operable program.",
    ),
)
check(
    "powershell command not found with no stdout still counts as mismatch",
    agent._shell_mismatch(
        "powershell", 1, "",
        "&: The term 'nope' is not recognized as the name of a cmdlet, function, "
        "script file, or operable program.",
    ),
)

posix_state = agent.ShellState(posix_info, [posix_info])
prompt = agent.build_system_prompt(root, {}, posix_state)
check("prompt startup shell", "Shell snapshot: sh" in prompt)
check("prompt available", "available: sh" in prompt)
check("prompt static note", "Check list_shells for live state" in prompt)
# 启动日期已删除：它记的是进程启动那天的日期，跨天就成了过期锚点，
# 而"用只读时间命令查当前时间"那条规则已经覆盖了这个需求。
check("prompt drops the startup date", "启动日期" not in prompt)
check("prompt posix shell kind", "posix" in prompt.lower())
check("prompt no fabrication", "Separate inference from fact" in prompt)
check("prompt online lookup", "Public reads" in prompt and "trusted sources" in prompt)
check("prompt timeliness", "volatile facts" in prompt and "publication" in prompt)
check("complexity does not force approval", "complex work" in prompt and "complexity alone does not require confirmation" in prompt)
check("prompt progress updates", "brief progress" in prompt and "milestones or blockers" in prompt)
check("prompt self verify", "Test the target behavior" in prompt)
check("prompt interactive mode", "interactive:" in prompt)
one_shot_prompt = agent.build_system_prompt(
    root, {}, posix_state, "one_shot", confirm=False
)
check("prompt one-shot mode", "One-shot:" in one_shot_prompt)
check(
    "prompt one-shot without confirm says no confirmation",
    "no follow-up possible" in one_shot_prompt,
)
check(
    "prompt one-shot with confirm warns about the prompt",
    "no follow-up possible"
    not in agent.build_system_prompt(
        root, {}, posix_state, "one_shot", confirm=True
    ),
)
web_prompt = agent.build_system_prompt(root, {}, posix_state, "web")
check("prompt web has no redundant mode note", "网页对话" not in web_prompt)
check(
    "prompt web with confirm describes approval",
    "runtime approval enabled"
    in agent.build_system_prompt(
        root, {}, posix_state, "web", confirm=True
    ),
)
check("prompt completion report", "Report actual changes" in web_prompt)
check("prompt loop guard", "Diagnose failures" in web_prompt and "stop and report" in web_prompt)
check("prompt network privacy", "untrusted destinations" in web_prompt)

powershell_state = agent.ShellState(powershell_info, [powershell_info])
ps_prompt = agent.build_system_prompt(root, {}, powershell_state)
check("prompt powershell kind", "powershell" in ps_prompt.lower())
check("prompt powershell no posix commands", "优先使用 grep/awk/sed" not in ps_prompt)

cmd_state = agent.ShellState(cmd_info, [cmd_info])
cmd_prompt = agent.build_system_prompt(root, {}, cmd_state)
check("prompt cmd powershell bridge", "powershell -Command" in cmd_prompt)

# ---------- Workspace and tools ----------
ws_root = tempfile.mkdtemp(prefix="shell-ws-")
if os.name == "nt":
    real_sh = agent.ShellInfo(
        shutil.which("pwsh") or shutil.which("powershell") or "pwsh",
        "pwsh",
        "powershell",
    )
    real_sh_name = "pwsh"
else:
    real_sh = agent.ShellInfo("/bin/sh", "sh", "posix")
    real_sh_name = "sh"
ws = agent.Workspace(ws_root, shell_state=agent.ShellState(real_sh, [real_sh]))
out = ws.run_command("echo shell-ok")
check("workspace run_command", "exit code: 0" in out and "shell-ok" in out, out)
check("workspace shell result", f"shell: {real_sh_name} (" in out, out)
check("workspace list_shells", ws.list_shells().startswith(f"current: {real_sh_name}"))
# /shell 走的是 Workspace.switch_shell()，不经过工具分发。
switched = ws.switch_shell(real_sh_name)
check("workspace switch", f"switched shell to: {real_sh_name}" in switched, switched)
tool_names = {tool["function"]["name"] for tool in agent.tool_schemas(ws)}
# 只给 list_shells（不给 switch_shell）：switch_shell 改的是进程级默认，模型
# 不该有这个权力（另一个会话会跟着变）。但本用例的 shell_state 只有一种语法
# （单 kind），此时连 list_shells 也不胜：可用列表已在 run_command.shell 描述里。
check("single-kind shell hides list_shells", "list_shells" not in tool_names, tool_names)
check("switch_shell not advertised", "switch_shell" not in tool_names, tool_names)
check("dispatch list_shells", ws.dispatch("list_shells", {}).startswith(f"current: {real_sh_name}"))
try:
    ws.dispatch("switch_shell", {"name": real_sh_name})
    check("dispatch switch_shell rejected", False, "should not be callable")
except Exception as exc:  # noqa: BLE001 - 未知工具就是报错
    check("dispatch switch_shell rejected", "switch_shell" in str(exc) or "unknown" in str(exc).lower(), exc)

# ---------- automatic fallback ----------
fallback_root = os.path.join(root, "fallback")


def fake_shell_script(path, kind, body):
    """Write a script that mimics a shell refusing the command."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if kind == "posix":
        script = "#!/bin/sh\n" + body + "\n"
    elif kind == "cmd":
        script = "@echo off\r\n" + body + "\r\n"
    else:
        script = body + "\n"
    with open(path, "w", encoding="utf-8", newline="") as handle:
        handle.write(script)
    os.chmod(path, 0o755)
    return path


if os.name == "nt":
    shell_kind = "cmd"
    refuse_body = 'echo fail1: command not found 1>&2 & exit /b 9009'
    refuse2_body = 'echo fail2: command not found 1>&2 & exit /b 9009'
    syntax_body = 'echo syntax error 1>&2 & exit /b 2'
    ok_body = "echo fallback-ok"
    missing_path = os.path.join(fallback_root, "missing.cmd")
else:
    shell_kind = "posix"
    refuse_body = (
        'if [ "$1" = "-c" ]; then echo "fail1: command not found" >&2; '
        "exit 127; fi"
    )
    refuse2_body = (
        'if [ "$1" = "-c" ]; then echo "fail2: command not found" >&2; '
        "exit 127; fi"
    )
    syntax_body = (
        'if [ "$1" = "-c" ]; then echo "syntax error" >&2; exit 2; fi'
    )
    ok_body = "echo fallback-ok"
    missing_path = "/definitely/not/a/shell"

fail1 = fake_shell_script(
    os.path.join(fallback_root, "fail1." + shell_kind),
    shell_kind,
    refuse_body,
)
fail2 = fake_shell_script(
    os.path.join(fallback_root, "fail2." + shell_kind),
    shell_kind,
    refuse2_body,
)
good = fake_shell_script(
    os.path.join(fallback_root, "good." + shell_kind),
    shell_kind,
    ok_body,
)
bad = fake_shell_script(
    os.path.join(fallback_root, "bad." + shell_kind),
    shell_kind,
    syntax_body,
)
shell_fail1 = agent.ShellInfo(fail1, "fail1", shell_kind)
shell_fail2 = agent.ShellInfo(fail2, "fail2", shell_kind)
shell_good = agent.ShellInfo(good, "good", shell_kind)
shell_bad = agent.ShellInfo(bad, "bad", shell_kind)

fallback_ws = agent.Workspace(
    tempfile.mkdtemp(prefix="fallback-ws-"),
    shell_state=agent.ShellState(shell_fail1, [shell_fail1, shell_good]),
)
out = fallback_ws.run_command("definitely-missing")
check("fallback succeeds", "fallback-ok" in out, out)
check("fallback noted", "[fallback]" in out and "retried with good" in out, out)

all_fail_ws = agent.Workspace(
    tempfile.mkdtemp(prefix="fallback-ws-"),
    shell_state=agent.ShellState(shell_fail1, [shell_fail1, shell_fail2]),
)
out = all_fail_ws.run_command("definitely-missing")
check("fallback all fail", "tried:" in out and "reason:" in out, out)
check("fallback all fail details", "fail1:" in out and "fail2:" in out, out)

normal_fail_ws = agent.Workspace(
    tempfile.mkdtemp(prefix="fallback-ws-"),
    shell_state=agent.ShellState(shell_bad, [shell_bad, shell_good]),
)
out = normal_fail_ws.run_command("anything")
check("normal failure no fallback", "fallback-ok" not in out and "syntax error" in out, out)

no_fallback_ws = agent.Workspace(
    tempfile.mkdtemp(prefix="fallback-ws-"),
    shell_state=agent.ShellState(shell_fail1, [shell_fail1, shell_good]),
    shell_fallback=False,
)
out = no_fallback_ws.run_command("definitely-missing")
check("fallback disabled", "fallback-ok" not in out and "reason:" in out, out)

missing_shell = agent.ShellInfo(missing_path, "missing", shell_kind)
launch_ws = agent.Workspace(
    tempfile.mkdtemp(prefix="fallback-ws-"),
    shell_state=agent.ShellState(missing_shell, [missing_shell, shell_good]),
)
out = launch_ws.run_command("anything")
check("launch error falls back", "fallback-ok" in out and "retried with good" in out, out)

all_launch_ws = agent.Workspace(
    tempfile.mkdtemp(prefix="fallback-ws-"),
    shell_state=agent.ShellState(
        missing_shell,
        [missing_shell, agent.ShellInfo(missing_path + "2", "missing2", shell_kind)],
    ),
)
out = all_launch_ws.run_command("anything")
check("launch errors explain", "could be started" in out and "missing:" in out, out)

class FakeClient:
    def __init__(self):
        self.last_reasoning_ignored = False
        self.last_usage = {}
        self.last_finish_reason = "stop"
        self.seen = None

    def chat(self, messages, tools):
        self.seen = [dict(message) for message in messages]
        return {"role": "assistant", "content": "ok"}


fake = FakeClient()
static_prompt = "old"
messages = [{"role": "system", "content": static_prompt}, {"role": "user", "content": "hi"}]
ws.switch_shell(real_sh_name)
check("run_turn ok", agent.run_turn(fake, ws, messages, 2))
check("system prompt stable", messages[0]["content"] == static_prompt, messages[0])
check("live shell after switch", f"current: {real_sh_name}" in ws.list_shells())

# ---------- CLI ----------
home = tempfile.mkdtemp(prefix="shell-cli-")
env = dict(os.environ, HOME=home, BENBEN_CONFIG=os.path.join(home, "config.json"))
result = subprocess.run(
    [sys.executable, AGENT, "--shell", "/definitely/not/a/shell", "hi"],
    text=True,
    encoding="utf-8",
    errors="replace",
    capture_output=True,
    env=env,
    timeout=30,
)
check("cli bad shell exit", result.returncode == 2, result.returncode)
check("cli bad shell message", "shell not found" in result.stderr, result.stderr[-200:])

result = subprocess.run(
    [sys.executable, AGENT, "--shell", real_sh_name],
    input="/exit\n",
    text=True,
    encoding="utf-8",
    errors="replace",
    capture_output=True,
    env=env,
    timeout=30,
)
check("cli shell banner", f"shell: {real_sh_name} (" in result.stdout, result.stdout[-500:])

result = subprocess.run(
    [sys.executable, AGENT, "--shell", real_sh_name],
    input="/status\n/exit\n",
    text=True,
    encoding="utf-8",
    errors="replace",
    capture_output=True,
    env=env,
    timeout=30,
)
status_out = result.stdout
check("cli status exit", result.returncode == 0, result.returncode)
for label in ("connection:", "model:", "api:", "base_url:", "shell:", "workspace:", "session:", "config:"):
    check(f"cli status {label}", label in status_out, status_out[-800:])

shutil.rmtree(root, ignore_errors=True)
shutil.rmtree(ws_root, ignore_errors=True)
shutil.rmtree(home, ignore_errors=True)

print()
print("FAILURES:", failures if failures else "none")
if failures:
    raise SystemExit(1)
