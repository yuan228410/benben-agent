"""TUI semantic palette, ANSI backend helpers and row classification."""
from pathlib import Path
import importlib.util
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

print()
if failures:
    print("FAILURES: " + ", ".join(failures))
    raise SystemExit(1)
print("all TUI palette checks passed")
