"""TUI semantic palette, ANSI backend helpers and row classification."""
from pathlib import Path
import importlib.util
import contextlib
import io
import os
import sys

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("agent_tui_palette_mod", ROOT / "benben-agent.py")
agent = importlib.util.module_from_spec(spec)
sys.argv = ["benben-agent.py"]
spec.loader.exec_module(agent)

failures = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else f" {detail}"))
    if not cond:
        failures.append(name)


ansi = agent._AnsiCursesModule()
palette = agent.TuiPalette(ansi, ansi=True)
for token in (
    "header", "user", "agent", "body", "tool", "tool_name",
    "thinking", "thinking_label", "plan", "plan_label",
    "warning", "error", "status", "code",
):
    check("palette has " + token, token in palette.attrs, palette.attrs)
check("user style is cyan", palette["user"] & ansi.A_CYAN, palette["user"])
check("agent style is magenta", palette["agent"] & ansi.A_MAGENTA, palette["agent"])
check("warning style is yellow", palette["warning"] & ansi.A_YELLOW, palette["warning"])
check("error style is red", palette["error"] & ansi.A_RED, palette["error"])

screen = agent._AnsiScreen()
screen._cols = 10
row = [("x", palette["agent"])] + [(" ", 0)] * (screen._cols - 1)
rendered = screen._render_row(row)
check("ANSI renderer emits magenta", "\x1b[35m" in rendered, rendered)
check("ANSI renderer emits bold", "\x1b[1m" in rendered, rendered)
colored = screen._render_row([("x", palette["user"])] + [(" ", 0)] * (screen._cols - 1))
check("ANSI renderer emits cyan", "\x1b[36m" in colored, colored)

# NO_COLOR strips colour but keeps emphasis.
os.environ["NO_COLOR"] = "1"
plain_palette = agent.TuiPalette(ansi, ansi=True)
os.environ.pop("NO_COLOR", None)
check("NO_COLOR removes colour bits", not (plain_palette["user"] & ansi.A_CYAN), plain_palette["user"])

for role, line, expected in [
    ("user", "you> hello", "user"),
    ("assistant", "agent> hello", "agent"),
    ("assistant", "plain body", "body"),
    ("assistant", "    code", "code"),
    ("tool", "tool output", "tool"),
    ("plan", "plan body", "plan"),
    ("plan_block", "plan block", "plan"),
    ("plan_label", "┌ plan", "plan_label"),
    ("thinking_label", "✦ thinking", "thinking_label"),
    ("warning", "warn", "warning"),
    ("error", "bad", "error"),
    ("system", "you> old question", "user"),
    ("system", "agent> old answer", "agent"),
]:
    check(
        f"row token {role}/{line[:8]}",
        agent._tui_row_token(role, line) == expected,
        agent._tui_row_token(role, line),
    )

code_tokens = [m.group(0) for m in agent._TUI_CODE_TOKEN_RE.finditer("def f(x): # note\n    return 'yes'")]
check("code highlighter finds keyword", "def" in code_tokens and "return" in code_tokens, code_tokens)
check("code highlighter finds string", "'yes'" in code_tokens, code_tokens)
check("code highlighter finds comment", "# note" in code_tokens, code_tokens)
check("windows VT helper exists", callable(agent._enable_windows_vt))
check("ANSI key constants are distinct", len({ansi.KEY_UP, ansi.KEY_DOWN, ansi.KEY_PPAGE, ansi.KEY_NPAGE}) == 4)
mouse_on = io.StringIO()
with contextlib.redirect_stdout(mouse_on):
    agent._tui_set_mouse(True)
check("mouse drag motion reporting enabled", "\x1b[?1002h" in mouse_on.getvalue(), mouse_on.getvalue())
mouse_off = io.StringIO()
with contextlib.redirect_stdout(mouse_off):
    agent._tui_set_mouse(False)
check("mouse drag motion reporting disabled", "\x1b[?1002l" in mouse_off.getvalue(), mouse_off.getvalue())
check("windows clipboard write is inert on posix",
      agent._windows_clipboard_write("x") is False)
check("windows clipboard read is inert on posix",
      agent._windows_clipboard_read() == "")

