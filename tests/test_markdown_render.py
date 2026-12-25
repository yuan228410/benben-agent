"""Terminal Markdown rendering: whole-block and incremental (streamed) paths.

Kept stdlib-only and offline. The central check is that streaming never changes
what the reader sees: feeding the same Markdown through the incremental
renderer with any chunk boundaries must produce exactly the text that
``_print_markdown`` would print for the whole block.
"""
import importlib.util
import os
import random
import re
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

# 伪终端只在 POSIX 上有：Windows 没有 pty/select，导入会直接失败。
# 下面用到它的那一段在 Windows 上跳过，其余渲染检查照跑。
if os.name == "nt":
    pty = None
    select = None
else:
    import pty
    import select

AGENT = str(Path(__file__).resolve().parents[1] / "benben-agent.py")
spec = importlib.util.spec_from_file_location("agent", AGENT)
agent = importlib.util.module_from_spec(spec)
spec.loader.exec_module(agent)

failures = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else f" {detail}"))
    if not cond:
        failures.append(name)


ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")


def plain(text):
    return ANSI_RE.sub("", text)


# --------------------------------------------------------------------------- #
# 1. Whole-block rendering matches the GFM spec on the cases that used to break
# --------------------------------------------------------------------------- #

print("== block/inline correctness ==")

# GFM: a pipe inside a cell is escaped as \|; this used to raise IndexError.
escaped_pipe = agent.render_markdown("| f\\|oo |\n| ------ |\n| b `\\|` az |\n", color=False)
check("escaped pipe does not raise", escaped_pipe.rstrip("\n") == "f|oo\n──────\nb | az", escaped_pipe)

# GFM: the header must agree with the delimiter row on the cell count, otherwise
# it is not a table at all.
mismatch = agent.render_markdown("| abc | def |\n| --- |\n| bar |\n", color=False)
check("header/delimiter mismatch is not a table", mismatch.rstrip("\n") == "| abc | def |\n| --- |\n| bar |", mismatch)

# GFM: fewer body cells than the header get filled, extra ones are dropped.
ragged = agent.render_markdown("| a | b |\n| --- | --- |\n| 1 |\n| 1 | 2 | 3 |\n", color=False)
check("ragged rows are padded and truncated", "1 │" in ragged and "3" not in ragged.split("\n")[-1], ragged)

# GFM: a row without a pipe is still a row, and rows end at a blank line.
no_pipe_row = agent.render_markdown("| abc | def |\n| --- | --- |\n| bar | baz |\nbar\n\nbar\n", color=False)
check("pipe-less line stays inside the table", "bar │" in no_pipe_row, no_pipe_row)

list_break = agent.render_markdown("| a | b |\n| --- | --- |\n| 1 | 2 |\n- item\n", color=False)
check("list start ends the table", "• item" in list_break, list_break)

# Backslash escapes must survive emphasis parsing (CommonMark: \* is literal *).
escaped_star = agent.render_markdown("literal \\*star\\* here\n", color=False)
check("escaped asterisks stay literal", escaped_star.rstrip("\n") == "literal *star* here", escaped_star)
check(
    "escaped asterisks are not styled",
    "\x1b[3m" not in agent.render_markdown("a \\*b\\* c\n", color=True),
)

# Images and autolinks render the way rich/most CLIs do: a placeholder for
# images, and the bare target for autolinks.
image = agent.render_markdown("![alt text](https://x/y.png)\n", color=False)
check("image is a placeholder, not '!alt (url)'", image.startswith("[图片]") and "alt text" in image, image)
autolink = agent.render_markdown("see <https://example.com/a> now\n", color=False)
check("autolink drops angle brackets", autolink.rstrip("\n") == "see https://example.com/a now", autolink)

# Unterminated fence at end of input must not emit a stray blank code line.
unclosed = agent.render_markdown("```go\ncode here\n", color=False)
check("unterminated fence has no trailing blank line", unclosed == "go\n    code here", repr(unclosed))

# Sanitising still wins over everything.
check("model output cannot inject escapes", "\x1b" not in agent.render_markdown("red \x1b[31mx\x1b[0m\n", color=True))

