from pathlib import Path
import importlib.util
import json
import os
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

AGENT = str(Path(__file__).resolve().parents[1] / "benben-agent.py")
spec = importlib.util.spec_from_file_location("agent", AGENT)
agent = importlib.util.module_from_spec(spec)
spec.loader.exec_module(agent)

failures = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else f" {detail}"))
    if not cond:
        failures.append(name)


class Handler(BaseHTTPRequestHandler):
    requests = []
    headers = []
    mode = "text"
    calls = 0
    lock = threading.Lock()

    def log_message(self, *args):
        pass

    def _json(self, payload):
        body = json.dumps(payload, ensure_ascii=False).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        Handler.headers.append({k.lower(): v for k, v in self.headers.items()})
        self._json({"models": [
            {"name": "models/gemini-2.5-pro"},
            {"name": "models/gemini-2.5-flash"},
        ]})

    def do_POST(self):
        raw = self.rfile.read(int(self.headers["Content-Length"]))
        payload = json.loads(raw)
        with Handler.lock:
            Handler.requests.append({"path": self.path, "payload": payload})
            Handler.headers.append({k.lower(): v for k, v in self.headers.items()})
            Handler.calls += 1
            call = Handler.calls
        if "streamGenerateContent" in self.path:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            chunks = [
                {"candidates": [{"content": {"role": "model", "parts": [
                    {"text": "think", "thought": True}
                ]}}]},
                {"candidates": [{"content": {"role": "model", "parts": [
                    {"text": "hel"}
                ]}}]},
                {"candidates": [{
                    "content": {"role": "model", "parts": [
                        {"functionCall": {"name": "list_dir", "args": {"path": "."}},
                         "thoughtSignature": "stream-sig"}
                    ]},
                    "finishReason": "STOP",
                }], "usageMetadata": {
                    "promptTokenCount": 7, "candidatesTokenCount": 4,
                    "totalTokenCount": 15, "thoughtsTokenCount": 4,
                }},
            ]
            for chunk in chunks:
                self.wfile.write(
                    ("data: " + json.dumps(chunk, ensure_ascii=False) + "\n\n").encode()
                )
                self.wfile.flush()
            return
        if Handler.mode == "tool" or (Handler.mode == "tool_then_text" and call == 1):
            parts = [
                {"text": "need list", "thought": True},
                {"text": "先看目录"},
                {"functionCall": {"name": "list_dir", "args": {"path": "."}},
                 "thoughtSignature": "sig-1"},
            ]
            finish = "STOP"
            usage = {
                "promptTokenCount": 12, "candidatesTokenCount": 8,
                "totalTokenCount": 25, "thoughtsTokenCount": 5,
                "cachedContentTokenCount": 3,
            }
        else:
            parts = [{"text": "think", "thought": True}, {"text": "done"}]
            finish = "STOP"
            usage = {
                "promptTokenCount": 9, "candidatesTokenCount": 2,
                "totalTokenCount": 11, "thoughtsTokenCount": 0,
            }
        self._json({
            "candidates": [{
                "content": {"role": "model", "parts": parts},
                "finishReason": finish,
            }],
            "usageMetadata": usage,
        })


server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
threading.Thread(target=server.serve_forever, daemon=True).start()
BASE = f"http://127.0.0.1:{server.server_port}/v1beta"
ws = agent.Workspace(tempfile.mkdtemp(prefix="benben-gemini-ws-"))


def client(**kwargs):
    return agent.GeminiClient(BASE, "secret", "gem-test", timeout=5, **kwargs)


print("== protocol factory ==")
built = agent.build_client(agent.Connection(
    BASE, "gem-test", "gemini-generate-content", "secret"
))
check("factory builds GeminiClient", isinstance(built, agent.GeminiClient), type(built))
check("protocol registered", "gemini-generate-content" in agent.API_FORMATS)
check("preset formats unchanged", "gemini-generate-content" not in agent.PRESET_API_FORMATS)

