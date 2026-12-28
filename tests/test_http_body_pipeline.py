# http_request 正文管道：读全 → select → 去噪 → 限幅。
#
# 以前是「先按字节截断，再 select」，于是最常用的一件事（从大 JSON 里取
# 一个字段）直接报 cannot select from a truncated response；select 用在
# 非 JSON 上只给一句 JSON selection failed: Expecting value；大 HTML 被
# 一两百 KB 的 SVG/样式冲掉，正文一个字都看不到。
#
# Run: python3 tests/test_http_body_pipeline.py
from __future__ import annotations

import importlib.util
import json
import os
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
AGENT = ROOT / "benben-agent.py"
failures = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else f" {detail}"))
    if not cond:
        failures.append(name)


_saved_home = os.environ.get("HOME")
_home = tempfile.mkdtemp(prefix="benben-http-pipe-")
os.environ["HOME"] = _home
spec = importlib.util.spec_from_file_location("agent_http_pipe", AGENT)
mod = importlib.util.module_from_spec(spec)
sys.argv = ["benben-agent.py"]
spec.loader.exec_module(mod)
# 模块级常量在 import 时就定型了（用的是真实的 HOME），改成临时目录。
mod.SESSION_DIR = os.path.join(_home, ".benben-agent")
mod.SESSIONS_DIR = os.path.join(mod.SESSION_DIR, "sessions")
mod.OUTPUT_OFFLOAD_DIR = os.path.join(mod.SESSION_DIR, "tmp")
mod.WORKSPACES_FILE = os.path.join(mod.SESSION_DIR, "workspaces.json")

BIG_JSON = json.dumps({
    "assets": [{"name": f"file-{i}.zip", "size": i * 1000, "url": f"https://x/{i}"}
               for i in range(9000)],
}).encode()
SMALL_HTML = b"<html><body><script>var keep = 1;</script><p>small</p></body></html>"
BIG_HTML = (
    "<html><head><style>" + "body{color:red}" * 20000 + "</style>"
    "<script>" + "var x=1;" * 20000 + "</script></head><body>"
    + "<svg><path d='M0 0'/></svg>" * 3000
    + "<h1>Download .NET</h1><p>real content here</p></body></html>"
).encode()
MARKDOWN = b"# Title\n\nsome markdown text\n"
# 中文：480000 字节、160000 字符。超过 100k 字符但只有 480KB 字节。
CHINESE = ("中文测试" * 40000).encode("utf-8")


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        if self.path == "/big.json":
            body, ctype = BIG_JSON, "application/json"
        elif self.path == "/page.html":
            body, ctype = BIG_HTML, "text/html; charset=utf-8"
        elif self.path == "/small.html":
            body, ctype = SMALL_HTML, "text/html; charset=utf-8"
        elif self.path == "/chinese":
            body, ctype = CHINESE, "text/plain; charset=utf-8"
        elif self.path == "/chinese-short":
            body, ctype = ("中文测试" * 10000).encode("utf-8"), "text/plain; charset=utf-8"
        elif self.path == "/broken.json":
            body, ctype = b'{"data": [1, 2,,]}', "application/json"
        else:
            body, ctype = MARKDOWN, "text/markdown; charset=utf-8"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):  # noqa: D102
        pass


srv = HTTPServer(("127.0.0.1", 0), Handler)
threading.Thread(target=srv.serve_forever, daemon=True).start()
base = f"http://127.0.0.1:{srv.server_port}"

ws = mod.Workspace(tempfile.mkdtemp(prefix="http-pipe-ws-"))
ws.session_uuid = "sess0001"


def call(**kwargs):
    return ws.http_request(**kwargs)


def error_of(**kwargs):
    try:
        call(**kwargs)
    except mod.ToolError as exc:
        return str(exc)
    return ""


print("== 1. select 的诊断 ==")
msg = error_of(url=base + "/readme.md", select="none")
check("select on a non-JSON body names the content type",
      "text/markdown" in msg and "select only works on JSON" in msg, msg)
check("the non-JSON error says how to proceed", "drop select" in msg, msg)
check("the non-JSON error shows what the body starts with", "# Title" in msg, msg)

msg = error_of(url=base + "/big.json", select="assets[0].nope")
check("a missing field lists the ones that exist",
      "no field 'nope'" in msg and "name, size, url" in msg, msg)
check("the path in the error is written without a stray dot",
      "assets[0] has no field" in msg and "assets.[0]" not in msg, msg)

msg = error_of(url=base + "/big.json", select="assets[99999].name")
check("an out-of-range index says how many items there are",
      "out of range" in msg and "9000 item" in msg, msg)

