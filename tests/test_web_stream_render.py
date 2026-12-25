"""检查 Web 端流式输出期间是否在增量渲染 Markdown。

历史行为：appendStreamDelta 只用 textContent 拼纯文本，要等 finishStreamBubble
才调一次 renderMarkdown，所以流式过程中看到的是一堆裸露的 `**` `#` `|`。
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
    print("skip web streaming test (node not found)")
    print()
    print("FAILURES: none")
    raise SystemExit(0)

text = AGENT.read_text(encoding="utf-8")
scripts = re.findall(r"<script>\n(.*?)\n</script>", text, re.S)
check("at least one inline script", len(scripts) >= 1, len(scripts))
js = scripts[-1]

# 抽出流式相关函数与所需常量/辅助函数
wanted_funcs = [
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
    "scrollLog", "pinLogBottom", "watchLogLayout",
    "updateScrollButton", "scheduleAutoScroll",
    "atLogBottom",
    "beginStreamBubble",
    "appendMarkdownNodes",
    "paintStreamBubble",
    "flushStreamRender",
    "cancelStreamRender",
    "appendStreamDelta",
    "finishStreamBubble",
    "addMarkdown",
    "parseMessageDate",
    "pad2",
    "formatMessageTime",
    "formatMessageFullTime",
    "appendMessageTime",
    "endStreamThinking",
]
wanted_consts = [
    "STREAM_RENDER_INTERVAL",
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
wanted_lets = [
    "streamBubble", "streamText", "streamRenderTimer",
    "streamLastRender", "streamRenderedText", "streamThinkingEl",
    "historyFragment", "autoScrollFrame", "autoScrollTarget", "streamRenderedHtml",
]

pieces = []


def extract_const(source, name):
    """取一条顶层 ``const X = ...;``，按括号深度扫，跳过字符串里的括号与分号。

    MATH_* 常量是跨行的对象/Set，用单行正则取不到。
    """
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


for name in wanted_consts:
    found = extract_const(js, name)
    if found is None:
        failures.append(f"const {name}")
        continue
    pieces.append(found)

for name in wanted_lets:
    match = re.search(r"^let %s = .*?;$" % re.escape(name), js, re.M)
    if match is None:
        failures.append(f"let {name}")
        continue
    pieces.append(match.group(0))

for name in wanted_funcs:
    match = re.search(r"^function %s\(.*?\n^\}" % re.escape(name), js, re.S | re.M)
    if match is None:
        failures.append(f"function {name}")
        continue
    pieces.append(match.group(0))

check("extracted streaming helpers", not failures, failures[:5])

# 记录 bubble 的 innerHTML，并模拟 DOM / 计时器
HARNESS = r"""
const logEl = {
  children: [],
  _t: "",
  set textContent(v) { this._t = v; this.children.length = 0; },
  get textContent() { return this._t; },
  appendChild(el) { this.children.push(el); return el; },
  get scrollHeight() { return 0; },
  set scrollTop(v) {},
  get scrollTop() { return 0; },
};
let autoScroll = true;
const logResize = null; // Node has no layout engine. Real observation is tested in Chrome.
function requestAnimationFrame(callback) { return setImmediate(callback); }
const bubbles = [];
// 假 DOM 的节点模型：innerHTML 赋值把一整段 HTML 变成一个“片段节点”，
// 节点的移动/摘除就是数组里的增删（真实浏览器里是解析出来的元素节点）。
function makeHtmlNode(html) {
  return {
    _html: String(html), parentNode: null,
    matches() { return false; },
    remove() { if (this.parentNode && this.parentNode.removeChild) this.parentNode.removeChild(this); },
  };
}
function makeBubble(tag) {
  const b = { className: "", children: [], dataset: {}, parentNode: null, _text: "",
    classList: { contains: name => b.className.split(/\s+/).includes(name) },
    set innerHTML(v) {
      b.children.length = 0;
      const node = makeHtmlNode(v);
      node.parentNode = b;
      b.children.push(node);
    },
    get innerHTML() {
      return b.children.map((c) => (c && c._html !== undefined ? c._html : "")).join("");
    },
    set textContent(v) { b._text = "TEXT:" + v; b.children.length = 0; },
    get textContent() { return b._text || b.innerHTML; },
    get firstChild() { return b.children.length ? b.children[0] : null; },
    appendChild(c) {
      if (c && c.parentNode && c.parentNode.removeChild) c.parentNode.removeChild(c);
      b.children.push(c); c.parentNode = b; return c;
    },
    removeChild(c) {
      const i = b.children.indexOf(c);
      if (i >= 0) b.children.splice(i, 1);
      c.parentNode = null; return c;
    },
    get lastElementChild() { return b.children.length ? b.children[b.children.length - 1] : null; },
    querySelector(selector) {
      // appendMessageTime 只在真实 DOM 里找末段（比较 class/属性）；
      // 这个假 bubble 没有结构化子节点，找不到就当没有。
      return null;
    },
    matches() { return false; } };
  if (tag !== "time") bubbles.push(b);
  return b;
}
const document = { createElement: (tag) => makeBubble(tag) };