print("== request translation ==")
Handler.mode = "text"
Handler.calls = 0
Handler.requests.clear()
Handler.headers.clear()
messages = [
    {"role": "system", "content": "SYS"},
    {"role": "user", "content": [
        {"type": "text", "text": "看这个图"},
        {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}},
    ]},
    {"role": "assistant", "content": "先看目录", "tool_calls": [
        {"id": "t1", "type": "function",
         "function": {"name": "list_dir", "arguments": "{\"path\":\".\"}"}}
    ], "_gemini_call_signatures": ["sig-1"]},
    {"role": "tool", "tool_call_id": "t1", "content": "a.txt"},
    {"role": "user", "content": "继续"},
]
tools = [{
    "type": "function",
    "function": {
        "name": "list_dir",
        "description": "list",
        "parameters": {
            "type": "object",
            "properties": {"path": {"type": "string"}},
            "additionalProperties": False,
        },
    },
}]
c = client()
result = c.chat(messages, tools)
sent = Handler.requests[-1]["payload"]
check("generateContent path", Handler.requests[-1]["path"].endswith(":generateContent"),
      Handler.requests[-1]["path"])
check("api key header", Handler.headers[-1].get("x-goog-api-key") == "secret",
      Handler.headers[-1])
check("system instruction", sent["systemInstruction"] == {"parts": [{"text": "SYS"}]}, sent)
contents = sent["contents"]
check("contents count", len(contents) == 3, contents)
user = contents[0]
check("user role", user["role"] == "user", user)
check("user text", user["parts"][0] == {"text": "看这个图"}, user["parts"])
check("user image inline data", user["parts"][1] == {
    "inlineData": {"mimeType": "image/png", "data": "AAAA"}
}, user["parts"])
assistant = contents[1]
check("assistant role model", assistant["role"] == "model", assistant)
check("assistant text", assistant["parts"][0] == {"text": "先看目录"}, assistant["parts"])
check("assistant function call signature", assistant["parts"][1] == {
    "functionCall": {"id": "t1", "name": "list_dir", "args": {"path": "."}},
    "thoughtSignature": "sig-1",
}, assistant["parts"])
check("tool function response", contents[2]["parts"][0] == {
    "functionResponse": {
        "id": "t1", "name": "list_dir", "response": {"result": "a.txt"}
    }
}, contents[2])
check("later user merged into user turn",
      contents[2]["role"] == "user"
      and contents[2]["parts"][1] == {"text": "继续"},
      contents[2])
check("tools converted", sent["tools"] == [{"functionDeclarations": [{
    "name": "list_dir",
    "description": "list",
    "parameters": {
        "type": "object",
        "properties": {"path": {"type": "string"}},
    },
}]}], sent.get("tools"))
check("additionalProperties stripped",
      "additionalProperties" not in sent["tools"][0]["functionDeclarations"][0]["parameters"])
check("max output", sent["generationConfig"]["maxOutputTokens"] == 8192, sent)
check("response text", result["content"] == "done", result)
check("response reasoning", result.get("reasoning_content") == "think", result)
check("response usage", c.last_usage == {
    "prompt_tokens": 9,
    "completion_tokens": 2,
    "total_tokens": 11,
}, c.last_usage)

print("== tool call response and round trip ==")
Handler.mode = "tool"
Handler.calls = 0
c = client()
result = c.chat([{"role": "user", "content": "hi"}], tools)
check("tool finish reason", c.last_finish_reason == "tool_calls", c.last_finish_reason)
check("tool call parsed", result["tool_calls"][0]["function"]["name"] == "list_dir", result)
check("tool signature preserved",
      result.get("_gemini_call_signatures") == ["sig-1"], result)
clean = agent.clean_assistant_message(result)
check("clean keeps gemini signature",
      clean.get("_gemini_call_signatures") == ["sig-1"], clean)
check("tool usage maps thinking", c.last_usage.get("completion_tokens_details") == {
    "reasoning_tokens": 5
}, c.last_usage)
check("tool usage maps cached", c.last_usage.get("prompt_tokens_details") == {
    "cached_tokens": 3
}, c.last_usage)

