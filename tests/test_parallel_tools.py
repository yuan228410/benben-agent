"""验证 run_turn 的工具并发/去重、tool_schemas 缓存、search 预过滤与增量 token。

这些改动都不改变发给模型的消息序列，所以每个用例都拿"串行/无缓存"的
参照实现做逐条比对，而不只是看返回值。
"""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import re
import shutil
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


spec = importlib.util.spec_from_file_location("agent_perf_mod", AGENT)
mod = importlib.util.module_from_spec(spec)
sys.argv = ["benben-agent.py"]
spec.loader.exec_module(mod)

base = tempfile.mkdtemp(prefix="benben-perf-")
try:
    # ------------------------------------------------------------------
    # 1. tool_schemas 缓存：命中返回同一对象，配置变化后重算
    # ------------------------------------------------------------------
    print("== tool_schemas 缓存 ==")
    ws = mod.Workspace(base, allow_shell=False)
    first = mod.tool_schemas(ws)
    second = mod.tool_schemas(ws)
    check("cached call returns the same list", first is second)
    check("cache hit keeps content", [t["function"]["name"] for t in first] ==
          [t["function"]["name"] for t in second])
    ws.allow_shell = True
    third = mod.tool_schemas(ws)
    check("allow_shell change invalidates", third is not first and "run_command" in
          {t["function"]["name"] for t in third})
    check("new value cached", mod.tool_schemas(ws) is third)
    ws.plan_mode = True
    fourth = mod.tool_schemas(ws)
    check("plan_mode invalidates", "submit_plan" in {t["function"]["name"] for t in fourth})
    ws.plan_mode = False
    check("plan_mode off invalidates again", "submit_plan" not in
          {t["function"]["name"] for t in mod.tool_schemas(ws)})
    # shell 切换会改变 run_command 的 description（shell_hint），签名里包含 shell 名
    before = mod.tool_schemas(ws)
    run_cmd_before = next(t for t in before if t["function"]["name"] == "run_command")
    shells = [s.name for s in ws.shell_state.available]
    if len(shells) > 1:
        other = next(s for s in shells if s != ws.shell_state.current.name)
        ws.switch_shell(other)
        after = mod.tool_schemas(ws)
        run_cmd_after = next(t for t in after if t["function"]["name"] == "run_command")
        check("switch_shell invalidates", after is not before)
        check("run_command hint updated",
              run_cmd_before["function"]["description"] != run_cmd_after["function"]["description"])
        ws.switch_shell(shells[0] if shells[0] != other else [s for s in shells if s != other][0])

    # ------------------------------------------------------------------
    # 2. 并发工具调用：结果顺序与串行一致，且确实并发
    # ------------------------------------------------------------------
    print("\n== 并发只读工具 ==")
    for name in ("a.txt", "b.txt", "c.txt", "d.txt"):
        with open(os.path.join(base, name), "w", encoding="utf-8") as handle:
            handle.write(f"{name} line1\nline2\n")

    class ScriptedClient(mod.BaseChatClient):
        """第一次返回 4 个 read_file，之后返回最终回答。记录每次收到的消息。"""

        def __init__(self, script):
            super().__init__("http://x/v1", "", "m")
            self.script = list(script)
            self.seen = []

        def chat(self, messages, tools=None, **_kw):
            self.seen.append(json.loads(json.dumps(messages)))
            reply = self.script.pop(0)
            self.last_usage = {"prompt_tokens": 100, "completion_tokens": 5}
            return reply

    def slow_read(path, **_kw):
        # 让每个读取耗时 0.15s，串行 4 个 = 0.6s，并发应接近 0.15s
        time.sleep(0.15)
        return original_read(path, **_kw)

    calls = [
        {"id": f"c{i}", "type": "function",
         "function": {"name": "read_file", "arguments": json.dumps({"path": n})}}
        for i, n in enumerate(["a.txt", "b.txt", "c.txt", "d.txt"])
    ]
    script = [
        {"role": "assistant", "content": "", "tool_calls": calls},
        {"role": "assistant", "content": "done"},
    ]
    client = ScriptedClient(script)
    original_read = ws.read_file
    ws.read_file = slow_read
    messages = [{"role": "user", "content": "go"}]
    started = time.perf_counter()
    ok = mod.run_turn(client, ws, messages, 5)
    elapsed = time.perf_counter() - started
    ws.read_file = original_read
    tool_msgs = [m for m in messages if m.get("role") == "tool"]
    check("parallel run_turn finishes", ok and messages[-1]["content"] == "done")
    check("four tool results", len(tool_msgs) == 4, [m.get("tool_call_id") for m in tool_msgs])
    check("tool results keep call order",
          [m["tool_call_id"] for m in tool_msgs] == ["c0", "c1", "c2", "c3"])
    check("each result matches its file",
          all(f"{n} line1" in m["content"] for n, m in
              zip(["a.txt", "b.txt", "c.txt", "d.txt"], tool_msgs)))
    check("ran concurrently (4x150ms serial would be ~600ms)", elapsed < 0.45, f"{elapsed*1000:.0f}ms")

    # 串行参照：同一脚本，但工具不并发（用 run_command 这个非并发工具触发串行路径）
    serial_calls = [
        {"id": "s0", "type": "function",
         "function": {"name": "read_file", "arguments": json.dumps({"path": "a.txt"})}},
        {"id": "s1", "type": "function",
         "function": {"name": "write_file", "arguments": json.dumps({"path": "w.txt", "content": "x"})}},
        {"id": "s2", "type": "function",
         "function": {"name": "read_file", "arguments": json.dumps({"path": "b.txt"})}},
    ]
    client2 = ScriptedClient([
        {"role": "assistant", "content": "", "tool_calls": serial_calls},
        {"role": "assistant", "content": "done"},
    ])
    messages2 = [{"role": "user", "content": "go"}]
    ok2 = mod.run_turn(client2, ws, messages2, 5)
    tool_msgs2 = [m for m in messages2 if m.get("role") == "tool"]
    check("mixed read/write stays serial and ordered", ok2 and
          [m["tool_call_id"] for m in tool_msgs2] == ["s0", "s1", "s2"],
          [m.get("tool_call_id") for m in tool_msgs2])
    check("write_file executed in mixed batch", os.path.exists(os.path.join(base, "w.txt")))

    # ------------------------------------------------------------------
    # 3. 重复调用去重：第二次同样的请求不再执行
    # ------------------------------------------------------------------
    print("\n== 重复调用去重 ==")
    read_count = {"n": 0}

    def counting_read(path, **_kw):
        read_count["n"] += 1
        return original_read(path, **_kw)

    dup_calls = [
        {"id": "d0", "type": "function",
         "function": {"name": "read_file", "arguments": json.dumps({"path": "a.txt"})}},
        {"id": "d1", "type": "function",
         "function": {"name": "read_file", "arguments": json.dumps({"path": "a.txt"})}},
        {"id": "d2", "type": "function",
         "function": {"name": "read_file", "arguments": json.dumps({"path": "a.txt", "limit": 1})}},
    ]
    client3 = ScriptedClient([
        {"role": "assistant", "content": "", "tool_calls": dup_calls},
        {"role": "assistant", "content": "done"},
    ])
    ws.read_file = counting_read
    messages3 = [{"role": "user", "content": "go"}]
    ok3 = mod.run_turn(client3, ws, messages3, 5)
    ws.read_file = original_read
    tool_msgs3 = [m for m in messages3 if m.get("role") == "tool"]
    check("dedup turn ok", ok3)
    check("identical request executed once", read_count["n"] == 2, read_count)
    check("duplicate gets a pointer, not a copy",
          "same request as call d0" in tool_msgs3[1]["content"], tool_msgs3[1]["content"][:80])
    check("different args still executed", "line2" in tool_msgs3[2]["content"] or
          "a.txt line1" in tool_msgs3[2]["content"])

    # 串行路径（混入 list_shells —— 只读但不在并发集合里 —— 强制走串行）
    # 下的去重：非并发工具夹在中间会保守地清空去重表，所以重复读会重新执行。
    read_count["n"] = 0
    dup_serial = [
        {"id": "e0", "type": "function",
         "function": {"name": "read_file", "arguments": json.dumps({"path": "b.txt"})}},
        {"id": "e1", "type": "function",
         "function": {"name": "list_shells", "arguments": json.dumps({})}},
        {"id": "e2", "type": "function",
         "function": {"name": "read_file", "arguments": json.dumps({"path": "b.txt"})}},
    ]
    client4 = ScriptedClient([
        {"role": "assistant", "content": "", "tool_calls": dup_serial},
        {"role": "assistant", "content": "done"},
    ])
    ws.read_file = counting_read
    messages4 = [{"role": "user", "content": "go"}]
    ok4 = mod.run_turn(client4, ws, messages4, 5)
    ws.read_file = original_read
    tool_msgs4 = [m for m in messages4 if m.get("role") == "tool"]
    check("serial dedup turn ok", ok4)
    check("serial: non-parallel tool in between forces a re-read", read_count["n"] == 2, read_count)
    check("serial: re-read returns real content", "b.txt line1" in tool_msgs4[2]["content"], tool_msgs4[2]["content"][:60])

    # 取消时并发批次不受影响：取消在 tool_calls 之前发生
    client5 = ScriptedClient([{"role": "assistant", "content": "", "tool_calls": calls}])
    cancel = threading.Event()
    cancel.set()
    messages5 = [{"role": "user", "content": "go"}]
    ok5 = mod.run_turn(client5, ws, messages5, 5, cancel_event=cancel)
    check("pre-cancelled turn returns False without calling tools", ok5 is False and
          not any(m.get("role") == "tool" for m in messages5))

    # ------------------------------------------------------------------
    # 3b. tool 消息完整性：每个 tool_call 都必须有对应的 tool 消息
    # ------------------------------------------------------------------
    print("\n== tool 消息完整性 ==")
    def tool_ids(messages):
        assistant = next(m for m in messages if m.get("tool_calls"))
        return [t["id"] for t in assistant["tool_calls"]], [
            m.get("tool_call_id") for m in messages if m.get("role") == "tool"
        ]

    # submit_plan 后面还有工具调用：原版在 plan 处 break，剩余 tool_call 没有回填
    ws_plan = mod.Workspace(tempfile.mkdtemp(), allow_shell=False)
    ws_plan.plan_mode = True
    with open(os.path.join(ws_plan.root, "a.txt"), "w") as handle:
        handle.write("A\n")
    client6 = ScriptedClient([
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": "p0", "type": "function", "function": {"name": "submit_plan", "arguments": json.dumps({"plan": "do X", "objective": "do X"})}},
            {"id": "r1", "type": "function", "function": {"name": "read_file", "arguments": json.dumps({"path": "a.txt"})}},
            {"id": "r2", "type": "function", "function": {"name": "read_file", "arguments": json.dumps({"path": "a.txt"})}},
        ]},
    ])
    messages6 = [{"role": "user", "content": "go"}]
    ok6 = mod.run_turn(client6, ws_plan, messages6, 3)
    ids, got = tool_ids(messages6)
    check("plan turn returns True", ok6 is True and ws_plan.plan_result is not None)
    check("every tool_call answered after submit_plan", ids == got, (ids, got))
    plan_contents = {m.get("tool_call_id"): m["content"] for m in messages6 if m.get("role") == "tool"}
    check("tools after submit_plan are skipped, not executed",
          plan_contents["r1"].startswith("skipped:") and plan_contents["r2"].startswith("skipped:"),
          plan_contents)
    # 用户拒绝计划后的下一回合：上一轮的 plan_result 仍在，工具必须正常执行
    ws_plan.plan_result["approved"] = False
    messages6.append({"role": "user", "content": "rejected; read the file again"})
    client6b = ScriptedClient([
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": "r9", "type": "function", "function": {"name": "read_file", "arguments": json.dumps({"path": "a.txt"})}},
        ]},
        {"role": "assistant", "content": "done"},
    ])
    ok6b = mod.run_turn(client6b, ws_plan, messages6, 3)
    after = {m.get("tool_call_id"): m["content"] for m in messages6 if m.get("role") == "tool"}
    check("rejected plan does not block the next turn's tools", ok6b is True and "A" in after["r9"], after.get("r9"))
    # submit_plan 本身报错（非计划模式）不算提交，后续工具照常执行
    ws_noplan = mod.Workspace(tempfile.mkdtemp(), allow_shell=False)
    with open(os.path.join(ws_noplan.root, "a.txt"), "w") as handle:
        handle.write("A\n")
    client6c = ScriptedClient([
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": "p", "type": "function", "function": {"name": "submit_plan", "arguments": json.dumps({"plan": "X", "objective": "X"})}},
            {"id": "r", "type": "function", "function": {"name": "read_file", "arguments": json.dumps({"path": "a.txt"})}},
        ]},
        {"role": "assistant", "content": "done"},
    ])
    messages6c = [{"role": "user", "content": "go"}]
    mod.run_turn(client6c, ws_noplan, messages6c, 3)
    after = {m.get("tool_call_id"): m["content"] for m in messages6c if m.get("role") == "tool"}
    check("failed submit_plan does not skip later tools",
          after["p"].startswith("error:") and "A" in after["r"], after)

    # 取消发生在批次中间：未执行的以占位符回填，不缺项
    ws_cancel = mod.Workspace(tempfile.mkdtemp(), allow_shell=False)
    with open(os.path.join(ws_cancel.root, "a.txt"), "w") as handle:
        handle.write("A\n")
    cancel_mid = threading.Event()
    original_cancel_read = ws_cancel.read_file
    def read_then_cancel(path, **_kw):
        cancel_mid.set()
        return original_cancel_read(path, **_kw)
    ws_cancel.read_file = read_then_cancel
    client7 = ScriptedClient([
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": "a", "type": "function", "function": {"name": "write_file", "arguments": json.dumps({"path": "w.txt", "content": "x"})}},
            {"id": "b", "type": "function", "function": {"name": "read_file", "arguments": json.dumps({"path": "a.txt"})}},
            {"id": "c", "type": "function", "function": {"name": "read_file", "arguments": json.dumps({"path": "a.txt"})}},
        ]},
    ])
    messages7 = [{"role": "user", "content": "go"}]
    ok7 = mod.run_turn(client7, ws_cancel, messages7, 3, cancel_event=cancel_mid)
    ws_cancel.read_file = original_cancel_read
    ids, got = tool_ids(messages7)
    contents = {m.get("tool_call_id"): m["content"] for m in messages7 if m.get("role") == "tool"}
    check("mid-batch cancel returns False", ok7 is False)
    check("every tool_call answered after mid-batch cancel", ids == got, (ids, got))
    # b 和 c 是对同一个文件的重复读取，落在同一个并行读取段里，所以它们会一起
    # 跑完——这正是混合回合并行要的效果。取消不会让段内的调用中途消失（那会
    # 让 tool 消息缺项），而是在下一轮模型调用前统一检查后中止。
    # b 拿到真实内容；c 因为和 b 完全相同，按去重规则回一句指向性提示而不是
    # 第二份副本，两条都有回答，网关不会缺项。
    check("cancel keeps every call answered",
          "A" in (contents.get("b") or "") and contents.get("c"),
          contents)
    check("dedup pointer stays inside a parallel read segment",
          "same request as call b" in (contents.get("c") or ""), contents)
    # 写操作后面的读取会另起一段，那一段在取消生效后执行，必须是占位符。
    ws_cancel2 = mod.Workspace(tempfile.mkdtemp(), allow_shell=False)
    with open(os.path.join(ws_cancel2.root, "a.txt"), "w") as handle:
        handle.write("A\n")
    cancel_mid2 = threading.Event()
    original_cancel_read2 = ws_cancel2.read_file
    def write_then_cancel(path, content, **_kw):
        cancel_mid2.set()
        return original_cancel_read("a.txt")
    ws_cancel2.write_file = write_then_cancel
    client7b = ScriptedClient([
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": "w", "type": "function", "function": {"name": "write_file", "arguments": json.dumps({"path": "w.txt", "content": "x"})}},
            {"id": "r", "type": "function", "function": {"name": "read_file", "arguments": json.dumps({"path": "a.txt"})}},
        ]},
    ])
    messages7b = [{"role": "user", "content": "go"}]
    mod.run_turn(client7b, ws_cancel2, messages7b, 3, cancel_event=cancel_mid2)
    ws_cancel2.read_file = original_cancel_read2
    contents2 = {m.get("tool_call_id"): m["content"] for m in messages7b if m.get("role") == "tool"}
    check("call after a cancel-setting write is a placeholder",
          contents2.get("r") == "cancelled by user", contents2)

    # 去重不能跨越写操作：read -> write(同文件) -> read 必须重新读
    ws_stale = mod.Workspace(tempfile.mkdtemp(), allow_shell=False)
    with open(os.path.join(ws_stale.root, "a.txt"), "w") as handle:
        handle.write("BEFORE\n")
    client8 = ScriptedClient([
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": "r1", "type": "function", "function": {"name": "read_file", "arguments": json.dumps({"path": "a.txt"})}},
            {"id": "w", "type": "function", "function": {"name": "write_file", "arguments": json.dumps({"path": "a.txt", "content": "AFTER"})}},
            {"id": "r2", "type": "function", "function": {"name": "read_file", "arguments": json.dumps({"path": "a.txt"})}},
        ]},
        {"role": "assistant", "content": "done"},
    ])
    messages8 = [{"role": "user", "content": "go"}]
    mod.run_turn(client8, ws_stale, messages8, 3)
    contents = {m.get("tool_call_id"): m["content"] for m in messages8 if m.get("role") == "tool"}
    check("read after a write re-reads the file (no stale dedup)",
          "AFTER" in contents["r2"] and "same request" not in contents["r2"], contents["r2"])
    check("read before the write saw the old content", "BEFORE" in contents["r1"], contents["r1"])

    # 并发路径：一个 future 抛意外异常，其余结果仍完整回填
    ws_boom = mod.Workspace(tempfile.mkdtemp(), allow_shell=False)
    for name in ("a.txt", "b.txt"):
        with open(os.path.join(ws_boom.root, name), "w") as handle:
            handle.write(f"{name}\n")
    original_boom_read = ws_boom.read_file
    def boom_read(path, **_kw):
        if path == "b.txt":
            raise RuntimeError("simulated tool bug")
        return original_boom_read(path, **_kw)
    ws_boom.read_file = boom_read
    client9 = ScriptedClient([
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": "x", "type": "function", "function": {"name": "read_file", "arguments": json.dumps({"path": "a.txt"})}},
            {"id": "y", "type": "function", "function": {"name": "read_file", "arguments": json.dumps({"path": "b.txt"})}},
        ]},
        {"role": "assistant", "content": "done"},
    ])
    messages9 = [{"role": "user", "content": "go"}]
    stderr = io.StringIO()
    with contextlib.redirect_stderr(stderr):
        ok9 = mod.run_turn(client9, ws_boom, messages9, 3)
    ws_boom.read_file = original_boom_read
    ids, got = tool_ids(messages9)
    contents = {m.get("tool_call_id"): m["content"] for m in messages9 if m.get("role") == "tool"}
    check("parallel turn survives a tool bug", ok9 is True and ids == got, (ids, got))
    check("healthy sibling result kept", "a.txt" in contents["x"], contents["x"])
    check("buggy tool becomes an error result", contents["y"].startswith("error: RuntimeError"), contents["y"])
    check("tool bug traceback still printed to stderr", "simulated tool bug" in stderr.getvalue())

    # MCP 工具数量不变但 schema 变了：缓存必须失效
    mcp = mod.McpManager({}, enabled=True)
    ws_mcp = mod.Workspace(tempfile.mkdtemp(), allow_shell=False)
    ws_mcp.mcp = mcp
    mcp.states = {"x": {"name": "x", "status": "connected", "capabilities": {},
                        "tools": [{"name": "y", "inputSchema": {"type": "object", "properties": {}},
                                   "description": "d1"}]}}
    mcp._rebuild_tools()
    first = next(t for t in mod.tool_schemas(ws_mcp) if t["function"]["name"] == "mcp__x__y")
    mcp.states["x"]["tools"][0]["description"] = "d2-changed"
    mcp._rebuild_tools()
    second = next(t for t in mod.tool_schemas(ws_mcp) if t["function"]["name"] == "mcp__x__y")
    check("mcp schema change invalidates the schema cache",
          first["function"]["description"] != second["function"]["description"]
          and "d2-changed" in second["function"]["description"])

    # ------------------------------------------------------------------
    # 4. search 预过滤：与无预过滤参照逐 pattern 比对（在本仓库上）
    # ------------------------------------------------------------------
    print("\n== search 预过滤 ==")
    ws_root = mod.Workspace(str(ROOT), allow_shell=False)

    def reference_search(pattern, ignore_case, path=".", include="*", max_results=200,
                         context=0, output="content"):
        regex = re.compile(pattern, re.IGNORECASE if ignore_case else 0)
        hits = []
        full = ws_root._resolve(path)
        pads = context
        for dirpath, dirnames, filenames in os.walk(full):
            dirnames[:] = sorted(n for n in dirnames if n not in mod.SKIP_DIRS)
            for filename in sorted(filenames):
                import fnmatch
                if not fnmatch.fnmatch(filename, include):
                    continue
                if os.path.splitext(filename)[1].lower() in mod.SKIP_EXTENSIONS:
                    continue
                fp = os.path.join(dirpath, filename)
                try:
                    if os.path.getsize(fp) > mod.MAX_SEARCH_FILE:
                        continue
                    window = []
                    with open(fp, "r", encoding="utf-8", errors="replace") as handle:
                        for number, raw in enumerate(handle, 1):
                            if "\x00" in raw:
                                break
                            text = raw.rstrip("\n")[:300]
                            if regex.search(raw):
                                if output == "lines":
                                    hits.append((os.path.relpath(fp, ws_root.root), number))
                                else:
                                    hits.append((os.path.relpath(fp, ws_root.root), number, text))
                                if len(hits) >= max_results:
                                    return hits
                            window.append((number, text))
                            if pads:
                                window = window[-pads:]
                except OSError:
                    continue
        return hits

    patterns = [
        (r"\bdef run_turn\b", False), (r"class\s+Workspace", False), (r"_schema_cache", False),
        (r"ERROR|WARN", False), (r"[Ee]rror", False), (r"context_usage", True),
        (r"读取文件", False), (r"(?i)ERROR", False), (r"Straße", True), (r"(?:abc)+", False),
        (r"x?y?z?", False), (r"(?x) d e f \s+ \w+  # c", False),
    ]
    for pattern, ic in patterns:
        ref = reference_search(pattern, ic)
        got = ws_root.search(pattern, ignore_case=ic, max_results=200)
        got_keys = []
        for line in got.split("\n"):
            m = re.match(r"^(.*?):(\d+)(?::|$)", line)
            if m:
                got_keys.append((m.group(1), int(m.group(2))))
        ref_keys = [(p, n) for p, n, *_ in ref]
        check(f"search matches reference {pattern!r}", got_keys == ref_keys,
              f"ref={len(ref_keys)} got={len(got_keys)}")

    # ignore_case 结果里确实包含大小写不同的命中
    ic_result = ws_root.search("ERROR", ignore_case=True, include="*.py", max_results=50)
    check("ignore_case finds lower-case too", "error" in ic_result.lower() and
          any("error" in l and "ERROR" not in l for l in ic_result.split("\n")), ic_result[:200])

    # _required_literal 的边界
    rl = mod._required_literal
    check("literal: word", rl(r"\bconnect\b") == "connect")
    check("literal: alternation -> None", rl(r"foo|bar") is None)
    check("literal: class -> suffix", rl(r"[Ee]rror") == "rror")
    check("literal: too short -> None", rl(r"ab") is None)
    check("literal: optional -> None", rl(r"x?y?z?") is None)
    check("literal: invalid regex -> None", rl(r"(unclosed") is None)
    check("literal: cjk", rl(r"读取文件") == "读取文件")

    # ------------------------------------------------------------------
    # 5. IncrementalTokenCounter 与 estimate_tokens 等价
    # ------------------------------------------------------------------
    print("\n== 增量 token 计数 ==")
    counter = mod.IncrementalTokenCounter()
    msgs = [{"role": "system", "content": "sys " * 50}]
    check("empty counter matches", counter.total([]) == mod.estimate_tokens([]))
    for i in range(50):
        msgs.append({"role": "user" if i % 2 else "assistant", "content": f"msg {i} " * (i + 1)})
        if i % 7 == 0:
            check(f"incremental == full at {i}", counter.total(msgs) == mod.estimate_tokens(msgs))
    check("final incremental == full", counter.total(msgs) == mod.estimate_tokens(msgs))
    # 列表被整体替换
    other = [{"role": "user", "content": "different"}]
    check("replaced list recomputed", counter.total(other) == mod.estimate_tokens(other))
    # 回到旧列表（身份相同但长度没变，内容被原地改过的情况由 head 身份兜底）
    msgs[0] = {"role": "system", "content": "changed"}
    check("head replaced recomputes", counter.total(msgs) == mod.estimate_tokens(msgs))
    # 列表变短（压缩）
    shorter = msgs[:10]
    check("shrunk list recomputes", counter.total(shorter) == mod.estimate_tokens(shorter))
    # context_usage 带 counter 与不带结果一致
    info = mod._fallback_model_info()
    ws_client = mod.ChatClient("http://x/v1", "", "m")
    ws_client.last_prompt_tokens = 1234
    ws_client.last_prompt_estimate = mod.estimate_tokens(msgs)
    c2 = mod.IncrementalTokenCounter()
    with_c = mod.context_usage(msgs, info, ws_client, counter=c2)
    without = mod.context_usage(msgs, info, ws_client)
    check("context_usage counter == no counter", with_c == without, (with_c, without))
    # compact_history 原地改写 messages[:] 且保留 messages[0]：三个旧信号全部不变，
    # 必须靠 id 列表比较（或显式 invalidate）才能发现。
    for label, n_tail, summary_len in (("same-length", 9, 100), ("longer", 14, 100), ("long summary", 14, 3000)):
        cc = mod.IncrementalTokenCounter()
        mm = [{"role": "system", "content": "SYS"}] + [{"role": "user", "content": "x" * 40} for _ in range(10)]
        cc.total(mm)
        mm[:] = [mm[0], {"role": "user", "content": "S" * summary_len}] + [
            {"role": "user", "content": "t" * 40} for _ in range(n_tail)
        ]
        check(f"in-place rewrite detected ({label})", cc.total(mm) == mod.estimate_tokens(mm),
              (cc.total(mm), mod.estimate_tokens(mm)))
    # 中间单条原地替换 / 插入 / 删除 / 变短 / invalidate
    cc = mod.IncrementalTokenCounter()
    mm = [{"role": "user", "content": f"m{i}"} for i in range(5)]
    cc.total(mm)
    mm[2] = {"role": "user", "content": "CHANGED " * 100}
    check("in-place single replacement detected", cc.total(mm) == mod.estimate_tokens(mm))
    mm.insert(3, {"role": "user", "content": "INS"})
    check("in-place insert detected", cc.total(mm) == mod.estimate_tokens(mm))
    del mm[4]
    check("in-place delete detected", cc.total(mm) == mod.estimate_tokens(mm))
    mm[0] = {"role": "user", "content": "NEW" * 50}
    cc.invalidate()
    check("invalidate forces rescan", cc.total(mm) == mod.estimate_tokens(mm))
    # 真实 compact_history 路径
    class Summarizer(mod.BaseChatClient):
        def chat(self, messages, tools=None, **_kw):
            self.last_usage = {"prompt_tokens": 10, "completion_tokens": 5}
            self.last_finish_reason = "stop"
            self.last_reasoning_ignored = False
            return {"role": "assistant", "content": "SUMMARY " * 12}
    cc = mod.IncrementalTokenCounter()
    mm = [{"role": "system", "content": "SYS"}] + [
        {"role": "user" if i % 2 == 0 else "assistant", "content": f"m{i} " * 20} for i in range(30)
    ]
    cc.total(mm)
    mod.compact_history(Summarizer("http://x", "", "m"), mm, None, keep=2)
    check("counter matches after real compact_history", cc.total(mm) == mod.estimate_tokens(mm),
          (cc.total(mm), mod.estimate_tokens(mm)))
    # 纯 append 仍是增量：只估算新增的消息
    cc = mod.IncrementalTokenCounter()
    mm = [{"role": "user", "content": "a"}]
    cc.total(mm)
    rescanned = [0]
    original_message_tokens = mod._message_tokens
    def counting_tokens(message):
        rescanned[0] += 1
        return original_message_tokens(message)
    mod._message_tokens = counting_tokens
    try:
        for i in range(200):
            mm.append({"role": "user", "content": f"{i}"})
            cc.total(mm)
    finally:
        mod._message_tokens = original_message_tokens
    check("appends stay incremental (200 new messages -> 200 estimates)", rescanned[0] == 200, rescanned[0])

    # ------------------------------------------------------------------
    # 6. HTTP 端到端：并发路径下发给模型的 tool 消息格式不变
    # ------------------------------------------------------------------
    print("\n== HTTP 端到端 ==")
    seen_payloads = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code, obj):
            body = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            length = int(self.headers.get("Content-Length", 0))
            payload = json.loads(self.rfile.read(length))
            seen_payloads.append(payload)
            roles = [m.get("role") for m in payload["messages"]]
            if "tool" not in roles:
                self._send(200, {"choices": [{"message": {
                    "role": "assistant", "content": "",
                    "tool_calls": [
                        {"id": f"h{i}", "type": "function", "function": {
                            "name": "read_file",
                            "arguments": json.dumps({"path": n})}}
                        for i, n in enumerate(["a.txt", "b.txt", "a.txt"])
                    ],
                }}], "usage": {"prompt_tokens": 50, "completion_tokens": 3}})
            else:
                self._send(200, {"choices": [{"message": {"role": "assistant", "content": "done"}}],
                                 "usage": {"prompt_tokens": 80, "completion_tokens": 1}})

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    http_client = mod.ChatClient(f"http://127.0.0.1:{server.server_port}/v1", "", "m", timeout=5)
    http_msgs = [{"role": "user", "content": "go"}]
    ok6 = mod.run_turn(http_client, ws, http_msgs, 3)
    server.shutdown()
    check("http parallel turn ok", ok6 and http_msgs[-1]["content"] == "done")
    # 第二次请求里的消息序列：user, assistant(tool_calls), tool h0, tool h1, tool h2
    second = seen_payloads[1]["messages"]
    check("wire: assistant followed by 3 tool msgs in order",
          [m["role"] for m in second] == ["user", "assistant", "tool", "tool", "tool"],
          [m["role"] for m in second])
    check("wire: tool_call ids match",
          [m.get("tool_call_id") for m in second[2:]] == ["h0", "h1", "h2"])
    check("wire: duplicate tool result is a short pointer",
          second[4]["content"].startswith("(same request as call h0"), second[4]["content"][:60])
    check("wire: first result is real content", "a.txt line1" in second[2]["content"])
    # 第一个请求里的 tools 列表与 tool_schemas 一致（缓存不改变内容）
    sent_names = [t["function"]["name"] for t in seen_payloads[0]["tools"]]
    check("wire: tools list equals tool_schemas", sent_names ==
          [t["function"]["name"] for t in mod.tool_schemas(ws)])
    check("wire: same tools list on second call",
          [t["function"]["name"] for t in seen_payloads[1]["tools"]] == sent_names)
finally:
    shutil.rmtree(base, ignore_errors=True)

print()
if failures:
    print("FAILURES:", ", ".join(failures))
    sys.exit(1)
print("all parallel/cache/search/token checks passed")