# 公式：LaTeX 子集转成 Unicode 近似。重点是下标的下划线不能被斜体规则吃掉
# （以前 ``\mathbf{r}_{sat}`` 会被渲染成 ``\mathbf{r}{sat}``）。
math_inline = agent.render_markdown("$\\rho = \\alpha_1$\n", color=False).rstrip("\n")
check("inline math renders greek", math_inline == "ρ = α₁", math_inline)
math_underscore = agent.render_markdown("$\\mathbf{r}_{sat}$\n", color=False).rstrip("\n")
check("math underscore is not eaten by italics", math_underscore == "rₛₐₜ", math_underscore)
check(
    "math subscript is not styled as italics",
    "\x1b[3m" not in agent.render_markdown("a $x_1$ b\n", color=True),
)
math_block = agent.render_markdown("$$\n\\frac{a}{b}\n$$\n", color=False).rstrip("\n")
check("block math is indented", math_block == "    a/b", repr(math_block))
math_one_line = agent.render_markdown("$$E = mc^2$$\n", color=False).rstrip("\n")
check("single-line block math", math_one_line == "    E = mc²", repr(math_one_line))
math_currency = agent.render_markdown("价格 $5 到 $10\n", color=False).rstrip("\n")
check("currency is not math", math_currency == "价格 $5 到 $10", math_currency)
math_code = agent.render_markdown("`$x$`\n", color=False).rstrip("\n")
check("math inside code span untouched", math_code == "$x$", math_code)
math_matrix = agent.render_markdown("$\\begin{pmatrix} a & b \\\\ c & d \\end{pmatrix}$\n", color=False).rstrip("\n")
check("matrix flattens to rows", math_matrix == "(a, b; c, d)", math_matrix)
math_sqrt = agent.render_markdown("$\\sqrt{x} + \\sqrt[3]{y}$\n", color=False).rstrip("\n")
check("sqrt renders", math_sqrt == "√x + ³√y", math_sqrt)

# aligned 环境：多行按列对齐，等号落在同一列（终端没有排版，只能补空格）。
aligned_block = agent.render_markdown(
    "$$\\begin{aligned} x &= 1 \\\\ a + b &= 200 \\\\ cccc &= 3 \\end{aligned}$$\n",
    color=False,
)
aligned_lines = aligned_block.rstrip("\n").split("\n")
check("aligned renders one row per line", len(aligned_lines) == 3, repr(aligned_lines))
check(
    "aligned puts every = in the same column",
    len({line.index("=") for line in aligned_lines}) == 1,
    repr(aligned_lines),
)
# 行内 aligned 不能换行，压成 ; 分隔的单行。
aligned_inline = agent.render_markdown(
    "$\\begin{aligned} x &= 1 \\\\ yy &= 200 \\end{aligned}$\n", color=False
).rstrip("\n")
check("inline aligned stays on one line", aligned_inline == "x = 1; yy = 200", repr(aligned_inline))

# \underbrace / \overbrace：终端画不出花括号，用圆括号保住「这是一组」的语义，
# 后随的 _{n} / ^{k} 当上下标接上去（以前会把命令名 "underbrace" 原样漏出来）。
check(
    "underbrace keeps the group and the label",
    agent.render_markdown("$\\underbrace{a+b}_{n}$\n", color=False).rstrip("\n") == "(a + b)ₙ",
    repr(agent.render_markdown("$\\underbrace{a+b}_{n}$\n", color=False)),
)
check(
    "overbrace keeps the group and the label",
    agent.render_markdown("$\\overbrace{x+y}^{k}$\n", color=False).rstrip("\n") == "(x + y)ᵏ",
    repr(agent.render_markdown("$\\overbrace{x+y}^{k}$\n", color=False)),
)
check(
    "overset puts the tag on the base",
    agent.render_markdown("$\\overset{top}{X}$\n", color=False).rstrip("\n") == "Xᵗᵒᵖ",
    repr(agent.render_markdown("$\\overset{top}{X}$\n", color=False)),
)
check(
    "stackrel keeps operator spacing",
    agent.render_markdown("$x \\stackrel{!}{=} y$\n", color=False).rstrip("\n") == "x =^! y",
    repr(agent.render_markdown("$x \\stackrel{!}{=} y$\n", color=False)),
)
check(
    "no command name leaks for braces",
    "underbrace" not in agent.render_markdown("$\\underbrace{a+b}_{n}$\n", color=False),
)