Handler.mode = "tool_then_text"
Handler.calls = 0
Handler.requests.clear()
c = client()
events = []
turn_messages = [{"role": "system", "content": "SYS"}, {"role": "user", "content": "看看目录"}]
ok = agent.run_turn(c, ws, turn_messages, 3, emit=lambda kind, text: events.append((kind, text)))
check("turn ok", ok)
check("two calls", len(Handler.requests) == 2, len(Handler.requests))
second = Handler.requests[1]["payload"]["contents"]
check("second request includes functionCall",
      any(p.get("functionCall", {}).get("name") == "list_dir"
          for item in second for p in item.get("parts", [])), second)
check("second request includes functionResponse",
      any(p.get("functionResponse", {}).get("name") == "list_dir"
          for item in second for p in item.get("parts", [])), second)
check("second request keeps signature",
      any(p.get("thoughtSignature") == "sig-1"
          for item in second for p in item.get("parts", [])), second)

print("== streaming ==")
Handler.mode = "text"
Handler.calls = 0
Handler.requests.clear()
deltas = []
c = client()
result = c.chat(
    [{"role": "user", "content": "stream"}], tools,
    on_delta=lambda kind, text: deltas.append((kind, text)),
)
path = Handler.requests[-1]["path"]
check("stream endpoint", "streamGenerateContent" in path and "alt=sse" in path, path)
check("stream thinking delta", ("thinking", "think") in deltas, deltas)
check("stream content deltas",
      [text for kind, text in deltas if kind == "content"] == ["hel"], deltas)
check("stream tool call parsed",
      result["tool_calls"][0]["function"]["name"] == "list_dir", result)
check("stream signature", result.get("_gemini_call_signatures") == ["stream-sig"], result)
check("stream finish", c.last_finish_reason == "tool_calls", c.last_finish_reason)
check("stream usage thinking", c.last_usage.get("completion_tokens_details") == {
    "reasoning_tokens": 4
}, c.last_usage)

print("== call ids and usage compatibility ==")
check("gemini-2.5 omits function call ids",
      agent._gemini_includes_call_ids("gemini-2.5-pro") is False)
check("gemini-3 keeps function call ids",
      agent._gemini_includes_call_ids("gemini-3-pro") is True)
check("unknown model keeps function call ids",
      agent._gemini_includes_call_ids("gem-test") is True)
tool_usage = agent._gemini_usage({
    "promptTokenCount": 10, "toolUsePromptTokenCount": 5,
    "candidatesTokenCount": 2, "thoughtsTokenCount": 3,
    "totalTokenCount": 20,
})
check("usage includes tool prompt tokens",
      tool_usage == {
          "prompt_tokens": 15,
          "completion_tokens": 5,
          "total_tokens": 20,
          "completion_tokens_details": {"reasoning_tokens": 3},
      }, tool_usage)
check("content filter finish mapping",
      agent._gemini_finish_reason("IMAGE_SAFETY", False) == "content_filter")

print("== reasoning config ==")
payload_high = client(reasoning=agent.ReasoningConfig("high"))._build_payload(
    [{"role": "user", "content": "hi"}], []
)
check("thinking high budget",
      payload_high["generationConfig"]["thinkingConfig"] == {
          "thinkingBudget": 6144, "includeThoughts": True
      }, payload_high["generationConfig"])
payload_off = client(reasoning=agent.ReasoningConfig("off"))._build_payload(
    [{"role": "user", "content": "hi"}], []
)
check("thinking off budget",
      payload_off["generationConfig"]["thinkingConfig"] == {
          "thinkingBudget": 0, "includeThoughts": False
      }, payload_off["generationConfig"])

print("== image/error ==")
try:
    client().chat([{"role": "user", "content": [
        {"type": "image_url", "image_url": {"url": "data:image/bmp;base64,AAAA"}}
    ]}], [])
    check("bmp rejected", False)
except agent.ChatError as exc:
    check("bmp rejected", "Gemini does not support image/bmp" in str(exc), str(exc))

print("== list models ==")
Handler.headers.clear()
models = client().list_models()
check("models stripped and natural sorted",
      models == ["gemini-2.5-flash", "gemini-2.5-pro"], models)
check("models request uses api key header",
      Handler.headers[-1].get("x-goog-api-key") == "secret", Handler.headers[-1])

server.shutdown()
print()
print("FAILURES:", failures if failures else "none")
if failures:
    raise SystemExit(1)
