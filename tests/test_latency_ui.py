"""Web latency meter and thinking block status/timing."""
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
check("latency meter removed from composer", 'id="latency-meter"' not in text)
check("latency meter css removed", ".latency-meter" not in text)
check("thinking label is active", "思考中…" in text)
check("thinking label is complete", "已思考" in text)
check("history thinking branch exists", 'message.role === "thinking"' in text)

node = shutil.which("node")
if node is None:
    print("skip web latency runtime (node not found)")
else:
    scripts = re.findall(r"<script>\n(.*?)\n</script>", text, re.S)
    check("at least one inline script", len(scripts) >= 1, len(scripts))
    js = scripts[-1]
    names = [
        "formatLatencyValue", "stopLatencyTimer", "clearLatencyMeter",
        "renderLatencyMeter", "applyLatencyData", "ensureLatencyTimer",
        "updateLatencyFromEvent", "finishLatencyMeter",
        "thinkingChars",
        "updateThinkingSummary", "stopThinkingTimer", "ensureThinkingTimer",
        "beginStreamThinking",
        "appendStreamThinking", "finishStreamThinking", "endStreamThinking",
        "addThinkingBlock",
    ]
    pieces = []
    for name in names:
        match = re.search(r"^function %s\(.*?\n^\}" % re.escape(name), js, re.S | re.M)
        if match is None:
            failures.append(f"function {name}")
            continue
        pieces.append(match.group(0))
    check("extracted latency/thinking helpers", not failures, failures[:5])

    harness = r"""
function classList() {
  const s = new Set();
  return {
    add(c) { s.add(c); }, remove(c) { s.delete(c); },
    toggle(c, v) { if (v === undefined) { s.has(c) ? s.delete(c) : s.add(c); }
                   else { v ? s.add(c) : s.delete(c); } },
    contains(c) { return s.has(c); }, dump() { return [...s].sort(); },
  };
}
function el() {
  return {
    className: "", textContent: "", title: "", hidden: false,
    children: [], dataset: {}, __durationMs: undefined,
    classList: classList(),
    appendChild(c) { this.children.push(c); return c; },
  };
}
const logEl = el();
const sessionPanes = new Map();
let curPaneKey = null;
let historyFragment = null;
function scrollLog() {}
let fakeNow = 1000;
const Date = { now: () => fakeNow };
let nextTimer = 1;
const intervals = new Map();
function setInterval(fn) { const id = nextTimer++; intervals.set(id, fn); return id; }
function clearInterval(id) { intervals.delete(id); }
function tick(ms) { fakeNow += ms; for (const fn of intervals.values()) fn(); }
const latencyMeterEl = el();
let latencyState = {};
let latencyThinkingStartedAt = null;
let latencyThinkingActive = false;
let latencyTimer = null;
let streamThinkingEl = null;
let streamThinkingBody = null;
let streamThinkingSummary = null;
let streamThinkingStartedAt = null;
let streamThinkingActive = false;
let streamThinkingTimer = null;
const document = { createElement: () => el() };
"""

    driver = r"""
const out = {};
clearLatencyMeter();
out.initiallyHidden = latencyMeterEl.hidden;
updateLatencyFromEvent({ thinking_ttft_ms: 120, thinking_active: true });
out.activeText1 = latencyMeterEl.textContent;
out.activeClass = latencyMeterEl.classList.contains("active");
tick(400);
out.activeText2 = latencyMeterEl.textContent;
updateLatencyFromEvent({
  thinking_duration_ms: 900, thinking_active: false, thinking_complete: true,
  content_ttft_ms: 1100,
});
out.doneText = latencyMeterEl.textContent;
out.doneActive = latencyMeterEl.classList.contains("active");
out.timerCleared = latencyTimer === null;

clearLatencyMeter();
beginStreamThinking();
out.thinkingStart = streamThinkingSummary.textContent;
appendStreamThinking("想");
tick(500);
out.thinkingLive = streamThinkingSummary.textContent;
finishStreamThinking(1200);
out.thinkingDone = streamThinkingSummary.textContent;
out.thinkingTimerCleared = streamThinkingTimer === null;
tick(500);
finishStreamThinking();
out.thinkingDoneStable = streamThinkingSummary.textContent;
const beforeResume = logEl.children.length;
updateLatencyFromEvent({ thinking_duration_ms: 1200, thinking_active: false, thinking_complete: true });
appendStreamThinking("再想");
out.thinkingResumed = streamThinkingSummary.textContent;
out.thinkingSameBlock = logEl.children.length === beforeResume;
finishStreamThinking(1800);
out.thinkingResumeDone = streamThinkingSummary.textContent;
endStreamThinking();
out.thinkingCleared = streamThinkingEl === null;

historyFragment = null;
addThinkingBlock("旧思考", 1500, 250);
const block = logEl.children[logEl.children.length - 1];
out.historySummary = block.children[0].textContent;
out.historyTitle = block.children[0].title;
out.historyBody = block.children[1].textContent;
// 时长分档：一分钟以内写秒，再往上一律换 分/秒、小时/分
// （以前 68.4 秒 writable 成 `68.4s`、一小时写成 `3725.0s`）。
out.spans = [
  999, 1400, 59600, 60000, 68400, 120000, 125000, 3725000,
].map(ms => formatLatencyValue(ms));
console.log(JSON.stringify(out));
"""

    runner = tempfile.mkdtemp(prefix="latency-ui-")
    runner_path = str(Path(runner) / "run.js")
    Path(runner_path).write_text(
        "\n\n".join(pieces) + "\n" + harness + "\n" + driver,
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
        check("latency ui runner executes", False, (result.stdout + result.stderr)[-1500:])
    else:
        out = json.loads(result.stdout)
        check("latency meter starts hidden", out["initiallyHidden"] is True, out)
        check("latency shows thinking ttft", "思考首字 120ms" in out["activeText1"], out)
        check("latency is active", out["activeClass"] is True, out)
        check("latency live duration updates", "思考中" in out["activeText2"] and "400ms" in out["activeText2"], out)
        check("latency shows thinking done", "已思考 900ms" in out["doneText"], out)
        check("latency shows content ttft", "首字 1.1s" in out["doneText"], out)
        check("latency stops active class", out["doneActive"] is False, out)
        check("latency timer cleared", out["timerCleared"] is True, out)
        check("thinking starts active", out["thinkingStart"].startswith("思考中…"), out)
        check("thinking live duration updates", "思考中… 500ms" in out["thinkingLive"], out)
        check("thinking finish shows duration and chars", out["thinkingDone"] == "已思考 1.2s · 1 字", out)
        check("thinking timer cleared", out["thinkingTimerCleared"] is True, out)
        check("finished duration is not recomputed", out["thinkingDoneStable"] == "已思考 1.2s · 1 字", out)
        check("thinking can resume", out["thinkingResumed"].startswith("思考中…"), out)
        check("resume reuses the same block", out["thinkingSameBlock"] is True, out)
        check("resumed thinking completes", out["thinkingResumeDone"] == "已思考 1.8s · 3 字", out)
        check("thinking block cleared", out["thinkingCleared"] is True, out)
        check("history thinking summary", out["historySummary"] == "已思考 1.5s · 3 字", out)
        check("history thinking ttft title", out["historyTitle"] == "思考首字 250ms", out)
        check("history thinking body", out["historyBody"] == "旧思考", out)
        want_spans = ["999ms", "1.4s", "59.6s", "1 分钟", "1 分 8 秒", "2 分钟", "2 分 5 秒", "1 小时 2 分"]
        check("duration spans are human friendly", out["spans"] == want_spans, out["spans"])

print()
if failures:
    print("FAILURES: %s" % ", ".join(failures))
    raise SystemExit(1)
print("all latency UI checks passed")