# --------------------------------------------------------------------------- #
# 1b. Tables must respect the terminal width
# --------------------------------------------------------------------------- #

print("== table fits the terminal ==")

# A wide description used to blow the table up to ~179 columns; the terminal
# then soft-wrapped every row and the columns fell apart visually.
wide_row = "| " + "很长的描述内容" * 12 + " |"
wide_md = f"| k | v |\n| --- | --- |\n{wide_row}\n"
for limit in (40, 60, 80, 110):
    rendered = agent._render_table("| k | v |", "| --- | --- |", [wide_row], color=False, max_width=limit)
    widest = max(agent._display_width(line) for line in rendered.split("\n"))
    check(f"table fits {limit} columns", widest <= limit, f"widest={widest} limit={limit}: {rendered}")

# Narrow columns keep their width; only wide ones get folded.
labels = "| 区块 | 内容 |\n| --- | --- |\n"
labels += "| Shell 层（约 L305–1055） | " + "很长的说明" * 20 + " |\n"
fitted = agent._render_table(
    "| 区块 | 内容 |", "| --- | --- |",
    ["| Shell 层（约 L305–1055） | " + "很长的说明" * 20 + " |"],
    color=False, max_width=108,
)
check("narrow label column is not folded", "Shell 层（约 L305–1055）" in fitted, fitted)
check("folded table still fits", max(agent._display_width(line) for line in fitted.split("\n")) <= 108, fitted)

# Many columns and a single over-wide column are both bounded.
many = agent._render_table(
    "| a | b | c | d | e | f |", "| --- | --- | --- | --- | --- | --- |",
    ["| 1 | 2 | 3 | 4 | 5 | " + "x" * 100 + " |"], color=False, max_width=40,
)
check("many columns stay bounded", max(agent._display_width(line) for line in many.split("\n")) <= 40, many)

# A table that already fits must be byte-identical to the old output.
fitting = agent._render_table("| a | b |", "| --- | --- |", ["| 1 | 2 |"], color=False, max_width=80)
check("fitting table is unchanged", fitting == "a │ b\n──┼──\n1 │ 2", fitting)

# Wrapping styled text must not lose characters or break escape sequences.
styled = agent._inline("**" + "加粗中文很长的内容" * 5 + "**", True)
wrapped = agent._wrap_ansi(styled, 20)
check("wrap keeps every display column within the limit", all(agent._display_width(line) <= 20 for line in wrapped), wrapped)
check("wrap preserves the text", plain("".join(wrapped)) == "加粗中文很长的内容" * 5, wrapped)
check("wrap keeps style on every line", all("\x1b[1m" in line for line in wrapped), wrapped)
check("wrap never splits an escape sequence", all(line.count("\x1b[") == line.count("m") for line in wrapped), wrapped)


# --------------------------------------------------------------------------- #
# 1c. Emphasis around inline code
# --------------------------------------------------------------------------- #

print("== emphasis and inline code nest ==")

# ``**`path`**`` used to print the asterisks literally: the line was split on
# code spans and each piece rendered on its own, so no piece held both ``**``.
# Inline code is now lifted out first, which lets the two markers pair up.
nest_cases = {
    "**`/home/u/proj`**": "/home/u/proj",
    "工作区是 **`/w`**。": "工作区是 /w。",
    "**bold `code` inside**": "bold code inside",
    "*`it`* and ~~`del`~~": "it and del",
    "***`both`***": "both",
    "`**`": "**",
    "`a` `b` `c`": "a b c",
}
for source, expected in nest_cases.items():
    got = plain(agent.render_markdown(source, color=False))
    check(f"nests: {source}", got == expected, f"got={got!r} expected={expected!r}")
    # ``\`**\``` legitimately renders a literal ``**``, so only assert the
    # markers are gone when the source did not ask for them.
    if source != "`**`":
        check(f"no stray markers: {source}", "*" not in got and "~~" not in got, got)

