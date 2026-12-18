#!/usr/bin/env python3
"""Canonical Message round-trip and its use in message constructors.

Run: python3 tests/test_message_model.py
"""
import importlib.util
import json
import os
import sys
import tempfile
from pathlib import Path

home = tempfile.mkdtemp(prefix="message-model-")
os.environ["HOME"] = home
os.environ["BENBEN_CONFIG"] = os.path.join(home, "config.json")

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("agent", str(ROOT / "benben-agent.py"))
agent = importlib.util.module_from_spec(spec)
sys.modules["agent"] = agent
spec.loader.exec_module(agent)

failures = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else f"  {detail}"))
    if not cond:
        failures.append(name)


print("== 1. Message wire round-trip ==")
raw = {
    "role": "assistant",
    "content": "",
    "tool_calls": [{
        "id": "c1",
        "type": "function",
        "function": {"name": "read_file", "arguments": "{}"},
    }],
    "name": "helper",
    "_thinking": "reason",
    "_generated_images": [{"ref": "r1"}],
}
message = agent.Message.from_wire(raw)
check("role", message.role == "assistant", message.role)
check("tool_calls", message.tool_calls == raw["tool_calls"], message.tool_calls)
check("name", message.name == "helper", message.name)
check("extra keeps private fields", message.extra.get("_thinking") == "reason", message.extra)
wire = message.to_wire()
check("round-trip role/content", wire["role"] == raw["role"] and wire["content"] == raw["content"], wire)
check("round-trip tool_calls", wire["tool_calls"] == raw["tool_calls"], wire)
check("round-trip extra", wire.get("_generated_images") == raw["_generated_images"], wire)

print("\n== 2. Empty optional fields are omitted ==")
plain = agent.Message(role="user", content="hi").to_wire()
check("no empty tool_calls", "tool_calls" not in plain, plain)
check("no empty tool_call_id", "tool_call_id" not in plain, plain)
check("no empty name", "name" not in plain, plain)

print("\n== 3. constructors use Message ==")
user = agent.build_user_message("look", [("data:image/png;base64,AAA", "a.png")])
check("user role", user["role"] == "user", user)
check("image part", any(p.get("type") == "image_url" for p in user["content"]), user)
check("image names", user.get("_images") == ["a.png"], user)

cleaned = agent.clean_assistant_message({
    "role": "assistant",
    "content": "",
    "tool_calls": [{"id": "c1", "type": "function",
                    "function": {"name": "read_file", "arguments": '{"path": "/a'}}],
    "_generated_images": [{"ref": "r1"}],
})
check("cleaned tool call", cleaned["tool_calls"][0]["function"]["name"] == "read_file", cleaned)
check("cleaned action kept", cleaned.get("_generated_images") == [{"ref": "r1"}], list(cleaned))
check("cleaned output is a dict", isinstance(cleaned, dict), type(cleaned))

print("\n== 4. markdown display flag on user messages ==")
# 批准后的计划走用户消息路径（模型必须真的收到它），但要按 markdown 显示。
marked = agent.build_user_message("## 目标\n- 步骤", None, None, None, markdown=True)
check("markdown flag set", marked.get("_markdown") is True, marked)
check("markdown flag default off", "_markdown" not in agent.build_user_message("普通"), )
marked_img = agent.build_user_message(
    "## 目标", [("data:image/png;base64,AAA", "a.png")], None, None, markdown=True)
check("markdown flag survives the image path", marked_img.get("_markdown") is True, marked_img)
view = agent.history_view([{"role": "system", "content": "s"}, marked], include_tools=True)
item = next(x for x in view if x["role"] == "user")
check("history_view exposes markdown flag", item.get("markdown") is True, item)
plain_view = agent.history_view([{"role": "system", "content": "s"}, agent.build_user_message("普通")])
check("history_view omits it for plain messages",
      "markdown" not in plain_view[-1], plain_view[-1])
# 下划线字段是本地的：发出去的请求里不能出现。
payload = agent.ChatClient("https://example.invalid/v1", "", "m")._build_payload(
    [{"role": "system", "content": "s"}, marked], [])
sent = payload["messages"][-1]
check("openai payload drops the local flag",
      sent == {"role": "user", "content": "## 目标\n- 步骤"}, sent)
_, converted = agent._to_anthropic_messages([{"role": "system", "content": "s"}, marked])
check("anthropic payload has no local flag", "_markdown" not in json.dumps(converted), converted)

# 老会话里没有 _markdown 字段（那时还没有这个标记），按执行消息的固定开头认。
legacy = ("计划 plan-12345678（修订 2）已批准，请严格按下面的计划执行。全部步骤。\n\n"
          "## 目标\n- 步骤")
legacy_view = agent.history_view([
    {"role": "system", "content": "s"},
    {"role": "user", "content": legacy},
    {"role": "user", "content": "计划 xxx 已批准"},
    {"role": "user", "content": "普通问题"},
])
check("legacy plan hand-off is rendered as markdown",
      legacy_view[0].get("markdown") is True, legacy_view[0])
check("near-miss text stays plain",
      not legacy_view[1].get("markdown") and not legacy_view[2].get("markdown"),
      [legacy_view[1].get("markdown"), legacy_view[2].get("markdown")])
check("no _markdown field is invented on disk",
      "_markdown" not in json.dumps(legacy_view, ensure_ascii=False))

print()
if failures:
    print("FAILURES: " + ", ".join(failures))
    raise SystemExit(1)
print("all message model checks passed")
