"""检查上下文占用的实时显示：Web 端右上角指示器 + CLI 提示符百分比。

之前上下文百分比只显示在 Web 端侧边栏的 model-info 里，而且只在整轮
done 之后由 /api/runtime 刷新一次，流式过程中看不到上下文在涨。

现在从每次模型调用后的 usage 事件里解析 context=，实时更新输入框右上角
的指示器。CLI 端保持原样（用 /context、/status 查看）。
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


text = AGENT.read_text(encoding="utf-8")

# ---------- 静态检查：接线是否正确 ----------
check("ctx-meter element exists", 'id="ctx-meter"' in text)
# 任务中心按钮与用量条之间还有一格 #tc-mini（面板收起时的实时简报），
# 顺序仍是 按钮 → 简报 → 用量条，用量条依旧贴右。
check('ctx-meter shares the task bar', bool(re.search(
    r'<div id="tc-bar">\s*<button [^>]*id="tc-open"[^>]*>[^<]*</button>\s*'
    r'(?:<span id="tc-mini"[^>]*></span>\s*)?<span id="ctx-meter"',text)))
check(
    "status bar keeps its plain text usage",
    '<div id="status" role="status" aria-live="polite"></div>' in text,
    "statusEl.textContent 有 90 多处调用，指示器不能放进 #status",
)
css = re.search(r"\.ctx-meter \{([^}]*)\}", text)
check("ctx-meter has css", css is not None)
if css:
    body = css.group(1)
    check('ctx-meter pushed to right', 'margin-left:auto' in body, body[:160])
    check("ctx-meter is right-aligned", "text-align: right" in body, body[:160])
    check('ctx-meter sits above the textarea',
          0 <= text.find('id="composer"') < text.find('id="ctx-meter"') < text.find('id="input"'), body[:160])
check("warn style targets ctx segment only",
      ".ctx-meter.warn .seg-ctx {" in text)
check("danger style targets ctx segment only",
      ".ctx-meter.danger .seg-ctx {" in text)
check("segment colours defined",
      ".ctx-meter .seg-inputs {" in text
      and ".ctx-meter .seg-hit {" in text
      and ".ctx-meter .seg-ctx {" in text)
check("narrow-screen rule hides inputs group",
      bool(re.search(r'@container \(max-width: \d+px\)\s*\{\s*\.ctx-meter \.seg-inputs[^{}]*\{\s*display:\s*none',text)))
check("no hover tooltip in code",
      'ctxMeterEl.removeAttribute("title")' in text)

# 缩进不写死：这段代码被挪过位置，行首空格数会变。
# 分支体用"下一个 else if (event.type" 作边界，避免非贪婪吃到内层 }。
delta = re.search(
    r'else if \(event\.type === "usage_live"\) \{(.*?)else if \(event\.type',
    text, re.S,
)
check("usage_live event handled", delta is not None)
if delta:
    body = delta.group(1)
    check("usage_live uses structured data first",
          "renderContextMeter(event.data)" in body, body[:260])
    check("usage_live falls back to parsing text",
          "renderUsageMeter(event.text)" in body, body[:260])
    check("usage_live stays out of the transcript",
          "addLine" not in body, body[:200])

delta_full = re.search(
    r'else if \(event\.type === "usage"\) \{(.*?)else if \(event\.type',
    text, re.S,
)
check("final usage event still logged", delta_full is not None)
if delta_full:
    body = delta_full.group(1)
    check("final usage also feeds meter", "renderUsageMeter" in body, body[:200])
    # 整轮结束的用量要落进对话流，但走的是 .usage-line 小字行（不是 .tool
    # 卡片）：深底 + 边框 + 粗竖线比正文还抢眼。
    check("final usage appended to transcript",
          "addUsageLine(event.text)" in body, body[:200])

check("usage_live emitted per model call",
      'report("usage_live"' in text)
check("usage_live carries a structured snapshot",
      'usage_snapshot())' in text)
check("web layer forwards structured events",
      "emit_data=emit_data" in text and "def emit_data(" in text)
check("usage_live excludes total",
      "format_usage(include_total=False)" in text)
check("cli ignores usage_live",
      'elif kind == "usage_live":' in text)


check("renderModelInfo feeds the meter",
      "renderContextMeter(context)" in text)

# ---------- 行为检查（node 跑页面里的真实函数） ----------
node = shutil.which("node")
if node is None:
    print("skip web meter runtime (node not found)")
else:
    scripts = re.findall(r"<script>\n(.*?)\n</script>", text, re.S)
    check("at least one inline script", len(scripts) >= 1, len(scripts))
    js = scripts[-1]
    runner = tempfile.mkdtemp(prefix="ctx-meter-")
    runner_path = str(Path(runner) / "run.js")
    Path(runner_path).write_text(
        """
