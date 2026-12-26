"""检查 Web 端 Markdown 渲染器对常见语法的处理。

重点是“行内语法跨行内代码边界”这类曾经出错的情况：`renderInline` 早期实现
先按反引号把文本切成几段再分别处理，导致 **a `b` c** 这种强调里含行内代码的
写法永远配不上对，星号会原样漏到页面上。
"""
from pathlib import Path
import json
import re
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
AGENT = ROOT / "benben-agent.py"
failures = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else f" {detail}"))
    if not cond:
        failures.append(name)


node = shutil.which("node")
if node is None:
    print("skip web markdown runtime (node not found)")
    print()
    print("FAILURES: none")
    raise SystemExit(0)

text = AGENT.read_text(encoding="utf-8")
scripts = re.findall(r"<script>\n(.*?)\n</script>", text, re.S)
check("at least one inline script", len(scripts) >= 1, len(scripts))

# 只抽 renderMarkdown 及其依赖（escapeHtml / safeImage / renderInline 等），
# 避免为了拿一个纯函数去桩整个页面。
js = scripts[-1]
wanted = [
    "escapeHtml",
    "safeImage",
    "splitInlineCode",
    "unescapeHtml",
    "renderMathML",
    "extractInlineMath",
    "renderInline",
    "tableCells",
    "isTableSeparator",
    "renderQuoteBody",
    "renderMarkdown",
]
const_names = [
    "INLINE_CODE_OPEN",
    "INLINE_CODE_CLOSE",
    "INLINE_MATH_OPEN",
    "INLINE_MATH_CLOSE",
    "MATH_SYMBOLS",
    "MATH_IDENTIFIERS",
    "MATH_FUNCTIONS",
    "MATH_BIGOPERATORS",
    "MATH_UNDER_OPERATORS",
    "MATH_ACCENTS",
    "MATH_ENVIRONMENTS",
    "MATH_ALIGNED_ENVIRONMENTS",
    "MATH_FENCES",
]


def extract_const(source, name):
    """取一条顶层 ``const X = ...;``，按括号深度扫，跳过字符串里的括号与分号。"""
    match = re.search(r"^const %s = " % re.escape(name), source, re.M)
    if match is None:
        return None
    index = match.end()
    depth = 0
    quote = ""
    while index < len(source):
        char = source[index]
        if quote:
            if char == "\\":
                index += 2
                continue
            if char == quote:
                quote = ""
            index += 1
            continue
        if char in "\"'`":
            quote = char
            index += 1
            continue
        if char in "{[":
            depth += 1
        elif char in "}]":
            depth -= 1
        elif char == ";" and depth <= 0:
            return source[match.start():index + 1]
        index += 1
    return None


constants = []
for name in const_names:
    found = extract_const(js, name)
    if found is None:
        print(f"FAIL cannot extract const {name} from page script")
        failures.append(f"const {name}")
        continue
    constants.append(found)


blocks = []
for name in wanted:
    match = re.search(
        r"^function %s\(.*?\n^\}" % re.escape(name), js, re.S | re.M
    )
    if match is None:
        print(f"FAIL cannot extract {name} from page script")
        failures.append(f"extract {name}")
        continue
    blocks.append(match.group(0))

check("extracted all markdown helpers", len(blocks) == len(wanted), len(blocks))