# The nested form must keep both styles attached.
styled_nest = agent.render_markdown("**`/w`**", color=True)
check("nested code keeps bold", "\x1b[1m" in styled_nest, repr(styled_nest))
check("nested code keeps cyan", "\x1b[36m" in styled_nest, repr(styled_nest))

# An escaped marker must still stay literal, not be eaten by this change.
escaped_md = plain(agent.render_markdown(r"\*\*not bold\*\*", color=False))
check("escaped asterisks stay literal", escaped_md == "**not bold**", repr(escaped_md))


# --------------------------------------------------------------------------- #
# 1d. Dunder names are not emphasis
# --------------------------------------------------------------------------- #

print("== python dunders stay literal ==")

# ``__init__`` used to render as ``init``: ``__x__`` was bold with no boundary
# check, so a dunder lost its underscores. These conversations are mostly about
# Python, so that showed up whenever a method name was mentioned in prose.
dunder_cases = [
    ("__init__", "__init__"),
    ("__slots__", "__slots__"),
    ("__name__", "__name__"),
    ("__main__", "__main__"),
    ("__file__", "__file__"),
    ("__dict__", "__dict__"),
    ("def __init__(self):", "def __init__(self):"),
    ('__slots__ = ("root",)', '__slots__ = ("root",)'),
    # Two dunders on one line: the text between them must not make both bold.
    ("__name__ == '__main__'", "__name__ == '__main__'"),
    ("__main__ and __file__", "__main__ and __file__"),
    ("x = obj.__class__", "x = obj.__class__"),
]
for source, expected in dunder_cases:
    got = plain(agent.render_markdown(source, color=False))
    check(f"dunder stays literal: {source}", got == expected, f"got={got!r}")

# Real ``__bold__`` must keep working -- the fix must not disable the marker.
for source, expected in [
    ("__bold text__", "bold text"),
    ("__重要__", "重要"),
    ("a __real bold__ b", "a real bold b"),
    ("__bold-with-dash__", "bold-with-dash"),
]:
    got = plain(agent.render_markdown(source, color=False))
    check(f"double underscore bold still works: {source}", got == expected, f"got={got!r}")

dbl_styled = agent.render_markdown("__bold text__", color=True)
check("__bold__ keeps its bold style", "\x1b[1m" in dbl_styled, repr(dbl_styled))


# --------------------------------------------------------------------------- #
# 2. Streaming output equals whole-block output for any chunk boundary
# --------------------------------------------------------------------------- #

print("== streamed == whole block ==")

SAMPLES = {
    "headings": "# H1\n\n## H2\n\ntext\n",
    "inline": "**bold** *italic* `code` ~~gone~~\n",
    "inline_nested_code": "工作区是 **`/home/u/proj`**。\n**`a`** 和 *`b`*\n",
    "dunder": "def __init__(self):\n    self.__slots__ = ...\n__name__ == '__main__'\n",
    "list": "- a\n- b\n  - nested\n1. one\n2. two\n",
    "quote_hr": "> quote\n\n---\n",
    "fence": "before\n```python\nprint(1)\n\nprint(2)\n```\nafter\n",
    "fence_lang_only": "```sh\n```\n",
    "unclosed_fence": "text\n```go\ncode here\n",
    "table": "| a | b |\n| --- | --- |\n| 1 | 2 |\n\nafter\n",
    "table_cjk": "| 名称 | 说明 |\n| --- | --- |\n| 笨笨 | 中文宽度对齐 |\n",
    "table_at_eof": "| a | b |\n| --- | --- |\n| 1 | 2 |",
    "table_escaped": "| f\\|oo |\n| --- |\n| b `\\|` az |\n",
    "table_mismatch": "| abc | def |\n| --- |\n| bar |\n",
    "table_ragged": "| a | b |\n| --- | --- |\n| 1 |\n| 1 | 2 | 3 |\nnext\n",
    "table_broken_by_list": "| a | b |\n| --- | --- |\n| 1 | 2 |\n- item\n",
    "table_no_pipe_row": "| abc | def |\n| --- | --- |\n| bar | baz |\nbar\n",
    "blank_runs": "a\n\n\n\nb\n\n",
    "leading_blanks": "\n\n\ntext\n",
    "no_trailing_newline": "line one\nline two",
    "only_table": "| a |\n| --- |\n| 1 |\n",
    "mixed": (
        "# t\n- x\n  - y\n1. n\n> q\n---\n`c` **b**\n\n"
        "```js\nvar a = 1;\n```\n| k |\n| --- |\n| v |\nend\n"
    ),
    # 公式：行内的、块级的、夹在文字中间的、以及未闭合的。
    "math_inline": "质能方程 $E = mc^2$ 与 $\\alpha_1$\n",
    "math_block": "前文\n\n$$\n\\sum_{i=1}^{n} i = \\frac{n(n+1)}{2}\n$$\n\n后文\n",
    "math_block_one_line": "$$E = mc^2$$\nafter\n",
    "math_mid_line": "伪距 $$\\rho = \\lVert r \\rVert$$ 结束\n",
    "math_unclosed": "$$\nx = 1\n",
    "math_aligned": "前文\n\n$$\n\\begin{aligned} x &= 1 \\\\ a + b &= 200 \\end{aligned}\n$$\n\n后文\n",
    "math_cases": "$$\nf = \\begin{cases} x^2 & x \\ge 0 \\\\ -x & x < 0 \\end{cases}\n$$\n",
}