msg = error_of(url=base + "/big.json", select="assets.name")
check("a non-array index error reads sensibly", "select:" in msg, msg)

msg = error_of(url=base + "/big.json", select="assets[0]name")
check("a malformed path still points at the syntax", "use field paths" in msg, msg)

msg = error_of(url=base + "/broken.json", select="data[0]")
check("broken JSON says it is not valid JSON",
      "only works on a valid JSON response" in msg and "Expecting value" in msg, msg)

print("== 2. select 先于限幅（以前这个 case 直接失败）==")
out = call(url=base + "/big.json", select="assets[0].name")
check("select works on a JSON body bigger than the char budget",
      '"file-0.zip"' in out, out[:200])
check("only the selected field comes back",
      "assets" not in out and len(out) < 400, out[:200])
out = call(url=base + "/big.json", select="assets[*].name")
check("select [*] still expands to every name",
      '"file-0.zip"' in out and '"file-8999.zip"' in out, out[:120])
check("select [*] output over budget is trimmed with a pointer",
      "read_file" in out and len(out) < 101_000, len(out))

print("== 3. 大 HTML 先去噪 ==")
out = call(url=base + "/page.html")
check("the real content of an oversized page is visible",
      "real content here" in out, out[-300:])
check("script/style/svg noise is gone", "<svg" not in out and "color:red" not in out,
      out[:200])
check("a cleaned note reports what was stripped",
      "[cleaned]" in out and "svg" in out and "script" in out, out[-260:])
check("the cleaned page fits in the budget with no truncation note",
      "[truncated]" not in out, out[-260:])

out = call(url=base + "/small.html")
check("a small page is NOT cleaned (the markup is often what was wanted)",
      "var keep = 1" in out and "[cleaned]" not in out, out[:200])

print("== 4. 超过预算：落盘 + 头尾 + 指针 ==")
BIG_JSON_CHARS = len(BIG_JSON.decode())
out = call(url=base + "/big.json")
check("an oversized JSON body is not dumped whole", len(out) < 101_500, len(out))
check("the offload note states the omitted count and the total",
      f"({BIG_JSON_CHARS - 100_000} 字符省略，输出 {BIG_JSON_CHARS} 字符已存到" in out,
      out[-400:])
check("the JSON incompleteness warning is still there",
      "JSON is incomplete" in out, out[-400:])
check("the body points at read_file for the rest", "read_file(path=" in out, out[-400:])
offload_dir = os.path.join(mod.OUTPUT_OFFLOAD_DIR, "sess0001")
saved = os.listdir(offload_dir) if os.path.isdir(offload_dir) else []
check("the body was written under the session namespace", bool(saved), saved)
root_files = [n for n in os.listdir(mod.OUTPUT_OFFLOAD_DIR)
              if os.path.isfile(os.path.join(mod.OUTPUT_OFFLOAD_DIR, n))]
check("nothing landed in the shared bucket", not root_files, root_files)
if saved:
    stored = [Path(offload_dir, n).read_text(encoding="utf-8") for n in saved]
    check("the saved file holds the complete body", BIG_JSON.decode() in stored,
          [len(s) for s in stored])
    check("the model can read the saved file back",
          "file-0.zip" in ws.read_file(path=os.path.join(offload_dir, saved[0]), limit=2))

print("== 5. max_chars ==")
out = call(url=base + "/big.json", max_chars=300)
check("max_chars caps the excerpt",
      f"({BIG_JSON_CHARS - 300} 字符省略，输出 {BIG_JSON_CHARS} 字符已存到" in out,
      out[-300:])
check("max_chars keeps the pointer to the file", "read_file(path=" in out, out[-300:])
head_plus_tail = out.split("--- body ---", 1)[1]
check("a 300-char budget really returns ~300 body chars",
      len(head_plus_tail) < 1400, len(head_plus_tail))
out = call(url=base + "/big.json", max_chars=10_000_000)
check("max_chars is clamped to the ceiling",
      f"({BIG_JSON_CHARS - 100_000} 字符省略" in out, out[-300:])
msg = error_of(url=base + "/big.json", max_chars="lots")
check("a non-integer max_chars is rejected", "max_chars must be an integer" in msg, msg)

print("== 6. 预算是按字符算的（以前拿字节比字符）==")
out = call(url=base + "/chinese")
check("a 160k-char Chinese body is truncated at 100k chars, not 33k",
      "(60000 字符省略，输出 160000 字符已存到" in out, out[-300:])
