#!/usr/bin/env python3
"""上下文查看器：只读快照、原始请求脱敏、CLI/TUI/Web 接线。

Run: python3 tests/test_context_inspect.py
"""
import importlib.util
import json
import os
import sys
import tempfile
from pathlib import Path

home = tempfile.mkdtemp(prefix="context-inspect-")
os.environ["HOME"] = home
os.environ["BENBEN_CONFIG"] = os.path.join(home, "config.json")

ROOT = Path(__file__).resolve().parents[1]
AGENT = ROOT / "benben-agent.py"
spec = importlib.util.spec_from_file_location("agent_context_inspect", str(AGENT))
agent = importlib.util.module_from_spec(spec)
sys.modules["agent_context_inspect"] = agent
sys.argv = ["benben-agent.py"]
spec.loader.exec_module(agent)

failures = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else f"  {detail}"))
    if not cond:
        failures.append(name)


tools = [{
    "type": "function",
    "function": {
        "name": "demo_tool",
        "description": "A demo tool.",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Target path"},
            },
            "required": ["path"],
        },
    },
}]
messages = [
    {"role": "system", "content": "SYSTEM PROMPT"},
    {
        "role": "user",
        "content": [
            {"type": "text", "text": "look at this"},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}},
        ],
        "_ts": "12:00:00",
    },
    {
        "role": "assistant",
        "content": "",
        "tool_calls": [{
            "id": "call_1",
            "type": "function",
            "function": {"name": "demo_tool", "arguments": '{"path":"a.txt"}'},
        }],
        "_ts": "12:00:01",
        "_thinking": "local only",
    },
    {
        "role": "tool",
        "tool_call_id": "call_1",
        "content": "tool output",
        "_duration_ms": 42,
    },
    {"role": "user", "content": "older summary", "_compact": True},
]

workspace = agent.Workspace(tempfile.mkdtemp(prefix="context-ws-"))
info = agent.ModelRegistry(use_file=False).resolve("custom", "test-model")
client = agent.ChatClient("http://127.0.0.1:1/v1", "secret-key", "test-model")

# ---- helper: summary + opt-in sections ---------------------------------
summary = agent.build_context_inspection(
    workspace, client, messages, info,
    session="abc12345", connection="local", api_format="chat",
    tools=tools, part="summary", running=True, stream=True,
)
check("summary ok", summary.get("ok") is True, summary)
check("summary has no body by default", "body" not in summary, summary.keys())
check("summary counts messages", summary["summary"]["messages"]["total"] == 5,
      summary["summary"]["messages"])
check("summary counts tools", summary["summary"]["tools"]["count"] == 1,
      summary["summary"]["tools"])
check("summary exposes parts", summary["summary"]["parts"] == list(agent.CONTEXT_INSPECT_PARTS),
      summary["summary"]["parts"])
check("summary flags running", summary["summary"]["running"] is True, summary["summary"])

system_data = agent.build_context_inspection(
    workspace, client, messages, info, tools=tools, part="system",
)
check("system section", system_data.get("system") == "SYSTEM PROMPT", system_data.get("system"))

tools_data = agent.build_context_inspection(
    workspace, client, messages, info, tools=tools, part="tools",
)
check("tools section keeps schema", tools_data["tools"][0]["function"]["name"] == "demo_tool")
check("tools text lists parameters", "path (string, required)" in tools_data["tools_text"],
      tools_data["tools_text"])

nested_tools = [{
    "type": "function",
    "function": {
        "name": "nested_tool",
        "description": "Nested schema.",
        "parameters": {
            "type": "object",
            "properties": {
                "items": {
                    "type": "array",
                    "description": "Rows.",
                    "items": {
                        "type": "object",
                        "properties": {
                            "mode": {"type": "string", "enum": ["a", "b"]},
                            "count": {"type": "integer", "minimum": 1, "maximum": 9},
                        },
                        "required": ["mode"],
                    },
                },
            },
            "required": ["items"],
        },
    },
}]
nested_text = agent.format_context_tools(nested_tools)
check("tools text shows nested array", "items (array<object>, required)" in nested_text, nested_text)
check("tools text shows nested required field", "mode (string, required)" in nested_text, nested_text)
check("tools text shows enum", "[enum: a|b]" in nested_text, nested_text)
check("tools text shows numeric bounds", "[min=1; max=9]" in nested_text, nested_text)