def whole_block_lines(text, color):
    """What ``_print_markdown`` prints, minus the ``agent> `` prefix.

    ``_print_markdown`` renders the block, strips newlines at both ends and
    indents every line after the first by two spaces.
    """
    rendered = agent.render_markdown(text, color=color).strip("\n")
    lines = rendered.split("\n")
    out = [lines[0]]
    for line in lines[1:]:
        out.append(("  " + line) if line else "")
    return "\n".join(out)


def streamed(text, color, pieces):
    renderer = agent._StreamMarkdownRenderer(color=color)
    chunks = [renderer.feed(piece) for piece in pieces]
    chunks.append(renderer.finish())
    # The streamer terminates every line, while ``_print_markdown`` strips the
    # trailing newline; drop it so the two shapes are comparable.
    return "".join(chunks).rstrip("\n")


def chunkings(text):
    yield "per-char", [text[i:i + 1] for i in range(len(text))]
    yield "per-line", text.splitlines(keepends=True) or [text]
    for size in (2, 3, 5, 7, 13):
        yield f"size{size}", [text[i:i + size] for i in range(0, len(text), size)]
    rng = random.Random(1234)
    pieces, index = [], 0
    while index < len(text):
        step = rng.randint(1, 6)
        pieces.append(text[index:index + step])
        index += step
    yield "random", pieces
    yield "whole", [text]


mismatches = []
checked = 0
for sample_name, sample in SAMPLES.items():
    for color in (False, True):
        expected = whole_block_lines(sample, color)
        for chunk_name, pieces in chunkings(sample):
            checked += 1
            got = streamed(sample, color, pieces)
            if got != expected:
                mismatches.append((sample_name, color, chunk_name, expected, got))

check(f"streamed output equals whole block ({checked} combinations)", not mismatches, mismatches[:3])


# --------------------------------------------------------------------------- #
# 3. Streaming specifics: table waits for its end, interruption keeps text
# --------------------------------------------------------------------------- #

print("== streaming behaviour ==")

renderer = agent._StreamMarkdownRenderer(color=False)
first = renderer.feed("| a | b |\n| --- | --- |\n")
check("table header is withheld until the table ends", first == "", repr(first))
second = renderer.feed("| 1 | 2 |\n")
more = renderer.finish()
table_text = plain(first + second + more)
check("table appears once finished", "a │ b" in table_text and "1 │ 2" in table_text, repr(table_text))

renderer = agent._StreamMarkdownRenderer(color=False)
renderer.feed("first line\nsecond li")
tail = renderer.finish()
check("unterminated last line is flushed", "second li" in plain(tail), repr(tail))

renderer = agent._StreamMarkdownRenderer(color=False)
renderer.feed("```py\ncode")
tail = renderer.finish()
check("code survives interruption", "    code" in plain(tail), repr(tail))

renderer = agent._StreamMarkdownRenderer(color=False)
check("empty feed yields nothing", renderer.feed("") == "" and renderer.finish() == "")

