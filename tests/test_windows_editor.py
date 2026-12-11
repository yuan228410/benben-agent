#!/usr/bin/env python3
"""Windows 自绘行编辑器的行为测试。

Windows 标准库没有 readline，斜杠命令补全只能靠自绘编辑器接管按键。
那段代码只能在 Windows 上真正运行，而它又最容易因为「看着没问题」而在
重构中悄悄改坏，所以这里在任意平台上用假的 msvcrt 驱动它：

* 注入 sys.modules["msvcrt"]，让 ``import msvcrt`` 拿到假模块；
* 绕过 ``_enable_windows_vt``（它只关心控制台模式，与按键逻辑无关）；
* 替换 msvcrt.getwch 提供按键序列，捕获 stdout 检查重绘输出。

覆盖：字符输入、退格、左右移动、历史、Ctrl+C/D、Tab 补全（单候选 /
公共前缀 / 两段式列出候选）。

Run: python3 tests/test_windows_editor.py
"""
import builtins
import importlib.util
import io
import os
import sys
import tempfile
import types
from pathlib import Path

home = tempfile.mkdtemp(prefix="win-editor-")
os.environ["HOME"] = home
os.environ["BENBEN_CONFIG"] = os.path.join(home, "config.json")

ROOT = Path(__file__).resolve().parents[1]
AGENT = ROOT / "benben-agent.py"

# 假的 msvcrt：按键从一个模块级队列里取，测试逐次填充。
_KEYS: "list[str]" = []


def _getwch() -> str:
    if not _KEYS:
        raise AssertionError("test supplied too few keys")
    return _KEYS.pop(0)


_fake = types.ModuleType("msvcrt")
_fake.getwch = _getwch
sys.modules["msvcrt"] = _fake

sys.argv = ["benben-agent.py"]
spec = importlib.util.spec_from_file_location("agent_win_editor", str(AGENT))
agent = importlib.util.module_from_spec(spec)
sys.modules["agent_win_editor"] = agent
spec.loader.exec_module(agent)

agent._COMPLETER_WORKSPACE = agent.Workspace(tempfile.mkdtemp(prefix="win-editor-ws-"))

failures = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else f"  {detail}"))
    if not cond:
        failures.append(name)


# 功能键：Windows 用 0x00/0xE0 前缀 + 功能码。
UP = ["\xe0", "\x48"]
DOWN = ["\xe0", "\x50"]
LEFT = ["\xe0", "\x4b"]
RIGHT = ["\xe0", "\x4d"]
HOME_KEY = ["\xe0", "\x47"]
END_KEY = ["\xe0", "\x4f"]
DELETE = ["\xe0", "\x53"]
ENTER = ["\r"]
BACKSPACE = ["\x08"]
TAB = ["\t"]
CTRL_C = ["\x03"]
CTRL_D = ["\x04"]


def drive(keys, prompt="you> ", vt=True):
    """把按键序列喂给编辑器，返回 (结果类型, 返回值, 屏幕输出)。"""
    _KEYS[:] = list(keys)
    original_vt = agent._enable_windows_vt
    agent._enable_windows_vt = lambda: vt
    buffer = io.StringIO()
    original_stdout = sys.stdout
    sys.stdout = buffer
    try:
        outcome = ("ok", agent._windows_read_line(prompt))
    except BaseException as exc:  # noqa: BLE001 - 测试要区分异常类型
        outcome = (type(exc).__name__, None)
    finally:
        sys.stdout = original_stdout
        agent._enable_windows_vt = original_vt
    return outcome[0], outcome[1], buffer.getvalue()


# ---------- 1. 基本编辑 ----------
kind, value, _ = drive(["h", "e", "l", "l", "o"] + ENTER)
check("typing then enter returns the line", (kind, value) == ("ok", "hello"), (kind, value))

kind, value, _ = drive(["a", "b", "c"] + BACKSPACE + ENTER)
check("backspace deletes one character", (kind, value) == ("ok", "ab"), (kind, value))

kind, value, _ = drive(["a", "b", "c"] + BACKSPACE + BACKSPACE + BACKSPACE + BACKSPACE + ENTER)
check("backspace stops at the start", (kind, value) == ("ok", ""), (kind, value))

# 左移两次到行首，再插入 b：abc -> 光标在 2（c 前），左两次到 0。
kind, value, _ = drive(["a", "c"] + LEFT + LEFT + ["b"] + ENTER)
check("left then insert inserts at the cursor", (kind, value) == ("ok", "bac"), (kind, value))

kind, value, _ = drive(["a", "b"] + HOME_KEY + ["x"] + ENTER)
check("home jumps to the start", (kind, value) == ("ok", "xab"), (kind, value))

