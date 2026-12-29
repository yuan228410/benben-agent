"""老消息老化：只改发给模型的那一份，旧工具结果与旧 tool_calls 参数压成一行。

背景（实测 profile 003-20261226-46f00db4，压缩后 2044 条消息）：出站 542k
tokens，其中距末尾 300 条以前的 tool 结果 225k、tool_calls 参数 202k，而最近
80 条只占 13k。这些内容写进 transcript 后再没变过，却每次模型调用都原样重发。

口径：after_messages 数的是 messages 条数（不是模型调用次数——工具密集型会话
一次调用 ≈ 2 条消息：assistant + tool）。

Run: python3 tests/test_context_aging.py
"""
from __future__ import annotations

import copy
import importlib.util
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
AGENT = ROOT / "benben-agent.py"
failures = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else f" {detail}"))
    if not cond:
        failures.append(name)


spec = importlib.util.spec_from_file_location("agent_aging", AGENT)
mod = importlib.util.module_from_spec(spec)
sys.argv = ["benben-agent.py"]
spec.loader.exec_module(mod)


def make_history(pairs=60, body_extra=1200, arg_extra=600):
    """system + user + N×(assistant 带大参数 tool_call, tool 带长结果)。"""
    msgs = [{"role": "system", "content": "SYS"}, {"role": "user", "content": "go"}]
    for i in range(pairs):
        msgs.append({
            "role": "assistant", "content": "",
            "tool_calls": [{
                "id": f"c{i}", "type": "function",
                "function": {"name": "run_command",
                             "arguments": json.dumps({"command": "x" * arg_extra})},
            }],
        })
        body = "exit code: 0\n" + "y" * body_extra
        msgs.append({
            "role": "tool", "tool_call_id": f"c{i}", "content": body,
            "_tool_status": {"name": "run_command", "ok": True,
                             "detail": f"echo step-{i}", "original_chars": len(body)},
        })
    return msgs


print("== 1. 基本行为 ==")
msgs = make_history()
before = copy.deepcopy(msgs)
out = mod._age_visible_results(msgs)
check("输入未被修改（值）", msgs == before)
check("返回的是新 list", out is not msgs)
aged = [d for d in out if isinstance(d.get("content"), str) and d["content"].startswith("[aged]")]
check("有旧工具结果被老化", len(aged) > 0, len(aged))
sample = aged[0]["content"]
check("摘要包含工具名与字符数", "run_command output" in sample and "chars" in sample, sample)
check("摘要包含可复现的 cmd", "cmd: echo step-" in sample, sample)
check("摘要包含首行", "first line: exit code: 0" in sample, sample)
check("摘要不带 artifact 时没有 full text", "full text:" not in sample, sample)

# 最近 after_messages 条不动
tail_aged = [d for d in out[-mod.AGING_DEFAULTS["after_messages"]:]
             if isinstance(d.get("content"), str) and d["content"].startswith("[aged]")]
check("最近 after_messages 条不被老化", not tail_aged, len(tail_aged))

print("== 2. 配对与不删除 ==")
check("消息条数不变（不删消息）", len(out) == len(msgs))
tool_ids_out = {m.get("tool_call_id") for m in out if m.get("role") == "tool"}
call_ids_out = {c["id"] for m in out if m.get("role") == "assistant"
                for c in (m.get("tool_calls") or [])}
check("tool_call id 与 tool_call_id 集合仍然一致", tool_ids_out == call_ids_out,
      len(tool_ids_out - call_ids_out))

print("== 3. tool_calls 参数老化 ==")
aged_args = [m for m in out if m.get("role") == "assistant" and m.get("tool_calls")
             and any("_aged" in (c.get("function") or {}).get("arguments", "")
                     for c in m["tool_calls"])]
check("有旧 tool_calls 参数被老化", len(aged_args) > 0, len(aged_args))
payload = json.loads(aged_args[0]["tool_calls"][0]["function"]["arguments"])
check("老化后的 arguments 是合法 JSON 对象", isinstance(payload, dict) and "_aged" in payload,
      payload)
check("原始 tool_calls 未被改动",
      msgs[2]["tool_calls"][0]["function"]["arguments"] != aged_args[0]["tool_calls"][0]["function"]["arguments"])

print("== 4. 开关与阈值 ==")
for label, policy in (
    ("enabled=false", {"enabled": False}),
    ("after_messages=0", {"enabled": True, "after_messages": 0}),
    ("arg_min_chars=0 只关参数", {"enabled": True, "arg_min_chars": 0}),
):
    got = mod._age_visible_results(msgs, {**mod.AGING_DEFAULTS, **policy})
    if label == "arg_min_chars=0 只关参数":
        tool_aged = any(isinstance(m.get("content"), str) and m["content"].startswith("[aged]")
                        for m in got)
        arg_aged = any("_aged" in (c.get("function") or {}).get("arguments", "")
                       for m in got if m.get("role") == "assistant"
                       for c in (m.get("tool_calls") or []))
        check("arg_min_chars=0 只关参数老化、结果照旧老化", tool_aged and not arg_aged,
              (tool_aged, arg_aged))
    else:
        check(f"{label} 时逐字节不变", got == msgs)