check("the status line still reports bytes",
      "480000 bytes" in out.split("\n", 1)[0], out[:120])
# 40000 个汉字 = 120000 字节，但只有 40000 字符：按字符预算不该截。
out = call(url=base + "/chinese-short")
check("a body over the byte budget but under the char budget is not truncated",
      "[truncated]" not in out, out[-200:])
check("its body is complete", len(out.split("--- body ---\n", 1)[1]) == 40000,
      len(out.split("--- body ---\n", 1)[1]))

print("== 7. 读取上限（字节）==")
saved_cap = mod.HTTP_MAX_READ_BYTES
try:
    mod.HTTP_MAX_READ_BYTES = 1000
    out = call(url=base + "/big.json")
    check("the read cap is stated once (status line), not repeated in the notes",
          "byte read cap" not in out, out[-400:])
    msg = error_of(url=base + "/big.json", select="assets[0].name")
    check("select refuses a body that could not be read whole",
          "exceeded the 1000 byte read cap" in msg and "select needs the whole body" in msg, msg)
    exact = call(url=base + "/readme.md")
    check("a body right at the cap is not reported as cut",
          "read cap" not in exact, exact[-200:])
    # 读过上限时：状态行不能把"读了多少"当成"响应体多大"报出去。
    check("the status line reports the declared size, not the capped one",
          "617679 bytes (read stopped at 1000)" in out.split("\n", 1)[0], out[:160])
    # 这里 text 只有 1000 字符，还不到正文预算，所以不落盘、也就没有文件指针。
    check("a read-capped body under the excerpt budget is not offloaded",
          "已存到" not in out, out[-300:])
finally:
    mod.HTTP_MAX_READ_BYTES = saved_cap

print("== 7b. 真的超过 10MB 的响应 ==")
huge = (b'{"pad":"' + b"x" * 1000 + b'"}\n') * 12000   # ~12MB


class HugeHandler(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        # 客户端读够 10MB 就断开，这里的写入会半路报错；那正是被测行为。
        try:
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(huge)))
            self.end_headers()
            self.wfile.write(huge)
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        self.close_connection = True

    def log_message(self, *args):  # noqa: D102
        pass


huge_srv = HTTPServer(("127.0.0.1", 0), HugeHandler)
huge_srv.handle_error = lambda *a, **k: None
threading.Thread(target=huge_srv.serve_forever, daemon=True).start()
started = time.monotonic()
out = call(url=f"http://127.0.0.1:{huge_srv.server_port}/huge")
elapsed = time.monotonic() - started
check("a 12MB body does not hang or blow up the response",
      elapsed < 30 and len(out) < 102_000, f"{elapsed:.1f}s / {len(out)}")
check("the response says how much was read vs the real size",
      "12132000 bytes (read stopped at 10000000)" in out.split("\n", 1)[0], out[:200])
check("both the read cap and the excerpt budget are reported",
      "(read stopped at 10000000)" in out and "字符省略" in out, out[:200] + out[-500:])
check("the saved file is flagged as incomplete", "下面这个文件里也缺这一段" in out, out[-500:])
check("the shell wording is not used for an HTTP body",
      "进程输出" not in out and "重定向到工作区文件" not in out, out[-500:])
check("the note names what was too big (an HTTP response body)",
      "HTTP 响应体超过" in out, out[-500:])
check("the limit is stated in bytes, not the character cap the shell uses",
      "10000000 字节硬上限" in out and "字符硬上限" not in out, out[-500:])
huge_srv.shutdown()

print("== 8. 去噪是对数线性的（回溯正则会在这些输入上卡死）==")
started = time.monotonic()
cleaned, note = mod._strip_html_noise("<div>" + "<script>" * 50000)
elapsed = time.monotonic() - started
check("many unclosed script tags do not hang the scanner", elapsed < 2.0, f"{elapsed:.2f}s")
check("the unclosed tag swallows the rest, like a browser does", cleaned == "<div>", cleaned[:80])
cleaned, note = mod._strip_html_noise("<p>" + "hello " * 100000)
check("plain text comes back unchanged", cleaned.endswith("hello hello "), len(cleaned))
cleaned, note = mod._strip_html_noise("<svgfoo>x</svgfoo><svg>y</svg>")
check("a tag that merely starts with svg is not svg", "<svgfoo>" in cleaned, cleaned)
check("the note says how much was removed", "markup noise" in note, note)
# 自闭合的内联图标（`<svg class="icon"/>`）在页面上很常见。去找 `</svg>` 会把
# 后面的正文整段吞掉——正文才是要取的东西。
cleaned, note = mod._strip_html_noise('<p>a</p><svg class="icon" width="10"/><p>KEEP</p>')
check("a self-closing svg does not swallow the rest of the page", "KEEP" in cleaned, cleaned)
cleaned, note = mod._strip_html_noise("<svg/><svg/><p>KEEP</p>")
check("several self-closing svgs are all dropped, body kept", cleaned == "<p>KEEP</p>", cleaned)
# `text.lower()` 会给某些字符长出字符来（"İ".lower() == "i̇"），之后的下标
# 全部错位、切出来的正文直接损坏。所以扫描不能用 lower() 的下标。
cleaned, note = mod._strip_html_noise("İ" + "<script>a</script>" + "KEEP")
check("case folding that changes length does not shift the cuts",
      cleaned == "İKEEP", cleaned)