// 可控时钟
let fakeNow = 0;
const RealDate = globalThis.Date;
function Date(...args) {
  return args.length ? new RealDate(...args) : new RealDate(fakeNow);
}
Date.now = () => fakeNow;
const timers = [];
const setTimeout = (fn, ms) => { const id = timers.length; timers.push({ fn, at: fakeNow + ms, id }); return id; };
const clearTimeout = (id) => { const t = timers.find((x) => x.id === id); if (t) t.cancelled = true; };
function advance(ms) {
  fakeNow += ms;
  for (const t of timers) {
    if (!t.cancelled && t.at <= fakeNow) { t.cancelled = true; t.fn(); }
  }
}
"""

DRIVER = r"""
const out = {};
out.interval = STREAM_RENDER_INTERVAL;

// --- 场景1：分片到达后是否出现渲染后的 HTML ---
fakeNow = 0;
beginStreamBubble();
const chunks = ["## 标题\n\n", "这是**加粗", "文字**和`代码`。\n\n", "- 第一项\n", "- 第二项\n"];
for (const c of chunks) { appendStreamDelta(c); advance(STREAM_RENDER_INTERVAL + 1); }
out.midStreamHtml = streamBubble ? streamBubble.innerHTML : null;
out.midStreamHasStrong = /<strong>/.test(out.midStreamHtml || "");
out.midStreamHasHeading = /<h2>/.test(out.midStreamHtml || "");
out.midStreamHasList = /<ul>|<li>/.test(out.midStreamHtml || "");
out.midStreamLeakedStars = /\*\*/.test(out.midStreamHtml || "");

// --- 场景2：渲染次数受节流限制，不是每个 chunk 都渲染 ---
fakeNow = 0;
beginStreamBubble();
let paints = 0;
const realPaint = paintStreamBubble;
paintStreamBubble = function () { paints += 1; return realPaint(); };
for (let k = 0; k < 100; k++) { appendStreamDelta("x"); advance(2); }
paintStreamBubble = realPaint;
out.chunksSent = 100;
out.rendersDuringStream = paints;
out.throttled = paints > 0 && paints < 100;

// --- 场景3：结束时内容完整（不丢字） ---
fakeNow = 0;
beginStreamBubble();
const b3 = streamBubble;
const full = "## 结束\n\n最终**内容**完整。\n";
for (const ch of full) { appendStreamDelta(ch); advance(1); }
finishStreamBubble();
out.finalHtml = b3.innerHTML;
out.finalHasStrong = /<strong>内容<\/strong>/.test(out.finalHtml || "");
out.finalHasHeading = /<h2>/.test(out.finalHtml || "");

// --- 场景4：finish 时传了完整文本，应以完整文本为准 ---
fakeNow = 0;
beginStreamBubble();
const b4 = streamBubble;
appendStreamDelta("残缺");
finishStreamBubble("完整**版本**");
out.overrideHtml = b4.innerHTML;
out.overrideUsesFull = /<strong>版本<\/strong>/.test(out.overrideHtml || "");

// --- 场景5：cancelStreamRender 后旧定时器不再写入 ---
fakeNow = 0;
beginStreamBubble();
const b5 = streamBubble;
appendStreamDelta("首帧");
const firstHtml = b5.innerHTML;
appendStreamDelta("**未完");
cancelStreamRender();
advance(1000);
out.afterCancelHtml = b5.innerHTML;
out.afterCancelIsText = firstHtml === renderMarkdown('首帧') && out.afterCancelHtml === firstHtml;