# Expanding/collapsing a tool changes the row count. A stale scroll offset
# used to make the body slice empty, which looked like the whole transcript
# disappeared. The visible window must always contain rows when any exist.
rows = list(range(100))
visible, offset = agent._tui_visible_rows(rows, 20, 999)
check("scroll offset clamps to top page", offset == 80, offset)
check("clamped window is not empty", visible == rows[0:20], visible)
# ANSI backend must not rely on CRLF between full-width rows: on Windows the
# last row can scroll the console and move the cursor. Every row is positioned
# explicitly, and the cursor is hidden while the frame is painted.
ansi_screen = agent._AnsiScreen()
ansi_screen._out = io.StringIO()
ansi_screen._rows = 2
ansi_screen._cols = 4
ansi_screen._cells = [[("a", 0), (" ", 0), (" ", 0), (" ", 0)], [("b", 0), (" ", 0), (" ", 0), (" ", 0)]]
ansi_screen._cursor_x = 1
ansi_screen._cursor_y = 1
ansi_screen.refresh()
frame_text = ansi_screen._out.getvalue()
check("ANSI frame positions rows explicitly", "\x1b[1;1H" in frame_text and "\x1b[2;1H" in frame_text, frame_text)
check("ANSI frame does not use CRLF", "\r\n" not in frame_text, frame_text)
check("ANSI frame hides cursor while painting", "\x1b[?25l" in frame_text, frame_text)
check("ANSI frame reasserts no-autowrap", "\x1b[?7l" in frame_text, frame_text)
check("ANSI frame restores cursor", frame_text.endswith("\x1b[2;2H\x1b[?25h"), frame_text)
visible, offset = agent._tui_visible_rows(rows, 20, 30)
check("middle scroll window is preserved", visible == rows[50:70], visible)
visible, offset = agent._tui_visible_rows(rows, 20, 0)
check("bottom scroll window is preserved", visible == rows[80:100], visible)
visible, offset = agent._tui_visible_rows([], 20, 999)
check("empty transcript has no visible rows", visible == [] and offset == 0, (visible, offset))
visible, offset = agent._tui_visible_rows(["only"], 20, 999)
check("single row stays visible", visible == ["only"] and offset == 0, (visible, offset))

check("selection slices by display columns",
      agent._tui_line_slice("abcdef", 1, 4) == "bcd",
      agent._tui_line_slice("abcdef", 1, 4))
check("selection keeps wide chars intact",
      agent._tui_line_slice("你好abc", 0, 4) == "你好",
      agent._tui_line_slice("你好abc", 0, 4))
check("selection joins rows",
      agent._tui_selection_text({3: "line1", 4: "line2"}, 3, 1, 4, 3) == "ine1\nlin",
      agent._tui_selection_text({3: "line1", 4: "line2"}, 3, 1, 4, 3))
check("selection normalizes reverse drag",
      agent._tui_selection_text({3: "line1", 4: "line2"}, 4, 3, 3, 1) == "ine1\nlin",
      agent._tui_selection_text({3: "line1", 4: "line2"}, 4, 3, 3, 1))
check("selection strips trailing blanks",
      agent._tui_selection_text({1: "text   "}, 1, 0, 1, 7) == "text",
      agent._tui_selection_text({1: "text   "}, 1, 0, 1, 7))
check("wrap counts wide characters",
      agent._tui_wrap("你好世界", 5) == ["你好", "世界"],
      agent._tui_wrap("你好世界", 5))


class _DummyOut:
    def fileno(self):
        return 0

_original_size = agent.os.get_terminal_size
try:
    agent.os.get_terminal_size = lambda fd: agent.os.terminal_size((70, 30))
    check("portable terminal size reads visible geometry",
          agent._tui_terminal_size() == (30, 70), agent._tui_terminal_size())
    resize_screen = agent._AnsiScreen()
    resize_screen._out = _DummyOut()
    resize_screen._cols = 80
    resize_screen._rows = 24
    new_rows, new_cols = resize_screen.getmaxyx()
    check("non-Windows console size helper is inactive", agent._windows_console_size() is None)
    check("ANSI resize picks up new geometry", (new_rows, new_cols) == (30, 70), (new_rows, new_cols))
    check("ANSI resize requests a clear", resize_screen._need_clear is True, resize_screen._need_clear)
    resize_screen.clear()
    check("ANSI clear requests a repaint", resize_screen._need_clear is True, resize_screen._need_clear)
    resize_screen._out = io.StringIO()
    resize_screen.refresh()
    resized_frame = resize_screen._out.getvalue()
    check("ANSI resize clears stale rows", "\x1b[2J" in resized_frame, resized_frame)
    check("ANSI resize consumes clear flag", resize_screen._need_clear is False, resize_screen._need_clear)
finally:
    agent.os.get_terminal_size = _original_size

# ---- addnstr 按显示宽度截断：CJK 宽字符占两列 ----------------------------
width_screen = agent._AnsiScreen()
width_screen._cols, width_screen._rows = 8, 2
width_screen.erase()
width_screen.addnstr(0, 0, "中文abc", 5, 0)
row = width_screen._cells[0]
check(
    "addnstr writes a wide char into two columns",
    row[0][0] == "中" and row[1][0] == "" and row[2][0] == "文" and row[3][0] == "",
    row,
)
check("addnstr stops at n display columns", row[4][0] == "a" and row[5][0] == " ", row)
width_window = width_screen.newwin(3, 8, 0, 0)
width_window.addnstr(1, 1, "汉字x", 4, 0)
wrow = width_window._cells[1]
check(
    "window addnstr also counts columns",
    wrow[1][0] == "汉" and wrow[2][0] == "" and wrow[3][0] == "字" and wrow[4][0] == ""
    and wrow[5][0] == " ",
    wrow,
)