print("== 5. 不撑长、幂等、摘要消息不动 ==")
short = [{"role": "user", "content": "q"}]
for i in range(60):   # 要超过 after_messages（80 条）才会进入老化范围
    short.append({"role": "assistant", "content": "",
                  "tool_calls": [{"id": f"s{i}", "type": "function",
                                  "function": {"name": "read_file", "arguments": "{}"}}]})
    short.append({"role": "tool", "tool_call_id": f"s{i}", "content": "ok",
                  "_tool_status": {"name": "read_file", "ok": True}})
got = mod._age_visible_results(short)
check("短结果不会被摘要撑长", all(m.get("content") != "" and not str(m.get("content")).startswith("[aged]")
                             for m in got if m.get("role") == "tool"),
      [m.get("content") for m in got if m.get("role") == "tool"][:3])

already = mod.AGING_DEFAULTS
once = mod._age_visible_results(make_history(), already)
twice = mod._age_visible_results(once, already)
check("老化是幂等的（再跑一次不变）", twice == once)

summary = [{"role": "user", "content": mod.COMPACT_SUMMARY_MARK + "\n\n摘要正文",
            "_compact": True}]
mixed = summary + make_history(60)
got = mod._age_visible_results(mixed)
check("压缩摘要消息（_compact）不被碰", got[0] == summary[0], got[0].get("content", "")[:60])
# 防御性：带 _compact 的消息无论角色都不动（摘要就是长期记忆）。放在很旧的位置
# 并带上足够长的内容 + 工具状态，确保「去掉那个判断」就会真的去老化它。
weird = [{"role": "user", "content": "q"},
         {"role": "tool", "tool_call_id": "m0", "content": "x" * 2000, "_compact": True,
          "_tool_status": {"name": "run_command", "ok": True}}] + make_history(60)[2:]
got = mod._age_visible_results(weird)
check("带 _compact 标记的消息一律不动",
      got[1]["content"] == "x" * 2000, got[1]["content"][:40])

print("== 6. 已压缩/已落盘的结果 ==")
compressed = [{"role": "user", "content": "q"}]
for i in range(60):   # 要超过 after_messages（80 条）才会进入老化范围
    compressed.append({"role": "assistant", "content": ""})
    compressed.append({
        "role": "tool", "tool_call_id": f"z{i}",
        # 压缩后的长度仍远大于一行摘要（真实情形就是这样：压完还有几千字符），
        # 否则「不撑长」那条守卫会拦住替换。
        "content": "…（省略 19000 项）…" + "z" * 3000,
        "_tool_status": {"name": "run_command", "ok": True, "detail": "ls",
                         "original_chars": 19000, "artifact": "/tmp/x/abc.out"},
    })
got = mod._age_visible_results(compressed)
aged = [m for m in got if isinstance(m.get("content"), str) and m["content"].startswith("[aged]")]
check("已压缩过的结果报 original_chars 而不是压缩后长度",
      aged and "19000 chars" in aged[0]["content"], aged[0]["content"] if aged else None)
check("有 artifact 的带 full text 指针",
      aged and "full text: /tmp/x/abc.out" in aged[0]["content"],
      aged[0]["content"] if aged else None)

print("== 7. 块对齐（prompt 缓存）==")
base = make_history(60)
widths = []
for extra in range(0, 6):
    grown = base + [{"role": "user", "content": f"more {i}"} for i in range(extra)]
    got = mod._age_visible_results(grown, {**mod.AGING_DEFAULTS, "block": 20, "after_messages": 80})
    widths.append(sum(1 for m in got if isinstance(m.get("content"), str)
                      and m["content"].startswith("[aged]")))
check("边界按 block 对齐：加几条新消息不改变老化范围（除块边界外）",
      len(set(widths)) <= 2, widths)
got_block1 = mod._age_visible_results(base, {**mod.AGING_DEFAULTS, "block": 1})
got_block20 = mod._age_visible_results(base, {**mod.AGING_DEFAULTS, "block": 20})
n1 = sum(1 for m in got_block1 if isinstance(m.get("content"), str) and m["content"].startswith("[aged]"))
n20 = sum(1 for m in got_block20 if isinstance(m.get("content"), str) and m["content"].startswith("[aged]"))
check("block=1 与 block=20 的老化条数略有差异（对齐向下取整）", n20 <= n1, (n1, n20))

print("== 8. _outbound_view：先去重再老化 ==")
dup = [{"role": "user", "content": "q1"}]
big = "line\n" * 200            # >512 字符，满足去重门槛
for i in range(3):
    dup.append({"role": "assistant", "content": "",
                "tool_calls": [{"id": f"d{i}", "type": "function",
                                "function": {"name": "read_file", "arguments": "{}"}}]})
    dup.append({"role": "tool", "tool_call_id": f"d{i}", "content": big,
                "_tool_status": {"name": "read_file", "ok": True, "request_hash": "h1",
                                 "source_chars": len(big)}})
