#!/usr/bin/env python3
"""Canonical Message round-trip and its use in message constructors.

Run: python3 tests/test_message_model.py
"""
import importlib.util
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

print()
if failures:
    print("FAILURES: " + ", ".join(failures))
    raise SystemExit(1)
print("all message model checks passed")
