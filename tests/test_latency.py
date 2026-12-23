"""TTFT, thinking lifecycle, and persisted latency metadata."""
from pathlib import Path
import importlib.util
import json
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("agent_latency_mod", ROOT / "benben-agent.py")
agent = importlib.util.module_from_spec(spec)
sys.argv = ["benben-agent.py"]
spec.loader.exec_module(agent)

failures = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else f" {detail}"))
    if not cond:
        failures.append(name)


class StreamClient:
    model = "m"
    reasoning = None
    supports_cancel = True
    last_reasoning_ignored = False
    last_stream_incomplete = False
    last_finish_reason = "stop"
    last_usage = {
        "prompt_tokens": 10,
        "completion_tokens": 5,
        "total_tokens": 15,
        "prompt_tokens_details": {"cached_tokens": 2},
    }
    last_turn_usage = {}
    last_turn_truncated = False
    last_prompt_tokens = None
    last_prompt_estimate = None

    def chat(self, messages, tools, on_delta=None, cancel_event=None):
        on_delta("thinking", "想")
        time.sleep(0.02)
        on_delta("thinking", "一下")
        time.sleep(0.01)
        on_delta("content", "你")
        on_delta("content", "好")
        return {
            "role": "assistant",
            "content": "你好",
            "reasoning_content": "想一下",
        }


class NonStreamClient(StreamClient):
    def chat(self, messages, tools, on_delta=None, cancel_event=None):
        time.sleep(0.01)
        return {
            "role": "assistant",
            "content": "好",
            "reasoning_content": "非流式思考",
        }