view = mod._outbound_view(dup)
notes = [m["content"] for m in view if isinstance(m.get("content"), str)
         and m["content"].startswith("[Unchanged read result")]
check("重复读去重在老化之前生效（注记保留）", len(notes) == 2, notes[:1])

print("== 9. 老化确实减少 token ==")
history = make_history(200)
plain = mod.estimate_tokens(history)
aged_tokens = mod.estimate_tokens(mod._age_visible_results(history))
check("老化后估算 token 明显下降", aged_tokens < plain * 0.5, f"{plain} -> {aged_tokens}")
print(f"   （{plain} -> {aged_tokens} tokens，{aged_tokens / plain * 100:.0f}%）")

print("== 10. 配置校验 ==")
try:
    mod.normalize_aging_patch({"after_messages": 1}, mod.AGING_DEFAULTS)
    check("after_messages 过小被拒", False)
except ValueError as exc:
    check("after_messages 过小被拒", "after_messages" in str(exc), str(exc))
try:
    mod.normalize_aging_patch({"enabled": "yes"}, mod.AGING_DEFAULTS)
    check("enabled 非布尔被拒", False)
except ValueError as exc:
    check("enabled 非布尔被拒", "enabled" in str(exc), str(exc))
errors = []
normalized = mod._normalize_defaults(
    {"compress": {"aging": {"enabled": False, "after_messages": 150}}}, errors)
check("配置文件能设 aging",
      normalized["compress"]["aging"]["enabled"] is False
      and normalized["compress"]["aging"]["after_messages"] == 150 and not errors,
      (normalized["compress"].get("aging"), errors))
errors = []
mod._normalize_defaults({"compress": {"aging": {"block": 99999}}}, errors)
check("配置文件越界值报错并回落默认", errors and "block" in errors[0], errors)
merged = mod.apply_compression_overrides(
    {"enabled": True, "aging": {"enabled": False}}, {"enabled": True, "limit": None})
check("Web 覆盖层接受 aging",
      merged and merged.get("aging", {}).get("enabled") is False, merged)
try:
    mod.apply_compression_overrides({"aging": {"after_messages": 0}}, {"enabled": True})
    check("Web 覆盖层校验 aging", False)
except ValueError:
    check("Web 覆盖层校验 aging", True)
mod.configure_compression(aging={"enabled": False})
check("configure_compression 改运行期开关", mod.aging_policy()["enabled"] is False)
mod.configure_compression(aging=dict(mod.AGING_DEFAULTS))
check("恢复默认后开关回来", mod.aging_policy() == mod.AGING_DEFAULTS, mod.aging_policy())

print("== 10b. 两处出站都接上老化 ==")
src = AGENT.read_text(encoding="utf-8")
check("真实请求的 outbound 走 _outbound_view",
      "wire = _outbound_view(wire_messages())" in src)
check("/api/context 的视图也走 _outbound_view",
      "_outbound_view(_context_wire_messages(messages))" in src)
check("_outbound_view 先做重复读去重、再做老化",
      "return _age_visible_results(_reuse_visible_reads(messages))" in src)

print("== 11. 默认策略 ==")
check("默认开启", mod.AGING_DEFAULTS["enabled"] is True)
check("默认窗口 80 条", mod.AGING_DEFAULTS["after_messages"] == 80)
check("默认参数阈值 400 字符", mod.AGING_DEFAULTS["arg_min_chars"] == 400)
check("默认块对齐 20 条", mod.AGING_DEFAULTS["block"] == 20)
check("default_settings 里有 compress.aging",
      mod.default_settings()["compress"].get("aging") == mod.AGING_DEFAULTS,
      mod.default_settings()["compress"])

print("== 12. /compress aging 四个子命令都能改 ==")
import io, contextlib, types


def _slash(*words):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        mod.run_compress_command(types.SimpleNamespace(), ["/compress", *words])
    return buf.getvalue()


out = _slash("aging", "block", "7")
check("/compress aging block 生效", mod.aging_policy()["block"] == 7, out)
out = _slash("aging", "args", "900")
check("/compress aging args 生效", mod.aging_policy()["arg_min_chars"] == 900, out)
out = _slash("aging", "block", "9999")
check("block 越界被拒且不落值",
      mod.aging_policy()["block"] == 7 and "between 1 and 500" in out, out)
out = _slash("aging", "after", "120")
check("/compress aging after 仍然生效", mod.aging_policy()["after_messages"] == 120, out)
out = _slash("aging")
check("状态行把四个值都打出来",
      "block 7" in out and "args > 900" in out and "after 120" in out, out)
out = _slash("aging", "block", "abc")
check("非数字给用法而不是崩",
      "usage: /compress aging block" in out, out)
mod.configure_compression(aging=dict(mod.AGING_DEFAULTS))

print()
if failures:
    print(f"FAILURES: {len(failures)}: " + "; ".join(failures))
    raise SystemExit(1)
print("all context aging checks passed")