// --- 场景6：长回复分片，记录实际渲染次数，并确认冻结块不重建 ---
fakeNow = 10000;
beginStreamBubble();
const longBubble = streamBubble;
let paints6 = 0;
paintStreamBubble = function () { paints6 += 1; return realPaint(); };
const chunk = '**正文** ' + '测试'.repeat(75) + '\n\n';
let firstFrozen = null;
for (let k = 0; k < 240; k++) {
  appendStreamDelta(chunk);
  advance(20);
  if (!firstFrozen && longBubble.children.length) firstFrozen = longBubble.children[0];
}
advance(500);
out.longWrites = paints6;
const paintsBeforeFinish = paints6;
finishStreamBubble();
out.finishWrites = paints6 - paintsBeforeFinish;
paintStreamBubble = realPaint;
out.frozenNodeKept = !!firstFrozen && longBubble.children[0] === firstFrozen;
out.frozenNodes = longBubble.children.length;
out.longMatches = longBubble.innerHTML === renderMarkdown(chunk.repeat(240));
beginStreamBubble();
appendStreamDelta('新回复');
out.immediate = streamBubble.innerHTML === renderMarkdown('新回复');

console.log(JSON.stringify(out));
"""

runner = tempfile.mkdtemp(prefix="web-stream-")
runner_path = str(Path(runner) / "run.js")
Path(runner_path).write_text(
    "\n\n".join(pieces) + "\n" + HARNESS + "\n" + DRIVER, encoding="utf-8"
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
    check("streaming runner executes", False, (result.stdout + result.stderr)[-1500:])
else:
    out = json.loads(result.stdout)
    print('长回复 HTML 写入次数:', out['longWrites'], '收尾额外写入:', out['finishWrites'])
    check('长回复最终内容与一次渲染相同', out['longMatches'])
    check('长回复合并更多分片', 1 < out['longWrites'] < 60, out['longWrites'])
    check('冻结块节点不重建', out.get('frozenNodeKept') is True, out.get('frozenNodes'))
    check('冻结块按渲染批次累积，不是每片段一个节点',
          1 < out.get('frozenNodes', 0) < 240, out.get('frozenNodes'))
    check('相同正文收尾不重复写入', out['finishWrites'] == 0)
    check('新气泡首帧立即显示', out['immediate'])
    check("stream render interval is sane",
          0 < out["interval"] <= 200, out["interval"])
    check("mid-stream renders heading", out["midStreamHasHeading"], out["midStreamHtml"])
    check("mid-stream renders bold", out["midStreamHasStrong"], out["midStreamHtml"])
    check("mid-stream renders list", out["midStreamHasList"], out["midStreamHtml"])
    check("mid-stream has no leaked **", not out["midStreamLeakedStars"], out["midStreamHtml"])
    check("rendering is throttled, not per-chunk",
          out["throttled"], f"{out['rendersDuringStream']} renders for {out['chunksSent']} chunks")
    check("final render keeps bold", out["finalHasStrong"], out["finalHtml"])
    check("final render keeps heading", out["finalHasHeading"], out["finalHtml"])
    check("finish(fullText) overrides partial stream", out["overrideUsesFull"], out["overrideHtml"])
    check("cancel stops pending paint", out["afterCancelIsText"], out["afterCancelHtml"])

# 静态检查：appendStreamDelta 里不能再出现直接把纯文本塞给 textContent 的写法
delta_body = re.search(r"^function appendStreamDelta\(.*?\n^\}", js, re.S | re.M)
check("appendStreamDelta extracted", delta_body is not None)
if delta_body:
    body = delta_body.group(0)
    check("appendStreamDelta no longer sets raw textContent",
          "textContent = streamText" not in body, body[:400])
    check("appendStreamDelta triggers markdown paint",
          "flushStreamRender" in body or "paintStreamBubble" in body, body[:400])

print()
if failures:
    print("FAILURES: %s" % ", ".join(str(f) for f in failures))
    raise SystemExit(1)
print("all streaming checks passed")