CASES = [
    # (名称, 输入, 期望包含的片段, 期望不包含的片段)
    ("heading", "## 标题", ["<h2>标题</h2>"], []),
    ("bold", "**粗体**", ["<strong>粗体</strong>"], ["**"]),
    ("italic", "*斜体*", ["<em>斜体</em>"], []),
    ("bold italic", "***又粗又斜***", ["<strong><em>又粗又斜</em></strong>"], []),
    ("strikethrough", "~~删掉~~", ["<del>删掉</del>"], []),
    ("inline code", "用 `grep -n` 搜", ["<code>grep -n</code>"], []),
    ("unordered list", "- 一\n- 二", ["<ul>", "<li>一</li>"], ["- 一"]),
    ("ordered list", "1. 一\n2. 二", ["<ol>", "<li>一</li>"], []),
    ("blockquote", "> 引用", ["<blockquote>引用</blockquote>"], []),
    ("hr", "---", ["<hr>"], []),
    ("link", "[例子](https://example.com)", ['<a href="https://example.com"'], ["["]),
    ("image", "![图](https://example.com/a.png)", ["<img", "alt=\"图\""], []),
    ("code block", "```py\nprint(1)\n```", ["<pre><code", "lang-py"], []),
    ("table", "| A | B |\n| --- | --- |\n| 1 | 2 |",
     ["<table>", "<th", "<td"], ["| A |"]),
    ("html escaped", "<script>x</script>", ["&lt;script&gt;"], ["<script>"]),
    # 下面这些是本次修复的回归点
    ("bold containing code", "**数据会被 POST 到 `server` 渲染**",
     ["<strong>", "<code>server</code>", "</strong>"], ["**"]),
    ("italic containing code", "*斜体含 `code` 文字*",
     ["<em>", "<code>code</code>", "</em>"], []),
    ("strike containing code", "~~删掉 `code` 这段~~",
     ["<del>", "<code>code</code>", "</del>"], ["~~"]),
    ("bold italic containing code", "***又粗又斜 `x` 结尾***",
     ["<strong><em>"], ["***"]),
    ("link label is code", "[`antvis/GPT-Vis`](https://github.com/a/b)",
     ["<a href=", "<code>antvis/GPT-Vis</code>", "</a>"], ["[`"]),
    ("code adjacent to bold", "`a` **粗体** `b`",
     ["<code>a</code>", "<strong>粗体</strong>", "<code>b</code>"], []),
    ("quote with list", "> - 第一项\n> - 第二项",
     ["<blockquote>", "<ul>", "<li>第一项</li>", "</ul>", "</blockquote>"],
     ["&gt;", "- 第一项"]),
    ("quote with ordered list", "> 1. 一\n> 2. 二",
     ["<blockquote>", "<ol>", "<li>一</li>"], ["1. 一"]),
    ("quote plain text unchanged", "> 纯文本引用",
     ["<blockquote>纯文本引用</blockquote>"], ["<ul>"]),
    ("quote with inline syntax", "> 含 **粗体** 和 `代码`",
     ["<blockquote>", "<strong>粗体</strong>", "<code>代码</code>"], []),
    # ---- 公式（LaTeX → MathML）----
    ("inline math", "质能方程 $E = mc^2$",
     ['<math display="inline">', "<msup>", "<mn>2</mn>"], ["$E"]),
    ("inline math greek", "$\\rho = \\alpha$",
     ["<mi>ρ</mi>", "<mo>=</mo>", "<mi>α</mi>"], ["\\rho"]),
    ("inline math fraction", "$\\frac{a}{b} + \\sqrt{x}$",
     ["<mfrac>", "<msqrt>"], ["\\frac", "\\sqrt"]),
    ("inline math subscript kept", "$x_1 + y_2$", ["<msub>"], ["<em>"]),
    ("inline math star kept", "公式 $a*b*c$ 结尾", ["<math"], ["<em>"]),
    ("display math single line", "$$E = mc^2$$",
     ['<div class="math-block">', '<math display="block">'], ["$$"]),
    ("display math multi line", "$$\nx = 1\n$$",
     ['<div class="math-block">', "<mi>x</mi>"], ["$$"]),
    ("display math mid line", "伪距 $$\\rho$$ 公式",
     ["<math display=\"block\">", "<mi>ρ</mi>"], ["$$"]),
    ("math currency untouched", "价格 $5 到 $10 之间",
     ["$5 到 $10"], ["<math"]),
    ("math inside code span", "`$x$` 不渲染",
     ["<code>$x$</code>"], ["<math"]),
    ("math escaped dollar", "\\$x\\$ 不渲染", [], ["<math"]),
    ("math inside table", "| 符号 | 值 |\n| --- | --- |\n| $\\pi$ | 3.14 |",
     ["<table>", "<math", "<mi>π</mi>"], []),
    ("math inside quote", "> 引用里的 $a^2+b^2=c^2$",
     ["<blockquote>", "<math", "<msup>"], []),
    ("math inside list", "- 列表项 $\\frac{1}{2}$",
     ["<ul>", "<li>", "<mfrac>"], []),
    ("math inside heading", "## 标题 $\\alpha$", ["<h2>", "<mi>α</mi>"], []),
    # aligned 类环境要把 & 两侧对齐：偶列（等号左边）用 flex 推右，奇列左对齐。
    # Chrome 不认 columnalign、text-align 也只认 left，所以右列只能靠 flex。
    ("aligned env", "$$\\begin{aligned} x &= 1 \\\\ yy &= 2 \\end{aligned}$$",
     ["<mtable>", "<mtr>", "justify-content:flex-end", 'text-align:left',
      "<mrow>", "<mo>=</mo>"], []),
    ("align env", "$$\\begin{align} a &= b \\\\ cc &= d \\end{align}$$",
     ["<mtable>", "justify-content:flex-end"], []),
    ("matrix keeps centering", "$$\\begin{pmatrix} a & b \\\\ c & d \\end{pmatrix}$$",
     ["<mtable>", "<mtd><mi>a</mi></mtd>"], ["justify-content:flex-end"]),
    ("cases left aligned", "$$f = \\begin{cases} x & x \\ge 0 \\\\ -x & x < 0 \\end{cases}$$",
     ['<mtd style="text-align:left">'], ["justify-content:flex-end"]),
    # \underbrace / \overbrace：MathML Core 不做水平拉伸，花括号是 CSS 三段拼的，
    # 下标要再套一层 munder（不能退化成 msub，否则 n 挂在右下角）。
    # 花括号里那层 span 不能省：直接给 <mtext> 加 width:100%，Firefox 会算成
    # 基宽的两倍（花括号向两边伸出半个字长，真实会话里看到过）。
    ("underbrace", "$\\underbrace{a+b}_{n}$",
     ['class="math-brace"', "<munder>", '<span><i></i><i class="c"></i><i></i></span>'],
     ["underbrace"]),
    ("overbrace", "$\\overbrace{x+y}^{k}$",
     ['class="math-brace up"', "<mover>", '<span><i></i><i class="c"></i><i></i></span>'],
     ["overbrace"]),
    ("overset", "$\\overset{top}{X}$", ["<mover>", "<mi>X</mi>"], ["overset"]),
    ("underset", "$\\underset{bot}{Y}$", ["<munder>", "<mi>Y</mi>"], ["underset"]),
    # 括号高度：普通 ( ... ) 也要成对包成一个 mrow、一起拉伸。MathML Core 默认
    # 让括号在所在 mrow 里长高，可一旦某个括号成了 ^T 的底数（进了 msup）它就拉
    # 不了，于是同一对括号一高一矮：`(N-\hat N)^T` 的 `)` 比 `(` 矮一截。
    ("plain parens wrap in mrow", "$(N - \\hat{N})^{T}$",
     ['<msup><mrow><mo stretchy="true" fence="true">(',
      '<mo stretchy="true" fence="true">)</mo></mrow><mi>T</mi></msup>'], []),
    ("plain parens nested", "$(a+(b))^2$",
     ['<msup><mrow><mo stretchy="true" fence="true">(', '<mo stretchy="true" fence="true">)'],
     []),
    ("unpaired paren stays plain", "$(a]$",
     ['<mo stretchy="false">(</mo>'], ["fence=\"true\""]),
    # \left...\right 包一层 mrow：括号在那个 mrow 里拉伸，^T 挂在这个 mrow 上，
    # 两个括号一起拉，不会因为上标而只剩一半能拉。
    ("left right wraps in mrow", "$\\left(N - \\hat{N}\\right)^{T}$",
     ['<msup><mrow><mo stretchy="true" fence="true">(',
      '<mo stretchy="true" fence="true">)</mo></mrow><mi>T</mi></msup>'],
     ['stretchy="false">(']),
    ("left right nested", "$\\left( a + \\left[ b \\right] \\right)$",
     ['<mo stretchy="true" fence="true">(', '<mo stretchy="true" fence="true">[',
      '<mo stretchy="true" fence="true">]'], []),
    ("left right null delimiter", "$\\left\\{ x \\right.$",
     ['<mo stretchy="true" fence="true">{', "<mi>x</mi>"], ["fence=\"true\">."]),
    ("matrix parens still stretch", "$$\\begin{pmatrix} a \\\\ b \\end{pmatrix}$$",
     ['<mo stretchy="true">(', "<mtable>"], []),
]