cleaned, note = mod._strip_html_noise("<script>var s='İ';</script>KEEP")
check("the same inside a script block", cleaned == "KEEP", cleaned)

print("== 9. offload_note 的 budget ==")
small = "x" * 500
check("text under the budget comes back untouched",
      mod.offload_note(small, "ns9", budget=1000) == small)
big = "".join(str(i % 10) for i in range(5000))
excerpt = mod.offload_note(big, "ns9", budget=1000)
check("a budgeted excerpt is about that long", len(excerpt) < 2000, len(excerpt))
check("the excerpt states the omitted count", "字符省略" in excerpt, excerpt[:200])
check("the default budget still applies when none is given",
      mod.offload_note(big, "ns9") == big, "5000 chars is under 20000")

print("== 10. 落盘文件按年龄清理 ==")
offload_root = mod.OUTPUT_OFFLOAD_DIR
os.makedirs(os.path.join(offload_root, "deadsess"), exist_ok=True)
os.makedirs(os.path.join(offload_root, "oldsess"), exist_ok=True)
old = os.path.join(offload_root, "old.out")
new = os.path.join(offload_root, "new.out")
old_ns = os.path.join(offload_root, "deadsess", "old.out")
new_ns = os.path.join(offload_root, "deadsess", "new.out")
old_alone = os.path.join(offload_root, "oldsess", "old.out")
for path in (old, new, old_ns, new_ns, old_alone):
    Path(path).write_text("x", encoding="utf-8")
stamp = time.time() - 40 * 86400
for path in (old, old_ns, old_alone):
    os.utime(path, (stamp, stamp))
removed = mod.prune_offload_files(30)
check("shared-bucket and per-session files past the window are removed",
      not os.path.exists(old) and not os.path.exists(old_ns), removed)
check("recent files are kept",
      os.path.exists(new) and os.path.exists(new_ns), removed)
check("empty session directories are rmdir'd",
      not os.path.exists(os.path.join(offload_root, "oldsess")), removed)
check("a session directory holding a recent file is kept",
      os.path.isdir(os.path.join(offload_root, "deadsess")), removed)
check("the removal count is reported", removed >= 2, removed)
check("retention=0 means never clean", mod.prune_offload_files(0) == 0)

pruned = mod.prune_data_retention({"trace_days": 30})
check("prune_data_retention covers offloads now", "offloads" in pruned, sorted(pruned))
check("the retention summary reports a count", isinstance(pruned["offloads"], int), pruned["offloads"])
# 真让它删一个：0 也是 int，上面那两条不能证明它真在看目录。
stale_offload = os.path.join(offload_root, "stale.out")
Path(stale_offload).write_text("x", encoding="utf-8")
os.utime(stale_offload, (stamp, stamp))
again = mod.prune_data_retention({"trace_days": 30})
check("prune_data_retention really removes an old offload file",
      again["offloads"] >= 1 and not os.path.exists(stale_offload), again["offloads"])

print("== 11. schema ==")
schema = next(t for t in mod.tool_schemas(ws) if t["function"]["name"] == "http_request")
props = schema["function"]["parameters"]["properties"]
check("max_chars is exposed to the model", props.get("max_chars", {}).get("type") == "integer",
      props.get("max_chars"))
check("the select description says it runs before truncation",
      "before any truncation" in props["select"]["description"], props["select"]["description"])
check("the description mentions HEAD for a size check",
      "HEAD" in schema["function"]["description"], schema["function"]["description"])
check("the description mentions the offload pointer",
      "read_file" in schema["function"]["description"], schema["function"]["description"])

srv.shutdown()
os.environ["HOME"] = _saved_home or ""

print()
if failures:
    print(f"FAILURES: {len(failures)}: " + "; ".join(failures))
    raise SystemExit(1)
print("all http body pipeline checks passed")
