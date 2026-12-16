"""压缩统计必须传到浏览器：WebSession.compact 的返回值 + /api/compact 回包。

回归的 bug：点压缩后状态栏显示「已压缩：undefined 条 → undefined 条」。
数字算得没错，但在两处被丢掉了：

  WebSession.compact 调用 compact_history 只取副作用，返回值直接扔了；
  /api/compact 只序列化 {session, messages}，前端读的字段压根不在 JSON 里。

这条测试同时守住「算得对」和「送得到」：
  - compact_history 的 stats 字段齐全且方向正确；
  - WebSession.compact 返回 (stats, view) 而不是只有 view；
  - Web 端 /api/compact 的 JSON 里这些字段都是数字，不是 null；
  - 前端格式化遇到缺字段时不吐出 undefined。

Run: python tests/test_compact_stats_web.py
"""
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

home = tempfile.mkdtemp(prefix="compact-stats-")
os.environ["HOME"] = home
os.environ["USERPROFILE"] = home
os.environ["BENBEN_CONFIG"] = os.path.join(home, "config.json")
os.environ["BENBEN_HOME"] = home

spec = importlib.util.spec_from_file_location("agent", str(ROOT / "benben-agent.py"))
agent = importlib.util.module_from_spec(spec)
spec.loader.exec_module(agent)

failures = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else f" {detail}"))
    if not cond:
        failures.append(name)


class SummaryHandler(BaseHTTPRequestHandler):
    """假的 Chat Completions 端点，只负责回一段摘要。"""

    calls = []

    def log_message(self, *args):
        pass

    def do_POST(self):
        raw = self.rfile.read(int(self.headers["Content-Length"]))
        SummaryHandler.calls.append(json.loads(raw))
        body = json.dumps({
            "choices": [{
                "message": {
                    "role": "assistant",
                    "content": "## 目标\n测试摘要\n## 已完成\n无",
                },
                "finish_reason": "stop",
            }],
            "usage": {"prompt_tokens": 7, "completion_tokens": 3, "total_tokens": 10},
        }).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


summary_server = HTTPServer(("127.0.0.1", 0), SummaryHandler)
threading.Thread(target=summary_server.serve_forever, daemon=True).start()
fake_client = agent.ChatClient(
    f"http://127.0.0.1:{summary_server.server_port}/v1", "", "m",
    timeout=5, max_retries=0,
)

STAT_KEYS = [
    "before_total",
    "after_messages",
    "before_messages",
    "kept_messages",
    "before_tokens",
    "after_tokens",
]


def build_messages(turns=6):
    messages = [{"role": "system", "content": "SYS"}]
    for index in range(1, turns + 1):
        messages.append({"role": "user", "content": f"第{index}轮问题" + "详细内容" * 40})
        messages.append({"role": "assistant", "content": f"第{index}轮回答" + "详细内容" * 40})
    return messages


# ------------------------------------------------------------ compact_history

print("== compact_history 算出来的统计 ==")
workspace = agent.Workspace(tempfile.mkdtemp(prefix="compact-ws-", dir=home))
messages = build_messages()
disk = agent.create_session("m", workspace.root)
disk.log(messages)
stats = agent.compact_history(fake_client, messages, disk, 2, context_window=128000)

for key in STAT_KEYS:
    check(f"stats 有 {key}", isinstance(stats.get(key), int), stats)
check("before_total > after_messages",
      stats["before_total"] > stats["after_messages"], stats)
check("before_tokens > after_tokens",
      stats["before_tokens"] > stats["after_tokens"], stats)
check("summary 非空", bool(stats.get("summary")), stats.get("summary"))

# ------------------------------------------------------- WebSession.compact

print("\n== WebSession.compact 返回 (stats, view) ==")


class StubCounter:
    def invalidate(self):
        pass


session = agent.WebSession.__new__(agent.WebSession)
session._lock = threading.Lock()
session._messages = build_messages()
session._disk_session = agent.create_session("m", workspace.root)
session._disk_session.log(session._messages)
session._token_counter = StubCounter()
session._messages_revision = 0

returned = session.compact(fake_client, 2, 128000)
check("返回是二元组", isinstance(returned, tuple) and len(returned) == 2, type(returned))
compact_stats, view = returned
check("第一个是 stats dict", isinstance(compact_stats, dict), type(compact_stats))
check("第二个是 view list", isinstance(view, list), type(view))
check(
    "stats 里带着 before_total",
    isinstance(compact_stats.get("before_total"), int),
    compact_stats,
)

# ---------------------------------------------------------- /api/compact

print("\n== /api/compact 回包字段 ==")