# ---- _enable_windows_vt 记住旧 mode 并在退出时恢复 ------------------------
import types  # noqa: E402
import ctypes as _ctypes  # noqa: E402
from unittest.mock import patch as _patch  # noqa: E402


class _FakeKernel32:
    def __init__(self):
        self.calls = []

    def GetStdHandle(self, which):
        return 1234

    def GetConsoleMode(self, handle, pointer):
        return 1

    def SetConsoleMode(self, handle, mode):
        self.calls.append((handle, int(mode)))
        return 1


fake_kernel = _FakeKernel32()
fake_windll = types.SimpleNamespace(kernel32=fake_kernel)
with _patch.object(_ctypes, "windll", fake_windll, create=True):
    with _patch.object(agent.os, "name", "nt"):
        enabled = agent._enable_windows_vt()
check("windows vt enable reports success", enabled is True, enabled)
check(
    "windows vt sets the processing bit",
    fake_kernel.calls and fake_kernel.calls[0][1] & 0x0004,
    fake_kernel.calls,
)
check("windows vt remembers the previous mode", 1234 in agent._WINDOWS_CONSOLE_MODES, agent._WINDOWS_CONSOLE_MODES)
agent._restore_windows_console()
check(
    "restore puts the console back",
    fake_kernel.calls[-1] == (1234, 0),
    fake_kernel.calls,
)
check("restore clears the record", not agent._WINDOWS_CONSOLE_MODES, agent._WINDOWS_CONSOLE_MODES)

# ---------- ANSI 后端的按键读取 ----------
# 增量 UTF-8 解码会把一次 read 里的多个字符留在缓冲区里；timeout=None 是阻塞
# 语义，不先把缓冲区吐出来的话，已解出的字符要等下一次按键甚至 EOF 才回得去。
import codecs as _codecs
import threading as _threading
import time as _time


def _read_key_probe(buffer, timeout, write_after=None, payload=b""):
    """读一次键，返回 (结果, 耗时) 或 "BLOCKED"（超过 1.5s 没返回）。"""
    read_fd, write_fd = os.pipe()
    probe_screen = agent._AnsiScreen()
    probe_screen._fd = read_fd
    probe_screen._utf8_decoder = _codecs.getincrementaldecoder("utf-8")("replace")
    probe_screen._utf8_buffer = buffer
    result = []

    def run():
        started = _time.monotonic()
        try:
            key = probe_screen._read_key(timeout)
        except OSError as exc:
            key = f"oserror:{exc}"
        result.append((key, _time.monotonic() - started))

    worker = _threading.Thread(target=run, daemon=True)
    worker.start()
    if write_after is not None:
        _time.sleep(write_after)
        os.write(write_fd, payload)
    worker.join(1.5)
    try:
        os.close(write_fd)
        os.close(read_fd)
    except OSError:
        pass
    return result[0] if result else "BLOCKED"


_buffered = _read_key_probe("xy", None)
check(
    "buffered char is returned before waiting for input",
    isinstance(_buffered, tuple) and _buffered[0] == "x" and _buffered[1] < 0.5,
    _buffered,
)
_empty_wait = _read_key_probe("", 0.2)
check(
    "timeout still returns None when nothing arrives",
    isinstance(_empty_wait, tuple) and _empty_wait[0] is None and 0.1 < _empty_wait[1] < 1.0,
    _empty_wait,
)

# 一个中文字符分两次到达（2 字节 + 1 字节）：逐字节 decode 会变成 U+FFFD，
# 增量解码器要凑齐三字节才吐字符。
_split_fd_in, _split_fd_out = os.pipe()
_split_screen = agent._AnsiScreen()
_split_screen._fd = _split_fd_in
_split_result = []


def _run_split():
    _split_result.append(_split_screen._read_key(1.0))


_split_worker = _threading.Thread(target=_run_split, daemon=True)
_split_worker.start()
_payload = "中".encode("utf-8")
os.write(_split_fd_out, _payload[:2])
_time.sleep(0.1)
os.write(_split_fd_out, _payload[2:])
_split_worker.join(1.5)
try:
    os.close(_split_fd_out)
    os.close(_split_fd_in)
except OSError:
    pass
check("split multibyte input is decoded incrementally",
      _split_result == ["中"], _split_result)

print()
if failures:
    print("FAILURES: " + ", ".join(failures))
    raise SystemExit(1)
print("all TUI palette checks passed")