body_data = agent.build_context_inspection(
    workspace, client, messages, info, tools=tools, part="body",
)
body = body_data.get("body", "")
check("body skips system", "SYSTEM PROMPT" not in body, body)
check("body keeps user text", "look at this" in body, body)
check("body replaces image bytes", "[图片]" in body and "AAAA" not in body, body)
check("body keeps tool calls", "demo_tool" in body and "a.txt" in body, body)
check("body keeps tool result", "tool output" in body, body)
check("body marks compaction", "上下文摘要" in body and "older summary" in body, body)
check("body hides local thinking", "local only" not in body, body)

raw_data = agent.build_context_inspection(
    workspace, client, messages, info, tools=tools, part="raw", stream=True,
)
raw_text = json.dumps(raw_data["raw"], ensure_ascii=False)
check("raw includes stream", raw_data["raw"].get("stream") is True, raw_data["raw"])
check("raw includes stream_options", raw_data["raw"].get("stream_options") == {"include_usage": True},
      raw_data["raw"].get("stream_options"))
check("raw omits base64", "AAAA" not in raw_text and "base64 图片已省略" in raw_text, raw_text[:200])
check("raw omits local keys", '"_ts"' not in raw_text and '"_thinking"' not in raw_text, raw_text[:300])
check("raw omits api key", "secret-key" not in raw_text, raw_text[:200])

# Anthropic keeps image bytes as source.data (a bare base64 string), not a
# data URL. It must be redacted there too.
anthropic_client = agent.AnthropicClient(
    "http://127.0.0.1:1", "secret-key", "test-model",
)
anthropic_raw = agent.build_context_inspection(
    workspace, anthropic_client, messages, info, tools=tools, part="raw",
)["raw"]
anthropic_text = json.dumps(anthropic_raw, ensure_ascii=False)
check("anthropic raw omits base64", "AAAA" not in anthropic_text,
      anthropic_text[:300])
check("anthropic raw keeps image metadata",
      "image/png" in anthropic_text and "图片已省略" in anthropic_text,
      anthropic_text[:300])

all_data = agent.build_context_inspection(
    workspace, client, messages, info, tools=tools, part="all",
)
check("all includes every section",
      all(key in all_data for key in ("system", "tools", "body", "raw")),
      all_data.keys())
report = agent.format_context_report(all_data)
check("report labels every section",
      all(label in report for label in ("汇总", "系统提示词", "工具提示词", "正文", "原始请求")),
      report[:300])

check("Chinese aliases resolve", agent.context_part_from_argument("提示词") == "system")
try:
    agent.context_part_from_argument("nope")
except ValueError as exc:
    check("bad part is rejected", "用法" in str(exc), exc)
else:
    check("bad part is rejected", False, "no ValueError")

# ---- wiring: slash command, API, Web modal, TUI blocks -----------------
source = AGENT.read_text(encoding="utf-8")
check("slash command is shared", agent.SLASH_BY_NAME["context"].scopes == agent.BOTH,
      agent.SLASH_BY_NAME["context"].scopes)
check("slash command has subcommands",
      {"summary", "system", "tools", "body", "raw", "all"}
      <= {node.word for node in agent.SLASH_BY_NAME["context"].children},
      [node.word for node in agent.SLASH_BY_NAME["context"].children])
check("context route registered",
      'router.add("GET", "/api/context", route_get_api_context' in source)
check("context route is read-only",
      'def route_get_api_context' in source
      and 'self._json(200, data)' in source)
check("web menu wires context", 'id="session-context"' in agent.WEB_HTML
      and "openContextModal(session.uuid)" in agent.WEB_HTML)
check("web modal exists", 'id="context-modal"' in agent.WEB_HTML
      and 'id="context-view"' in agent.WEB_HTML)
check("web slash dispatches context",
      "const contextMatch = auto ? null : text.match(/^\\/context" in agent.WEB_HTML)
check("web uses lazy endpoint",
      '"/api/context?session="' in agent.WEB_HTML)
check("web help documents context", "/context [summary|system|tools|body|raw|all]" in agent.WEB_HTML)
check("tui renders collapsible context", '"context_block"' in source
      and "context_overrides" in source)

print()
if failures:
    print("FAILURES: %s" % ", ".join(failures))
    raise SystemExit(1)
print("all context inspection checks passed")