server_proc = None
try:
    # 用本地假模型当 provider：压缩要真实调用一次模型来产摘要，
    # 不能连外网也不能要凭据。SummaryHandler 已经在上面起好了。
    model_base = f"http://127.0.0.1:{summary_server.server_port}/v1"
    log_path = os.path.join(home, "web.log")
    log_handle = open(log_path, "w", encoding="utf-8")
    server_proc = subprocess.Popen(
        [
            sys.executable,
            str(ROOT / "benben-agent.py"),
            "--web",
            "--web-token",
            "--port",
            "0",
            "--host",
            "127.0.0.1",
            "--no-shell",
            "--plain",
            "--base-url",
            model_base,
            "--api-key",
            "k",
            "-m",
            "fake-model",
        ],
        stdout=log_handle,
        stderr=log_handle,
        env=dict(os.environ),
    )

    url = None
    for _ in range(200):
        log_handle.flush()
        with open(log_path, encoding="utf-8") as reader:
            text = reader.read()
        match = re.search(r"http://\S+\?token=[\w-]+", text)
        if match:
            url = match.group(0)
            break
        time.sleep(0.1)
    check("web server started", url is not None, text[-300:] if not url else "")

    if url:
        base = url.split("?", 1)[0].rstrip("/")
        token = url.split("?token=", 1)[1]

        def call(method, path, payload=None):
            data = json.dumps(payload).encode() if payload is not None else None
            headers = {"X-Token": token}
            if data:
                headers["Content-Type"] = "application/json"
            request = urllib.request.Request(
                base + path, data=data, headers=headers, method=method
            )
            try:
                with urllib.request.urlopen(request, timeout=30) as resp:
                    return resp.status, json.loads(resp.read().decode() or "{}")
            except urllib.error.HTTPError as exc:
                return exc.code, json.loads(exc.read().decode() or "{}")

        status, created = call("POST", "/api/new", {"workspace": workspace.root})
        session_id = created.get("session")
        check("新建会话", status == 200 and bool(session_id), created)

        if session_id:
            # 用真实的一轮对话把历史灌进这一格，再打压缩接口。
            # 不去碰服务端内部的 registry：跨进程拿不到同一个对象，
            # 而压缩接口要的正是服务端自己那份 WebSession。
            # 走真实的 /api/chat 顺带也验证了会话能正常跑起来。
            history_ok = False
            for index in range(6):
                status, _ = call(
                    "POST",
                    "/api/chat",
                    {"session": session_id, "message": f"第{index + 1}轮" + "内容" * 60},
                )
                if status != 200:
                    break
            else:
                history_ok = True
            check("对话历史已建立", history_ok, status)

            status, body = call(
                "POST", "/api/compact", {"session": session_id, "keep": 1}
            )
            check("compact 返回 200", status == 200, body)

            if status == 200:
                for key in STAT_KEYS:
                    check(
                        f"回包 {key} 是数字",
                        isinstance(body.get(key), int)
                        and not isinstance(body.get(key), bool),
                        body,
                    )
                check(
                    "回包 before_total 不为 0（说明真的算了）",
                    body.get("before_total", 0) > 0,
                    body,
                )
                check("回包 summary 是字符串", isinstance(body.get("summary"), str), body)
                check(
                    "回包 messages 是列表",
                    isinstance(body.get("messages"), list),
                    type(body.get("messages")),
                )
                check(
                    "回包里 dropped 是数字",
                    isinstance(body.get("dropped"), int),
                    body,
                )

                raw = json.dumps(body)
                check(
                    "回包里没有 null 统计字段",
                    '"before_total": null' not in raw,
                    raw[:300],
                )
finally:
    if server_proc is not None:
        server_proc.terminate()
        try:
            server_proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            server_proc.kill()

# -------------------------------------------------------- 前端格式化片段

print("\n== 前端格式化不吐 undefined ==")
source = agent.WEB_HTML
function = re.search(r'async function compactContext\(keep\) \{.*?\n\}', source, re.S)
check("找到 compactContext", function is not None)
if function:
    body = function.group(0)
    start = body.index("const stat =")
    end = body.index("loadSessions();")
    callback = body[body.index("const note ="):body.index("  try {", body.index("const note ="))]
    snippet = callback + body[start:end]
    script = """
function fmt(data, active=true) {
  const pane = {}, key = 'A', curPaneKey = active ? key : 'B';
  let status = 'unchanged';
  const setSessionStatus = text => { status = text; };
""" + snippet + """
  if (status !== (active ? pane.statusNote : 'unchanged')) throw Error('wrong session');
  return pane.statusNote;
}
const cases = [
  ["完整", {before_total: 12, after_messages: 5, before_tokens: 2033,
           after_tokens: 704, summary: "abc"}],
  ["缺 tokens", {before_total: 12, after_messages: 3, summary: "abc"}],
  ["全缺", {}],
  ["null", {before_total: null, after_messages: null, before_tokens: null,
            after_tokens: null}],
];
for (const [label, data] of cases) {
  const text = fmt(data);
  if (text !== fmt(data, false)) throw Error(label);
  console.log(text);
}
"""
    js_path = os.path.join(home, "fmt.js")
    with open(js_path, "w", encoding="utf-8") as handle:
        handle.write(script)
    # node 一律输出 UTF-8；不指定 encoding 时 subprocess 会用 locale 的默认
    # 编码（中文 Windows 是 GBK），解码线程会在中文输出上抛 UnicodeDecodeError
    # 并让 stdout 保持 None——测试于是报 "'NoneType' has no attribute 'strip'"。
    completed = subprocess.run(
        ["node", js_path], capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=60,
    )
    check("node 跑通", completed.returncode == 0, (completed.stderr or "")[:400])
    lines = [line for line in (completed.stdout or "").strip().split("\n") if line]
    check("四种情况都有输出", len(lines) == 4, lines)
    for line in lines:
        check(f"没有 undefined: {line!r}", "undefined" not in line, line)
    if len(lines) == 4:
        check("完整输入带条数和 tokens",
              "12 条 → 5 条" in lines[0] and "2033 → 704" in lines[0], lines[0])
        check("缺 token 时只报条数",
              "12 条 → 3 条" in lines[1] and "tokens" not in lines[1], lines[1])
        check("全缺或 null 时只写已压缩", lines[2:] == ["已压缩", "已压缩"], lines[2:])

summary_server.shutdown()
shutil.rmtree(home, ignore_errors=True)

print()
if failures:
    print(f"FAILURES: {len(failures)}")
    for name in failures:
        print("  - " + name)
    sys.exit(1)
print("all checks passed")
