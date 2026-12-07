"""两种协议里的 prompt cache 标记。

Anthropic 只在请求里显式标了 cache_control 才缓存前缀；不标的话几百上千
token 的系统提示和工具 schema 每一轮都按全价重算。OpenAI Responses 按
prompt_cache_key 把请求分到同一个缓存分片，不给这个键就只能听天由命。

这里钉住：
1. Anthropic 的 system 和最后一个 tool 都带 cache_control，且不超过 4 个；
2. 网关不认这个字段时能降级一次，之后不再发，避免每轮都先失败；
3. Responses 带 prompt_cache_key，空值时干脆不发；
4. ChatCompletions 的 payload 不受影响（没有主动缓存接口，盲加字段会被
   严格的网关判 400）。
"""
from pathlib import Path
import importlib.util
import json
import os
import tempfile

HOME = tempfile.mkdtemp(prefix="cache-home-")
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


TOOLS = [
    {"type": "function", "function": {"name": "read_file", "description": "read",
                                      "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {"name": "write_file", "description": "write",
                                      "parameters": {"type": "object", "properties": {}}}},
]
MESSAGES = [{"role": "system", "content": "你叫笨笨"}, {"role": "user", "content": "hi"}]


def breakpoints(payload):
    return json.dumps(payload).count('"cache_control"')


# ---------- Anthropic ----------
anthropic = agent.AnthropicClient("http://x", "k", "m")
payload = anthropic._build_payload(MESSAGES, TOOLS)

check("anthropic system is a block list", isinstance(payload["system"], list),
      payload.get("system"))
check("anthropic system carries cache_control",
      payload["system"][0].get("cache_control", {}).get("type") == "ephemeral",
      payload["system"])
check("anthropic last tool carries cache_control",
      payload["tools"][-1].get("cache_control", {}).get("type") == "ephemeral",
      payload["tools"][-1])
check("anthropic only marks the last tool",
      "cache_control" not in payload["tools"][0], payload["tools"][0])
check("anthropic stays within the 4-breakpoint limit",
      0 < breakpoints(payload) <= 4, breakpoints(payload))
check("anthropic messages are untouched",
      '"cache_control"' not in json.dumps(payload["messages"]))

# 没有工具时 system 仍然要能被缓存
bare = anthropic._build_payload(MESSAGES, [])
check("anthropic caches system even without tools",
      bare["system"][0].get("cache_control", {}).get("type") == "ephemeral",
      bare.get("system"))
check("anthropic omits tools key when empty", "tools" not in bare)

# ---------- 降级 ----------
off = agent.AnthropicClient("http://x", "k", "m")
off.supports_cache_control = False
plain = off._build_payload(MESSAGES, TOOLS)
check("disabled caching removes every marker", breakpoints(plain) == 0, plain)
check("disabled caching keeps system usable",
      plain["system"] == [{"type": "text", "text": "你叫笨笨"}], plain["system"])

check("rejection detected from the message",
      agent._mentions_cache_control(Exception("HTTP 400: unknown field cache_control")))
check("unrelated 400 is not mistaken for a rejection",
      not agent._mentions_cache_control(Exception("HTTP 400: model not found")))

# 降级只发生一次，且之后不再发送该字段
retry = agent.AnthropicClient("http://x", "k", "m")
seen = []


def fake_mode(messages, tools, on_delta, cancel_event):
    seen.append(breakpoints(retry._build_payload(messages, tools)))
    if retry.supports_cache_control:
        raise agent.ChatError("HTTP 400: cache_control is not supported")
    return {"ok": True}


retry._chat_with_mode = fake_mode
result = retry.chat(MESSAGES, TOOLS, on_delta=lambda *_: None)
check("falls back and succeeds", result == {"ok": True}, result)
check("retried exactly once", len(seen) == 2, seen)
check("retry dropped the markers", seen[0] > 0 and seen[1] == 0, seen)
check("stays disabled afterwards", retry.supports_cache_control is False)

# 无关的 400 不该关掉缓存
strict = agent.AnthropicClient("http://x", "k", "m")


def failing_mode(messages, tools, on_delta, cancel_event):
    raise agent.ChatError("HTTP 400: model not found")


strict._chat_with_mode = failing_mode
try:
    strict.chat(MESSAGES, TOOLS, on_delta=lambda *_: None)
except agent.ChatError:
    pass
check("unrelated failure keeps caching enabled", strict.supports_cache_control is True)

# ---------- Responses ----------
responses = agent.ResponsesClient("http://x/v1", "k", "m")
default_payload = responses._build_payload(MESSAGES, TOOLS)
check("responses omits prompt_cache_key by default",
      "prompt_cache_key" not in default_payload, default_payload)

responses.cache_key = "a1b2c3d4"
keyed = responses._build_payload(MESSAGES, TOOLS)
check("responses sends prompt_cache_key", keyed.get("prompt_cache_key") == "a1b2c3d4",
      keyed.get("prompt_cache_key"))
check("responses keeps store disabled", keyed.get("store") is False, keyed.get("store"))

# ---------- ChatCompletions ----------
chat = agent.ChatClient("http://x/v1", "k", "m")
chat.cache_key = "should-be-ignored"
chat_payload = chat._build_payload(MESSAGES, TOOLS)
# 严格网关遇到不认识的字段会直接 400，ChatCompletions 没有官方的主动缓存
# 参数，所以这里一个都不加。
check("chat completions adds no cache field",
      "prompt_cache_key" not in chat_payload and "cache_control" not in json.dumps(chat_payload),
      sorted(chat_payload))

print()
print("FAILURES:", failures if failures else "none")
raise SystemExit(1 if failures else 0)