def run_once(client, *, stream=True):
    events = []
    end_events = []
    workspace = agent.Workspace(tempfile.mkdtemp(prefix="latency-ws-"))
    token = workspace.events.subscribe(lambda event: end_events.append(event))
    session = agent.create_session("m", workspace.root)
    session_path = Path(session.path)
    messages = [{"role": "system", "content": "test"}, {"role": "user", "content": "hi"}]
    ok = agent.run_turn(
        client,
        workspace,
        messages,
        1,
        show_thinking=True,
        session=session,
        emit=lambda kind, text: events.append((kind, text, {})),
        emit_data=lambda kind, text, data: events.append((kind, text, data)),
        stream=stream,
    )
    workspace.events.unsubscribe(token)
    records = [
        json.loads(line)
        for line in session_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    return ok, events, end_events, messages, records


print("== streaming latency ==")
ok, events, end_events, messages, records = run_once(StreamClient())
check("turn ok", ok)
by_kind = {}
for kind, text, data in events:
    by_kind.setdefault(kind, []).append((text, data))
thinking_deltas = by_kind.get("thinking_delta", [])
content_starts = by_kind.get("content_start", [])
thinking_ends = by_kind.get("thinking_end", [])
usage_live = by_kind.get("usage_live", [])
usage = by_kind.get("usage", [])
check("thinking delta emitted", len(thinking_deltas) >= 1, thinking_deltas)
check("first thinking delta has ttft", thinking_deltas and "thinking_ttft_ms" in thinking_deltas[0][1], thinking_deltas[:1])
check("first thinking delta is active", thinking_deltas and thinking_deltas[0][1].get("thinking_active") is True, thinking_deltas[:1])
check("thinking_end emitted", bool(thinking_ends), thinking_ends)
check("thinking_end has duration", thinking_ends and "thinking_duration_ms" in thinking_ends[0][1], thinking_ends[:1])
check("thinking_end marks complete", thinking_ends and thinking_ends[0][1].get("thinking_complete") is True, thinking_ends[:1])
check("content_start emitted", bool(content_starts), content_starts)
check("content_start has content ttft", content_starts and "content_ttft_ms" in content_starts[0][1], content_starts[:1])
check("content_start has thinking ttft", content_starts and "thinking_ttft_ms" in content_starts[0][1], content_starts[:1])
check("usage_live has latency data", usage_live and "content_ttft_ms" in usage_live[-1][1], usage_live[-1:])
check("usage text has think and ttft", usage and "think:" in usage[-1][0] and "ttft:" in usage[-1][0], usage[-1:])
check("usage data has thinking duration", usage and "thinking_duration_ms" in usage[-1][1], usage[-1:])
assistant = next((m for m in messages if m.get("role") == "assistant"), {})
check("assistant persisted thinking", assistant.get("_thinking") == "想一下", assistant)
check("assistant persisted timestamp", isinstance(assistant.get("_ts"), str) and bool(assistant["_ts"]), assistant)
check("assistant persisted latency", isinstance(assistant.get("_latency"), dict) and "thinking_duration_ms" in assistant["_latency"], assistant)
check("session file has latency", any(r.get("_latency") for r in records if r.get("role") == "assistant"), records)
check("turn_end has latency", any(e.name == "turn_end" and e.data.get("latency") for e in end_events), [e.name for e in end_events])

view = agent.history_view(messages, include_thinking=True)
thinking_items = [item for item in view if item.get("role") == "thinking"]
check("history includes thinking", len(thinking_items) == 1, view)
check("history thinking has duration", thinking_items and isinstance(thinking_items[0].get("duration_ms"), (int, float)), thinking_items[:1])
check("history thinking has ttft", thinking_items and isinstance(thinking_items[0].get("ttft_ms"), (int, float)), thinking_items[:1])
check("history default omits thinking", not any(item.get("role") == "thinking" for item in agent.history_view(messages)), agent.history_view(messages))
check("history items carry source index",
      all(isinstance(item.get("message_index"), int) for item in view),
      view)
check("history user/assistant carry timestamp",
      all(item.get("ts") for item in view if item.get("role") in ("user", "assistant")),
      view)

entries, meta, entry_meta = agent._tui_history_entries(messages, 1)
check("tui history has thinking row", any(role == "thinking" for role, _ in entries), entries)
check("tui history thinking meta has duration", meta and isinstance(next(iter(meta.values())).get("duration_ms"), (int, float)), meta)
check("tui history has message timestamp",
      any(isinstance(item.get("ts"), str) and item["ts"] for item in entry_meta.values()),
      entry_meta)

clean = agent.clean_assistant_message({"role": "assistant", "content": "x", "_latency": {"request_ms": 1}})
check("clean keeps latency", clean.get("_latency") == {"request_ms": 1}, clean)
check("clean keeps timestamp",
      agent.clean_assistant_message({
          "role": "assistant", "content": "x", "_ts": "2026-12-14T10:00:00",
      }).get("_ts") == "2026-12-14T10:00:00")
check("latency label formats", agent._thinking_latency_label(False, 1200, 200, 5) == "thinking · done · 1.2s · first 200ms · 5 chars", agent._thinking_latency_label(False, 1200, 200, 5))
# 一分钟以上的时长要转成 分/秒、小时/分，不能再写 68.4s / 3725.0s
check("long thinking label humanized",
      agent._thinking_latency_label(False, 68400, 200, 5).endswith("· 1 分 8 秒 · first 200ms · 5 chars"),
      agent._thinking_latency_label(False, 68400, 200, 5))
check("span formatting tiers",
      [agent._format_span_ms(ms) for ms in (999, 1400, 59600, 60000, 68400, 120000, 125000, 3725000)]
      == ["999ms", "1.4s", "59.6s", "1 分钟", "1 分 8 秒", "2 分钟", "2 分 5 秒", "1 小时 2 分"],
      [agent._format_span_ms(ms) for ms in (999, 1400, 59600, 60000, 68400, 120000, 125000, 3725000)])
check("compact latency text keeps machine format",
      agent._latency_text({"thinking_duration_ms": 68400, "content_ttft_ms": 1400}) == "think:68.4s ttft:1.4s",
      agent._latency_text({"thinking_duration_ms": 68400, "content_ttft_ms": 1400}))
check("message time old day",
      agent._format_message_time("2020-01-02T03:04:05") == "01-02 03:04",
      agent._format_message_time("2020-01-02T03:04:05"))
check("message time invalid", agent._format_message_time("bad") == "")

print("== non-stream latency ==")
ok2, events2, _, messages2, _ = run_once(NonStreamClient(), stream=False)
by_kind2 = {}
for kind, text, data in events2:
    by_kind2.setdefault(kind, []).append((text, data))
check("non-stream turn ok", ok2)
check("non-stream thinking event", bool(by_kind2.get("thinking")), by_kind2)
thinking_event = (by_kind2.get("thinking") or [("", {})])[0]
check("non-stream thinking complete", thinking_event[1].get("thinking_complete") is True, thinking_event)
check("non-stream no content ttft", "content_ttft_ms" not in thinking_event[1], thinking_event)
usage2 = (by_kind2.get("usage") or [("", {})])[-1]
check("non-stream usage has request", "req:" in usage2[0], usage2)
check("non-stream no fake ttft", "ttft:" not in usage2[0], usage2)
assistant2 = next((m for m in messages2 if m.get("role") == "assistant"), {})
check("non-stream persisted request latency", assistant2.get("_latency", {}).get("request_ms", 0) > 0, assistant2)

class InterleavedClient(StreamClient):
    def chat(self, messages, tools, on_delta=None, cancel_event=None):
        on_delta("thinking", "想")
        time.sleep(0.02)
        on_delta("content", "先")
        time.sleep(0.2)
        on_delta("thinking", "再想")
        on_delta("content", "后")
        return {
            "role": "assistant",
            "content": "先后",
            "reasoning_content": "想再想",
        }


print("== interleaved thinking duration ==")
ok3, events3, _, messages3, _ = run_once(InterleavedClient())
usage3 = [data for kind, _text, data in events3 if kind == "usage"][-1]
latency3 = usage3.get("thinking_duration_ms", 0)
request3 = usage3.get("request_ms", 0)
check("interleaved thinking excludes content gap",
      request3 > 200 and latency3 < request3 - 100,
      (latency3, request3))
assistant3 = next((m for m in messages3 if m.get("role") == "assistant"), {})
persisted3 = assistant3.get("_latency", {}).get("thinking_duration_ms", 0)
check("interleaved persisted duration matches",
      abs(persisted3 - latency3) < 0.01,
      assistant3.get("_latency"))

print("== CLI thinking status ==")
import contextlib
import io
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    printer = agent._CliStreamPrinter(flush_ms=0)
    printer.thinking("想")
    time.sleep(0.01)
    printer.end_thinking()
cli_out = buf.getvalue()
check("cli thinking prefix", "[thinking]" in cli_out, cli_out)
check("cli thinking done", "[thinking · done" in cli_out, cli_out)

buf2 = io.StringIO()
with contextlib.redirect_stdout(buf2):
    agent._print_thinking("一段思考")
plain_out = buf2.getvalue()
check("cli non-stream thinking done", "[thinking · done]" in plain_out, plain_out)

print()
if failures:
    print("FAILURES: %s" % ", ".join(failures))
    raise SystemExit(1)
print("all latency checks passed")