const fs = require("fs");
const vm = require("vm");
const js = fs.readFileSync(process.argv[2], "utf8");

function mkClassList() {
  const s = new Set();
  return {
    add(c) { s.add(c); }, remove(c) { s.delete(c); },
    toggle(c, v) {
      if (v === undefined) { s.has(c) ? s.delete(c) : s.add(c); }
      else { v ? s.add(c) : s.delete(c); }
      return s.has(c);
    },
    contains(c) { return s.has(c); },
    dump() { return [...s].sort(); },
  };
}
function el() {
  const e = {
    id: "", value: "", textContent: "", innerText: "",
    hidden: false, checked: false, disabled: false, open: false,
    scrollTop: 0, scrollHeight: 0, clientHeight: 0,
    children: [], childNodes: [], dataset: {},
    // 真实浏览器里 style 是 CSSStyleDeclaration，主题色卡用 setProperty。
    style: { _v: {}, setProperty(k, v) { this._v[k] = v; },
             getPropertyValue(k) { return this._v[k] || ""; },
             removeProperty(k) { delete this._v[k]; } },
    addEventListener() {}, removeEventListener() {},
    appendChild(c) { return c; }, append() {}, prepend() {}, remove() {},
    setAttribute() {}, getAttribute: () => null, removeAttribute() {},
    querySelector: () => el(), querySelectorAll: () => [],
    closest: () => null, contains: () => false,
    focus() {}, blur() {}, click() {},
    insertAdjacentHTML() {}, scrollIntoView() {},
  };
  // innerHTML 赋值要同步出来的纯文本，方便断言用 textContent 读；
  // 同时留一份原始 HTML（buildMeterLabel 会插分段 span）。
  let _html = "";
  Object.defineProperty(e, "innerHTML", {
    get() { return _html; },
    set(v) {
      _html = String(v);
      e.textContent = _html.replace(/<[^>]*>/g, "");
    },
    configurable: true,
  });
  e.classList = mkClassList();
  return e;
}
const meter = el();
const sandbox = {
  console, setTimeout, clearTimeout,
  setInterval: () => 0, clearInterval: () => {},
  fetch: () => new Promise(() => {}),
  location: { search: "?token=t", href: "" },
  localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
  document: {
    getElementById: (id) => (id === "ctx-meter" ? meter : el()),
    querySelector: () => el(), querySelectorAll: () => [],
    createElement: () => el(), createDocumentFragment: () => el(),
    addEventListener: () => {}, body: el(), hidden: false,
    // 主题切换脚本会读 documentElement.dataset
    documentElement: { dataset: {} },
  },
  window: { addEventListener() {}, removeEventListener() {},
            matchMedia: () => ({ matches: false, addEventListener() {} }) },
  navigator: { clipboard: {} },
  requestAnimationFrame: (f) => setTimeout(f, 0),
  performance: { now: () => Date.now() },
  AbortController, TextDecoder, URLSearchParams, JSON, Math, Date,
  alert() {}, confirm: () => false, prompt: () => null,
};
const ctx = vm.createContext(sandbox);
vm.runInContext(js, ctx, { filename: "benben-web.js" });

