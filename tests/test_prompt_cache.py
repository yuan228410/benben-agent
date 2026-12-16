"""两种协议里的 prompt cache 标记。

Anthropic 只在请求里显式标了 cache_control 才缓存前缀；不标的话几百上千
token 的系统提示和工具 schema 每一轮都按全价重算。OpenAI Responses 按
prompt_cache_key 把请求分到同一个缓存分片，不给这个键就只能听天由命。

这里钉住：
1. Anthropic 的 system 和最后一个 tool 都带 cache_control，且不超过 4 个；
2. 网关不认这个字段时能降级一次，之后不再发，避免每轮都先失败；
3. Responses 带 prompt_cache_key，空值时干脆不发；
4. Chat 和 Responses 均按会话发送路由键，不依赖模型名。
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
      agent._unsupported_option('unknown field cache_control', 'cache_control'))
check("unrelated 400 is not mistaken for a rejection",
      not agent._unsupported_option('model not found', 'cache_control'))

# 降级只发生一次，且之后不再发送该字段
retry = agent.AnthropicClient("http://x", "k", "m")
seen = []


def fake_mode(messages, tools, on_delta, cancel_event):
    seen.append(breakpoints(retry._build_payload(messages, tools)))
    if retry.supports_cache_control:
        raise agent._CacheOptionRejected("HTTP 400: cache_control is not supported")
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
chat.cache_key = ""
chat_payload = chat._build_payload(MESSAGES, TOOLS)
# 未设置会话键时保持原请求格式。
check("chat completions adds no cache field",
      "prompt_cache_key" not in chat_payload and "cache_control" not in json.dumps(chat_payload),
      sorted(chat_payload))

# 缓存提示与用量字段不能改变会话正文或把未知值显示成零。
import copy
from unittest.mock import patch
history = MESSAGES + [
    {'role': 'assistant', 'content': '', 'tool_calls': [
        {'id': 'call_1', 'type': 'function', 'function': {'name': 'read_file', 'arguments': '{}'}}]},
    {'role': 'tool', 'tool_call_id': 'call_1', 'content': '合成结果'},
    {'role': 'assistant', 'content': '完成'}, {'role': 'user', 'content': '继续'}]
original = copy.deepcopy(history)
marked = agent.AnthropicClient('http://x/v1', 'k', 'm')._build_payload(history, TOOLS)
check('工具和系统加两个历史断点', breakpoints(marked) == 4)
check('缓存断点不修改原始消息', history == original)
check('工具结果和最后一轮有断点', all('cache_control' in marked['messages'][i]['content'][-1] for i in (-3, -1)))
check('未上报不等于零', agent._cache_metrics({'prompt_tokens': 50}) == {'input': 50})
check('明确零命中', agent._cache_metrics({'prompt_tokens': 50, 'prompt_cache_hit_tokens': 0})['hit'] == 0)
check('读写与普通输入分离', agent._cache_metrics({'prompt_tokens': 2000, 'prompt_cache_hit_tokens': 1500,
      'cache_creation_input_tokens': 200}) == dict(input=2000, cached=1500, write=200, new=300, hit=75))
for alias in ('B12-Standard-6', 'B15-Standard-6.1', 'B18-Standard-6.3', 'B-other'):
    client = agent.ChatClient('http://x/v1', 'k', alias)
    client.cache_key = 'test-session'
    sent = []
    def capture(url, payload, **kwargs):
        sent.append(payload)
        return {'choices': [{'message': {'role': 'assistant', 'content': 'OK'}, 'finish_reason': 'stop'}]}
    with patch.object(client, '_request', side_effect=capture):
        client.chat(MESSAGES, TOOLS)
    expected = 'test-session'
    check('Chat 别名路由 ' + alias, len(sent) == 1 and sent[0].get('prompt_cache_key') == expected)

for cls in (agent.ChatClient, agent.ResponsesClient):
    client = cls('http://x/v1', 'k', 'Deepseek-V4.1-Flash')
    client.cache_key = 'test-session'
    check('携带会话键 ' + cls.__name__, client._build_payload(MESSAGES, TOOLS).get('prompt_cache_key') == 'test-session')
    with patch.object(client, '_chat_with_mode', side_effect=[agent._CacheOptionRejected('HTTP 400: unsupported prompt_cache_key'), {'content':'ok'}]) as calls:
        check('不支持时只重试一次 ' + cls.__name__, client.chat(MESSAGES, TOOLS)['content'] == 'ok' and calls.call_count == 2)
    check('后续不再带键 ' + cls.__name__, 'prompt_cache_key' not in client._build_payload(MESSAGES, TOOLS))

print()
print("FAILURES:", failures if failures else "none")
raise SystemExit(1 if failures else 0)