# No cursor movement: this is why long replies cannot smear.
renderer = agent._StreamMarkdownRenderer(color=True)
body = "".join(
    renderer.feed(f"line {index} **bold**\n") for index in range(200)
) + renderer.finish()
check("streamed rendering never moves the cursor", "\x1b[" not in body.replace("\x1b[0m", "").replace("\x1b[1m", ""), "cursor escape found")


# --------------------------------------------------------------------------- #
# 4. CLI end to end: a terminal renders, a pipe stays raw Markdown
# --------------------------------------------------------------------------- #

print("== CLI end to end ==")

MARKDOWN = (
    "# 标题\n\n这是 **粗体** 和 `代码`。\n\n- 项目一\n- 项目二\n\n"
    "```python\nprint(1)\n```\n\n| 列 | 值 |\n| --- | --- |\n| a | 1 |\n\n> 引用\n"
)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) or b"{}"
        import json

        payload = json.loads(body)
        if payload.get("stream"):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "close")
            self.end_headers()
            # Small chunks land mid-token on purpose.
            for index in range(0, len(MARKDOWN), 3):
                event = json.dumps(
                    {"choices": [{"delta": {"content": MARKDOWN[index:index + 3]}, "index": 0}]},
                    ensure_ascii=False,
                )
                self.wfile.write(f"data: {event}\n\n".encode())
                self.wfile.flush()
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()
            return
        out = json.dumps({
            "choices": [{"message": {"role": "assistant", "content": MARKDOWN}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
        }).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)


server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
threading.Thread(target=server.serve_forever, daemon=True).start()
base = f"http://127.0.0.1:{server.server_port}/v1"

home = tempfile.mkdtemp(prefix="mdrender-")
env = dict(os.environ, HOME=home, BENBEN_CONFIG=os.path.join(home, "config.json"))
base_args = [
    sys.executable, AGENT, "--no-config", "--no-env",
    "--base-url", base, "--api-key", "k", "-m", "m", "--yes", "--stream", "hello",
]

# Pipe: not a terminal, so the raw Markdown goes out untouched.
piped = subprocess.run(base_args, text=True, encoding="utf-8", errors="replace",
                       capture_output=True, env=env, timeout=60)
check("piped stream keeps raw Markdown", "**粗体**" in piped.stdout and "`代码`" in piped.stdout, piped.stdout[-500:])
check("piped stream emits no ANSI", "\x1b[" not in piped.stdout, piped.stdout[-300:])

# Real pseudo-terminal: rendered. Windows has no pty, so this part is skipped
# there and only the piped checks above apply.
if pty is not None:
    master, slave = pty.openpty()
    proc = subprocess.Popen(
        base_args,
        stdin=slave, stdout=slave, stderr=slave,
        env=dict(env, TERM="xterm-256color", COLUMNS="100", LINES="40"),
        close_fds=True,
    )
    os.close(slave)
    collected = b""
    while True:
        ready, _, _ = select.select([master], [], [], 30)
        if not ready:
            break
        try:
            piece = os.read(master, 65536)
        except OSError:
            break
        if not piece:
            break
        collected += piece
    proc.wait(timeout=30)
    os.close(master)
    terminal = collected.decode("utf-8", "replace")
    visible = plain(terminal)

    check("terminal stream renders bold", "**" not in terminal, terminal[-400:])
    check("terminal stream renders inline code", "`" not in terminal, terminal[-400:])
    check("terminal stream styles the heading", "\x1b[1m" in terminal, terminal[-400:])
    check("terminal stream draws the table", "│" in visible, visible[-400:])
    check("terminal stream uses bullets", "•" in visible, visible[-400:])
    check("terminal stream indents code", "    print(1)" in visible, visible[-400:])
    check("terminal stream keeps the prefix", "agent> " in visible, visible[-400:])
    check(
        "table renders aligned after the stream ends",
        "列 │ 值" in visible and "a  │ 1" in visible,
        visible[-400:],
    )
else:
    print("skip  terminal rendering checks (no pty on this platform)")

server.shutdown()

print()
if failures:
    print(f"{len(failures)} failed: {failures}")
    sys.exit(1)
print("all markdown rendering checks passed")