kind, value, _ = drive(["a", "b"] + HOME_KEY + RIGHT + ["x"] + ENTER)
check("right moves forward", (kind, value) == ("ok", "axb"), (kind, value))

kind, value, _ = drive(["a", "b"] + END_KEY + ["c"] + ENTER)
check("end jumps to the tail", (kind, value) == ("ok", "abc"), (kind, value))

kind, value, _ = drive(["a", "b", "c"] + HOME_KEY + DELETE + ENTER)
check("delete removes the character under the cursor", (kind, value) == ("ok", "bc"), (kind, value))

# 宽字符：中文按一个逻辑字符处理，退格删掉整个字。
kind, value, _ = drive(["你", "好"] + BACKSPACE + ENTER)
check("backspace removes a whole wide character", (kind, value) == ("ok", "你"), (kind, value))

# ---------- 2. 控制键 ----------
kind, _, _ = drive(CTRL_C)
check("ctrl+c raises KeyboardInterrupt", kind == "KeyboardInterrupt", kind)

kind, _, _ = drive(CTRL_D)
check("ctrl+d on an empty line raises EOFError", kind == "EOFError", kind)

kind, value, _ = drive(["x"] + CTRL_D + ENTER)
check("ctrl+d is ignored when the line is not empty", (kind, value) == ("ok", "x"), (kind, value))

# ---------- 3. 历史 ----------
agent._LINE_HISTORY.clear()
agent._LINE_HISTORY.extend(["first", "second"])
kind, value, _ = drive(UP + UP + ENTER)
check("up arrow walks back through history", (kind, value) == ("ok", "first"), (kind, value))

kind, value, _ = drive(UP + DOWN + ENTER)
# 已经在末尾再按 down 不会越界，回到最后一行的下一格即空行。
check("down arrow leaves an empty line at the end", (kind, value) == ("ok", ""), (kind, value))

agent._LINE_HISTORY.clear()
kind, value, _ = drive(UP + ["z"] + ENTER)
check("up arrow on empty history is a no-op", (kind, value) == ("ok", "z"), (kind, value))

# ---------- 4. Tab 补全 ----------
agent._LINE_HISTORY.clear()

kind, value, screen = drive(list("/sess") + TAB + ENTER)
check("tab completes a unique command", (kind, value) == ("ok", "/session "), (kind, value))

kind, value, screen = drive(list("/session tr") + TAB + ENTER)
check("tab completes a level-2 subcommand", (kind, value) == ("ok", "/session trash "), (kind, value))

# 多个候选且公共前缀比当前输入长：先补前缀。
kind, value, screen = drive(list("/pl") + TAB + ENTER)
check("tab fills the common prefix", (kind, value) == ("ok", "/plan "), (kind, value))

# 多个候选、公共前缀不再增长：第一次 Tab 只响铃（不重绘），第二次列出候选。
kind, value, screen = drive(list("/s") + TAB + TAB + ENTER)
check("second tab lists candidates", "status" in screen and "session" in screen, screen[-200:])
check("listing candidates keeps the line", (kind, value) == ("ok", "/s"), (kind, value))

# 没有候选可给的位置：Tab 不改变输入。
kind, value, _ = drive(list("/session rename hi") + TAB + ENTER)
check("tab does not touch free-form text", (kind, value) == ("ok", "/session rename hi"), (kind, value))

# 普通消息里 Tab 不补全。
kind, value, _ = drive(["hello"] + TAB + ENTER)
check("tab leaves plain messages alone", (kind, value) == ("ok", "hello"), (kind, value))

# 补全后再接着打，光标停在补全词之后。
kind, value, _ = drive(list("/sess") + TAB + ["x"] + ENTER)
check("cursor sits after the completion", (kind, value) == ("ok", "/session x"), (kind, value))

# ---------- 5. 降级路径 ----------
# 拿不到 VT 支持时直接用原生输入，不该尝试接管按键。
called = []


def _fake_input(prompt=""):
    called.append(prompt)
    return "from input()"


original_input = builtins.input
builtins.input = _fake_input
try:
    _KEYS[:] = []
    original_vt = agent._enable_windows_vt
    agent._enable_windows_vt = lambda: False
    try:
        result = agent._windows_read_line("you> ")
    finally:
        agent._enable_windows_vt = original_vt
    check("no VT support falls back to input()", result == "from input()", result)
    check("fallback still passes the prompt", called == ["you> "], called)
finally:
    builtins.input = original_input

print()
if failures:
    print(f"{len(failures)} check(s) failed: {failures}")
    sys.exit(1)
print("all windows editor checks passed")