const out = { parsed: [], rendered: [] };
// 样本必须与后端 format_usage 的真实输出一致（字段名 in:/cached:/new:/hit:/ctx:）。
// 早先这里是 last: input=... context=... —— 后端早已改成冒号形式，
// 前后端一起错，所以测试一直是绿的，界面上却一个数字都不动。
for (const line of [
  "[usage] in:1000 cached:800 new:200 hit:80% | ctx:4%(12345/256000)",
  "[usage] ctx:5%(~5000/100000)",
  "[usage] in:100 cached:60 new:40 hit:60%",
]) {
  out.parsed.push(ctx.parseUsageContext(line));
}
// 后端拼好的完整 usage 行（含 total）走 renderUsageMeter
for (const line of [
  "[usage] in:232488 cached:230912 new:1576 hit:99% | ctx:23%(232835/1000000)",
  "[usage] in:1 cached:0 new:1 hit:0% | ctx:72%(72000/100000) | total: 3x in:9 hit:0% out:5 tokens:14",
  "[usage] in:1 cached:0 new:1 hit:0% | ctx:5%(~5000/100000)",
]) {
  meter.classList = mkClassList();
  meter.hidden = false;
  meter.innerHTML = "";
  meter.title = "";
  ctx.renderUsageMeter(line);
  out.live = out.live || [];
  out.live.push({
    text: meter.textContent,
    html: meter.innerHTML,
    classes: meter.classList.dump(),
    title: meter.title,
  });
}
for (const c of [
  { tokens: 12000, window: 100000, percent: 12 },
  { tokens: 70000, window: 100000, percent: 70 },
  { tokens: 95000, window: 100000, percent: 95 },
  { tokens: 5000, window: 100000, percent: 5, estimated: true },
  { tokens: 5000, window: 0 },
]) {
  meter.classList = mkClassList();
  meter.hidden = false;
  meter.innerHTML = "";
  meter.title = "";
  ctx.renderContextMeter(c);
  out.rendered.push({
    text: meter.textContent,
    html: meter.innerHTML,
    hidden: meter.hidden,
    classes: meter.classList.dump(),
    title: meter.title,
  });
}
fs.writeFileSync(process.argv[3], JSON.stringify(out), "utf8");
""",
        encoding="utf-8",
    )
    Path(str(Path(runner) / "benben-web.js")).write_text(js, encoding="utf-8")
    # 结果走文件而不是 stdout：Windows 下 stdout 管道要跨一道编码，
    # 解码偏了就会把非 ASCII 的分隔符 "·" 换成 U+FFFD，导到
    # “只有那一条断言失败、其它 ASCII 断言全过” 的偶发假失败。
    out_path = Path(runner) / "out.json"
    result = subprocess.run(
        [
            node,
            runner_path,
            str(Path(runner) / "benben-web.js"),
            str(out_path),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
    )
    if result.returncode != 0 or not out_path.exists():
        check(
            "meter runner executes",
            False,
            (result.stdout + result.stderr)[-1200:] or "no output file",
        )
    else:
        out = json.loads(out_path.read_text(encoding="utf-8"))
        parsed = out["parsed"]
        check("parse context line", parsed[0] == {
            "estimated": False, "tokens": 12345, "window": 256000, "percent": 4,
        }, parsed[0])
        check("parse estimated context", parsed[1] == {
            "estimated": True, "tokens": 5000, "window": 100000, "percent": 5,
        }, parsed[1])
        check("parse ignores line without context", parsed[2] is None, parsed[2])

        live = out.get("live") or []
        check("live meter shows hit rate",
              live and "hit:99%" in live[0]["text"], live[:1])
        check("live meter shows context percent",
              live and "ctx:23%" in live[0]["text"], live[:1])
        check("live meter shows input details",
              live and "in:232k" in live[0]["text"]
              and "cached:231k" in live[0]["text"], live[:1])
        check("live meter stays compact",
              live and len(live[0]["text"]) <= 100, live[:1])
        check("live meter drops total",
              live and "total:" not in live[0]["text"], live[:1])
        check("live meter separates segments",
              live and "·" in live[0]["html"], live[:1])
        check("live meter warns at 72%",
              "warn" in live[1]["classes"], live[1:2])
        check("live meter has no tooltip",
              not live[1].get("title"), live[1:2])
        check("live meter marks estimates",
              "estimate" in (live[2]["classes"] if len(live) > 2 else []), live[2:])

        rendered = out["rendered"]
        check("12% plain", "ctx:12%" in rendered[0]["text"]
              and rendered[0]["classes"] == [], rendered[0])
        check("70% warns",
              rendered[1]["classes"] == ["warn"], rendered[1])
        check("95% danger",
              rendered[2]["classes"] == ["danger"], rendered[2])
        check("estimated marked",
              rendered[3]["classes"] == ["estimate"], rendered[3])
        check("no window hides meter",
              rendered[4]["hidden"] is True and rendered[4]["text"] == "", rendered[4])

print()
if failures:
    print("FAILURES: %s" % ", ".join(str(f) for f in failures))
    raise SystemExit(1)
print("all context meter checks passed")