runner = tempfile.mkdtemp(prefix="web-md-")
runner_path = str(Path(runner) / "run.js")
Path(runner_path).write_text(
    "\n\n".join(constants + blocks)
    + "\nconst CASES = " + json.dumps(CASES, ensure_ascii=False) + ";\n"
    + """
const out = [];
for (const [name, input, want, mustNot] of CASES) {
  let html;
  try {
    html = renderMarkdown(input);
  } catch (err) {
    out.push({ name, error: String(err) });
    continue;
  }
  const missing = want.filter((w) => !html.includes(w));
  const leaked = mustNot.filter((m) => html.includes(m));
  out.push({ name, html, missing, leaked });
}
console.log(JSON.stringify(out));
""",
    encoding="utf-8",
)

result = subprocess.run(
    [node, runner_path],
    capture_output=True,
    text=True,
    encoding="utf-8",
    errors="replace",
    timeout=60,
)
if result.returncode != 0:
    check("markdown runner executes", False, (result.stdout + result.stderr)[-1500:])
else:
    for row in json.loads(result.stdout):
        if row.get("error"):
            check(row["name"], False, row["error"])
        elif row["missing"]:
            check(row["name"], False, f"missing={row['missing']} html={row['html'][:200]}")
        elif row["leaked"]:
            check(row["name"], False, f"leaked={row['leaked']} html={row['html'][:200]}")
        else:
            check(row["name"], True)

# 占位符方案的一个前提：页面里不能出现裸露的 NUL 字符，否则会退化成只渲染行内代码
check("no raw NUL in page script", "\x00" not in js)

print()
if failures:
    print("FAILURES: %s" % ", ".join(failures))
    raise SystemExit(1)
print("all markdown checks passed")
