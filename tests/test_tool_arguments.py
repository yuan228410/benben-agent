"""工具参数回传前的合法性兜底。

模型流式输出中途被网关切断时，tool_calls 的 arguments 会停在半截
（`{"path": "/a`）。这条消息随后会被 append 进历史，下一轮请求原样带回去，
严格网关直接 400 —— 会话就卡死了，模型连"参数错了，我重试一次"的机会都没有。

这里钉住三件事：
1. 能补的（缺括号、尾逗号）补成合法 JSON，保住模型的原始意图；
2. 补不了的（字符串断在中间、彻底乱码）退化成 {}，让工具自己报参数缺失；
3. 无论哪种，clean_assistant_message 的产出都必须是合法 JSON。
"""
from pathlib import Path
import importlib.util
import json
import os
import tempfile

HOME = tempfile.mkdtemp(prefix="tool-args-home-")
os.environ["HOME"] = HOME
spec = importlib.util.spec_from_file_location(
    "agent", str(Path(__file__).resolve().parents[1] / "benben-agent.py")
)
agent = importlib.util.module_from_spec(spec)
spec.loader.exec_module(agent)

failures = []


def check(name, cond, detail=""):
    if cond:
        print(f"ok   {name}")
    else:
        failures.append(name)
        print(f"FAIL {name} {detail}")


def parses(text):
    try:
        json.loads(text)
        return True
    except json.JSONDecodeError:
        return False


# ---------- 可修复的情况 ----------
check("missing brace repaired",
      agent._safe_tool_arguments('{"path": "/a"') == '{"path": "/a"}',
      agent._safe_tool_arguments('{"path": "/a"'))
check("trailing comma repaired",
      agent._safe_tool_arguments('{"a": 1,') == '{"a": 1}',
      agent._safe_tool_arguments('{"a": 1,'))
check("open array repaired",
      agent._safe_tool_arguments('{"a": [1, 2') == '{"a": [1, 2]}',
      agent._safe_tool_arguments('{"a": [1, 2'))
check("nested repair keeps structure",
      agent._safe_tool_arguments('{"a": {"b": 1') == '{"a": {"b": 1}}',
      agent._safe_tool_arguments('{"a": {"b": 1'))
check("valid arguments untouched",
      agent._safe_tool_arguments('{"a": 1}') == '{"a": 1}')

# ---------- 修不了的情况退化成 {} ----------
check("truncated string falls back",
      agent._safe_tool_arguments('{"path": "/a') == "{}",
      agent._safe_tool_arguments('{"path": "/a'))
check("garbage falls back",
      agent._safe_tool_arguments("}{ garbage") == "{}")
check("empty falls back",
      agent._safe_tool_arguments("") == "{}")

# ---------- 不变量：结果永远能解析 ----------
corpus = [
    '{"path": "/a',
    '{"a": 1,',
    '{"a": [1, 2',
    '{"a": 1}',
    "}{ garbage",
    '{"a": "unclosed',
    "",
    "null",
    "[]",
    '{"deep": {"er": {"est": [1, {"x": 2',
]
check("every output parses",
      all(parses(agent._safe_tool_arguments(text)) for text in corpus),
      [agent._safe_tool_arguments(t) for t in corpus])

# ---------- clean_assistant_message 是最后一道关 ----------
for raw in ('{"path": "/a', '{"a": 1,', "not json at all"):
    cleaned = agent.clean_assistant_message({
        "role": "assistant",
        "content": "",
        "tool_calls": [{"id": "c1", "type": "function",
                        "function": {"name": "read_file", "arguments": raw}}],
    })
    got = cleaned["tool_calls"][0]["function"]["arguments"]
    check(f"clean keeps {raw!r} parseable", parses(got), got)

# 模拟严格网关：整段历史里任何一条坏参数都会让请求被拒
def gateway_ok(messages):
    for message in messages:
        for call in message.get("tool_calls") or []:
            if not parses(call["function"]["arguments"]):
                return False
    return True


history = [
    {"role": "system", "content": "s"},
    {"role": "user", "content": "hi"},
    agent.clean_assistant_message({
        "role": "assistant", "content": "",
        "tool_calls": [{"id": "c1", "type": "function",
                        "function": {"name": "read_file", "arguments": '{"path": "/a'}}],
    }),
]
check("strict gateway accepts repaired history", gateway_ok(history), history)

print()
print("FAILURES:", failures if failures else "none")
raise SystemExit(1 if failures else 0)
