"""检查后台任务和 HTTP 请求这两个工具。

后台任务不是 v0.31.x 删掉的那套（follow 模式 + 实时推送 + Web 任务卡片，
1600 多行）。模型只需要三个原语：起、读尾部、停，所以这里只验证这三件事
以及防止泄漏的两个硬约束（数量上限、自动超时）。
"""
from __future__ import annotations

import json
import shutil
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
import importlib.util

ROOT = Path(__file__).resolve().parents[1]
AGENT = ROOT / "benben-agent.py"
failures = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else f" {detail}"))
    if not cond:
        failures.append(name)


spec = importlib.util.spec_from_file_location("agent_jobs_mod", AGENT)
mod = importlib.util.module_from_spec(spec)
sys.argv = ["benben-agent.py"]
spec.loader.exec_module(mod)

ws = mod.Workspace(tempfile.mkdtemp(prefix="benben-jobs-"))

try:
    print("== 工具注册 ==")
    names = [t["function"]["name"] for t in mod.TOOL_SCHEMAS]
    for tool in ("job_output", "job_cancel", "job_list", "http_request"):
        check(f"{tool} is exposed", tool in names, names)
    bg = next(
        (t for t in mod.TOOL_SCHEMAS if t["function"]["name"] == "run_command"), None
    )
    check("run_command accepts background",
          bg is not None and "background" in bg["function"]["parameters"]["properties"])

    print("\n== 后台任务：起、读、停 ==")
    # 命令要跨平台：Windows 的 shell 没有 sleep/seq，POSIX 的那些写法会
    # 直接报错，测的就不是后台任务本身了。
    if mod.os.name == "nt":
        emit_cmd = "1..3 | ForEach-Object { Write-Output \"line$_\"; Start-Sleep -Milliseconds 200 }"
        slow_cmd = "Start-Sleep -Seconds 30"
        many_cmd = "1..500 | ForEach-Object { Write-Output $_ }"
    else:
        emit_cmd = "for i in 1 2 3; do echo line$i; sleep 0.2; done"
        slow_cmd = "sleep 30"
        many_cmd = "seq 1 500"
    started = ws.run_command(
        emit_cmd,
        timeout_seconds=5,
        background=True,
    )
    check("start returns a job id", "started job-" in started, started[:80])
    job_id = started.split()[1]
    check("job_list shows it running", "running" in ws.job_list(), ws.job_list())
    # PowerShell 启动比 sh 慢，等它真的跑完再断言输出。
    deadline = time.time() + 15
    out = ""
    while time.time() < deadline:
        time.sleep(0.5)
        out = ws.job_output(id=job_id)
        if "exited" in out:
            break
    check("job_output has the output", "line1" in out and "line3" in out, out[:160])
    check("job_output reports status", "exited" in out, out[:120])
    time.sleep(0.3)
    constrained = ws.run_command(slow_cmd, timeout_seconds=5, background=True)
    slow_id = constrained.split()[1]
    cancelled = ws.job_cancel(id=slow_id)
    check("job_cancel kills it", "killed" in cancelled, cancelled)
    # 显示判定：killed 是 job_cancel 的成功结果，不能因为任务的 state 是
    # killed 就把它标成「工具失败」（Web 上那会显示红色 ✗，看着像调用失败）。
    _ev = getattr(ws, "_last_evidence", None)
    _job = ws.background_jobs.get(slow_id, ws._job_owner())
    if _job is not None:
        _status = {"name": "job_cancel", "ok": True, "state": _job.status(),
                   "exit_code": _job.returncode}
        check("job_cancel display is not a failure",
              (mod._tool_display(_status) or {}).get("ok") is True, mod._tool_display(_status))
        _out_status = {"name": "job_output", "ok": True, "state": "killed", "exit_code": -9}
        check("job_output display is not a failure",
              (mod._tool_display(_out_status) or {}).get("ok") is True,
              mod._tool_display(_out_status))
    # 对照：run_command 非零退出码仍然算失败（那才是真的看红 X）
    _fail = mod._tool_display({"name": "run_command", "ok": True, "state": "failed", "exit_code": 2})
    check("run_command non-zero exit still failed-looking", (_fail or {}).get("ok") is False, _fail)

    print("\n== tail 截断 ==")
    tail_job = ws.run_command(
        many_cmd, timeout_seconds=5, background=True
    ).split()[1]
    time.sleep(0.8)
    short = ""
    deadline = time.time() + 15
    while time.time() < deadline:
        short = ws.job_output(id=tail_job, tail_chars=100)
        if "500" in short:
            break
        time.sleep(0.5)
    check("tail_chars limits output", len(short) < 400, len(short))
    check("tail keeps the end", "500" in short, short[-80:])
    check("tail 按行边界收尾（不切半行）",
          short.split("---\n", 1)[1].split("\n", 1)[0].isdigit(),
          repr(short.split("---\n", 1)[1][:40]))

    # 行宽 40、尾部预算 100：字符切点必落在行中间，行对齐才看得出来。
    wide_job = ws.run_command(
        "for i in $(seq 1 40); do printf 'LINE_%03d ' $i; "
        "printf 'x%.0s' $(seq 1 31); echo; done; sleep 0.3",
        timeout_seconds=5, background=True,
    ).split()[1]
    time.sleep(0.9)
    wide_out = ""
    deadline = time.time() + 10
    while time.time() < deadline:
        wide_out = ws.job_output(id=wide_job, tail_chars=100)
        if "LINE_040" in wide_out:
            break
        time.sleep(0.3)
    wide_first = wide_out.split("---\n", 1)[1].split("\n", 1)[0]
    check("tail 行对齐：首行是完整的 LINE_NNN 行", wide_first.startswith("LINE_") and len(wide_first) == 40,
          repr(wide_first[:50]))

    print("\n== job_output 的 shell 输出卫生 ==")
    ansi_job = ws.run_command(
        "printf '\\033[31;1mBOOM\\033[0m\\nsecond\\n'; sleep 0.3",
        timeout_seconds=5, background=True,
    ).split()[1]
    time.sleep(0.9)
    ansi_out = ""
    deadline = time.time() + 10
    while time.time() < deadline:
        ansi_out = ws.job_output(id=ansi_job, wait_seconds=3)
        if "second" in ansi_out:
            break
        time.sleep(0.3)
    check("job_output 剥掉 ANSI 颜色码", "\x1b" not in ansi_out and "BOOM" in ansi_out,
          repr(ansi_out[-80:]))

    print("\n== 防泄漏：数量上限 ==")
    # 数量上限是“同时在跑”的上限，所以测之前必须先把之前的任务停干净。
    # 前面几段留下的任务在 POSIX 上早就退出了（不占槽位），在 Windows 上
    # PowerShell 起进程慢，可能还占着位置，于是这里第一次 run_command 就
    # 撞上限报错。跨平台的差异，测试自己得先清场。
    ws.background_jobs.stop_all()
    time.sleep(0.3)
    held = []
    for _ in range(mod.MAX_BACKGROUND_JOBS):
        result = ws.run_command(slow_cmd, timeout_seconds=5, background=True)
        held.append(result.split()[1])
    try:
        ws.run_command(slow_cmd, timeout_seconds=5, background=True)
        check("exceeding the job limit is refused", False, "no error raised")
    except mod.ToolError as exc:
        check("exceeding the job limit is refused",
              "already running" in str(exc), str(exc)[:120])
    ws.background_jobs.stop_all()
    time.sleep(0.3)
    statuses = ws.job_list()
    check("stop_all kills everything",
          "running" not in statuses, statuses[:200])
    check("stop_all records the exit status",
          "killed" in statuses, statuses[:200])

    print("\n== 防泄漏：自动超时 ==")
    old_timeout = mod.BACKGROUND_JOB_TIMEOUT
    mod.BACKGROUND_JOB_TIMEOUT = 0.5
    try:
        timeout_ws = mod.Workspace(tempfile.mkdtemp(prefix="benben-jobs-to-"))
        # 命令要跨平台：Windows 的 shell 没有 sleep，直接写死会启动失败，
        # 测的就不是“自动超时”而是“命令报错”了。
        if mod.os.name == "nt":
            timeout_cmd = "Start-Sleep -Seconds 60"
        else:
            timeout_cmd = "sleep 60"
        tid = timeout_ws.run_command(
            timeout_cmd, timeout_seconds=5, background=True
        ).split()[1]
        time.sleep(1.2)
        state = timeout_ws.job_output(id=tid)
        check("jobs are killed after the timeout", "timed out" in state, state[:120])
        timeout_ws.background_jobs.stop_all()
    finally:
        mod.BACKGROUND_JOB_TIMEOUT = old_timeout

    print("\n== 未知 id ==")
    try:
        ws.job_output(id="job-9999")
        check("unknown job id is rejected", False)
    except mod.ToolError as exc:
        check("unknown job id is rejected", "unknown job" in str(exc), str(exc)[:80])

    print("\n== job_list 并入 job_output ==")
    exposed = [t["function"]["name"] for t in mod.tool_schemas(ws)]
    check("job_list no longer exposed", "job_list" not in exposed, exposed)
    check("job_output still exposed", "job_output" in exposed)
    jo_schema = next(t for t in mod.tool_schemas(ws)
                     if t["function"]["name"] == "job_output")
    check("job_output id is optional",
          jo_schema["function"]["parameters"].get("required") == [],
          jo_schema["function"]["parameters"].get("required"))
    check("job_output description says omit id lists jobs",
          "Omit id to list" in jo_schema["function"]["description"],
          jo_schema["function"]["description"][:120])
    # 旧名字 job_list 仍可 dispatch（兼容），并返回与 job_output(id 省略) 同样的列表。
    listed = ws.dispatch("job_output", {})
    listed_empty = ws.dispatch("job_output", {"id": ""})
    check("dispatch job_output without id lists jobs",
          isinstance(listed, str) and listed, listed[:120])
    check("empty id behaves like omitted id", listed_empty == listed, (listed[:80], listed_empty[:80]))
    check("legacy job_list dispatch still works", ws.dispatch("job_list", {}) == listed)
    # 起一个任务，确认列表里能看到它
    probe_id = ws.run_command("sleep 5", timeout_seconds=5, background=True).split()[1]
    listed = ws.dispatch("job_output", {})
    check("listed jobs include the running one", probe_id in listed, listed[:200])
    ws.background_jobs.stop(probe_id, ws._job_owner())

    print("\n== run_command 描述：前台优先 ==")
    rc_schema = next(t for t in mod.tool_schemas(ws)
                     if t["function"]["name"] == "run_command")
    rc_desc = rc_schema["function"]["description"]
    check("run_command description prefers foreground for short commands",
          "in the foreground" in rc_desc and "background=true only" in rc_desc, rc_desc[:200])
    bg_desc = rc_schema["function"]["parameters"]["properties"]["background"]["description"]
    check("background description excludes tests/builds",
          "Do NOT background a test suite or build" in bg_desc, bg_desc[:200])

    print("\n== HTTP 请求 ==")
    requests_seen = {}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            if self.path == "/redirect":
                self.send_response(302)
                self.send_header("Location", "/final")
                self.end_headers()
                return
            if self.path == "/missing":
                payload = b'{"error":"not found"}'
                self.send_response(404)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
                return
            payload = b'{"ok":true}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def do_POST(self):
            length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(length).decode("utf-8", "replace")
            requests_seen["body"] = body
            requests_seen["ctype"] = self.headers.get("Content-Type")
            payload = json.dumps({"echo": body}).encode()
            self.send_response(201)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"

    try:
        got = ws.http_request(url=base + "/thing")
        check("GET returns the status", "HTTP 200" in got, got[:100])
        check("GET returns the body", '{"ok":true}' in got, got[:200])

        posted = ws.http_request(url=base + "/post", method="POST", body='{"a":1}')
        check("POST returns the status", "HTTP 201" in posted, posted[:100])
        check("POST sends the body", requests_seen.get("body") == '{"a":1}',
              requests_seen.get("body"))
        check("POST defaults to a JSON content type",
              "application/json" in (requests_seen.get("ctype") or ""),
              requests_seen.get("ctype"))

        missing = ws.http_request(url=base + "/missing")
        check("a 4xx is returned instead of raised",
              "HTTP 404" in missing and "not found" in missing, missing[:160])

        followed = ws.http_request(url=base + "/redirect")
        check("redirects are followed by default",
              "HTTP 200" in followed, followed[:120])
        not_followed = ws.http_request(url=base + "/redirect", follow_redirects=False)
        check("redirects can be disabled",
              "HTTP 302" in not_followed and "Location" in not_followed,
              not_followed[:160])

        for bad in ("file:///etc/passwd", "not-a-url", ""):
            try:
                ws.http_request(url=bad)
                check(f"rejects {bad!r}", False)
            except mod.ToolError:
                check(f"rejects {bad!r}", True)
    finally:
        server.shutdown()

    print("\n== Cookie 处理 ==")
    cookie_seen = {}

    class CookieHandler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            if self.path == "/login":
                self.send_response(302)
                self.send_header("Set-Cookie", "sid=secret123; Path=/")
                self.send_header("Set-Cookie", "theme=dark; Path=/")
                self.send_header("Location", "/home")
                self.end_headers()
                return
            if self.path == "/direct":
                payload = b"ok"
                self.send_response(200)
                self.send_header("Set-Cookie", "sid=secret123; Path=/")
                self.send_header("Set-Cookie", "theme=dark; Path=/")
                self.send_header("WWW-Authenticate", 'Basic realm="x"')
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
                return
            cookie_seen["value"] = self.headers.get("Cookie")
            payload = b"{}"
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    cookie_server = HTTPServer(("127.0.0.1", 0), CookieHandler)
    threading.Thread(target=cookie_server.serve_forever, daemon=True).start()
    cookie_base = f"http://127.0.0.1:{cookie_server.server_port}"
    try:
        ws.http_request(url=cookie_base + "/login")
        check("cookies are sent through a redirect chain",
              cookie_seen.get("value") == "sid=secret123; theme=dark",
              cookie_seen.get("value"))

        direct = ws.http_request(url=cookie_base + "/direct")
        check("repeated Set-Cookie headers are both kept",
              direct.lower().count("set-cookie") == 2, direct[:300])
        check("cookie values are redacted",
              "secret123" not in direct and "dark" not in direct, direct[:300])
        check("cookie names are still shown",
              "sid=" in direct and "theme=" in direct, direct[:300])
        check("WWW-Authenticate is surfaced", "WWW-Authenticate" in direct, direct[:200])
    finally:
        cookie_server.shutdown()

finally:
    ws.close()
    shutil.rmtree(ws.root, ignore_errors=True)

print()
if failures:
    print("FAILURES: %s" % ", ".join(failures))
    raise SystemExit(1)
print("all background job and http checks passed")
