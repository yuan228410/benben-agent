from pathlib import Path
import importlib.util
import json
import os
import tempfile

HOME = tempfile.mkdtemp(prefix="session-repair-home-")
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


os.makedirs(agent.SESSIONS_DIR, exist_ok=True)
# 会话按工作区存放在子目录里，写进对应目录才扫描得到。
_session_dir = agent._session_workspace_dir("/tmp/ws")
os.makedirs(_session_dir, exist_ok=True)


def write_session(uuid, records, partial=None):
    path = os.path.join(_session_dir, f"001-20261113-{uuid}.jsonl")
    with open(path, "wb") as handle:
        for record in records:
            handle.write((json.dumps(record, ensure_ascii=False) + "\n").encode("utf-8"))
        if partial:
            handle.write(partial)
    return path


def load(uuid, system=True):
    messages = [{"role": "system", "content": "s"}] if system else []
    session = agent.load_session(uuid, messages)
    return messages, session


# ---------- trailing interrupted tool call ----------
path = write_session("aaaa1111", [
    {"_type": "meta", "version": 1, "uuid": "aaaa1111", "sequence": 1,
     "created": "2026-11-13T10:00:00", "model": "m", "workspace": "/tmp/ws"},
    {"role": "user", "content": "run both"},
    {"role": "assistant", "content": "", "tool_calls": [
        {"id": "c1", "type": "function", "function": {"name": "read_file", "arguments": "{}"}},
        {"id": "c2", "type": "function", "function": {"name": "search", "arguments": "{}"}},
    ]},
    {"role": "tool", "tool_call_id": "c1", "content": "ok"},
])
messages, session = load("aaaa1111")
tool_ids = [
    message.get("tool_call_id")
    for message in messages
    if message.get("role") == "tool"
]
check("trailing repair inserted missing", tool_ids == ["c1", "c2"], messages)
check("trailing repair content", "interrupted" in messages[-1]["content"], messages[-1])
persisted = open(path, encoding="utf-8").read()
check("trailing repair persisted", '"tool_call_id": "c2"' in persisted, persisted)
check("repair message persisted", "interrupted" in persisted, persisted)

messages2, _ = load("aaaa1111")
tool_ids2 = [
    message.get("tool_call_id")
    for message in messages2
    if message.get("role") == "tool"
]
check("trailing repair idempotent", tool_ids2 == ["c1", "c2"], tool_ids2)

# ---------- incomplete last line ----------
partial_path = write_session("bbbb2222", [
    {"_type": "meta", "version": 1, "uuid": "bbbb2222", "sequence": 2,
     "created": "2026-11-13T10:00:00", "model": "m", "workspace": "/tmp/ws"},
    {"role": "user", "content": "hello"},
], partial=b'{"role": "assistant"')
messages3, session3 = load("bbbb2222")
check("partial line skipped", [m.get("role") for m in messages3] == ["system", "user"], messages3)
check("partial line newline fixed", open(partial_path, "rb").read().endswith(b"\n"))
messages3.append({"role": "user", "content": "after repair"})
session3.log(messages3)
lines = open(partial_path, "rb").read().splitlines()
parsed = []
for line in lines:
    try:
        parsed.append(json.loads(line.decode("utf-8")))
    except (UnicodeDecodeError, json.JSONDecodeError):
        pass
check("new record parseable", any(
    record.get("role") == "user" and record.get("content") == "after repair"
    for record in parsed
), parsed)

# ---------- mid-history missing tool result ----------
mid_path = write_session("cccc3333", [
    {"_type": "meta", "version": 1, "uuid": "cccc3333", "sequence": 3,
     "created": "2026-11-13T10:00:00", "model": "m", "workspace": "/tmp/ws"},
    {"role": "user", "content": "first"},
    {"role": "assistant", "content": "", "tool_calls": [
        {"id": "m1", "type": "function", "function": {"name": "list_dir", "arguments": "{}"}},
    ]},
    {"role": "user", "content": "second"},
])
mid_messages, _ = load("cccc3333")
roles = [message.get("role") for message in mid_messages]
check(
    "mid-history repair order",
    roles == ["system", "user", "assistant", "tool", "user"],
    roles,
)
mid_again, _ = load("cccc3333")
check(
    "mid-history repair idempotent",
    [m.get("role") for m in mid_again] == ["system", "user", "assistant", "tool", "user"],
    mid_again,
)
check(
    "mid-history not appended to file",
    '"tool_call_id": "m1"' not in open(mid_path, encoding="utf-8").read(),
)

# ---------- 崩溃残尾：半截行要截掉，超长的完整行不能动 ----------
# 缺换行的修复以前只会补一个 \n，半截 JSON 行会被钉死在文件里，并让下一批
# 追加密在一起。现在改成先判断尾行是不是完整 JSON 再决定补换行还是截掉。
partial_path = write_session("dddd4444", [
    {"_type": "meta", "version": 1, "uuid": "dddd4444", "sequence": 4,
     "created": "2026-11-13T10:00:00", "model": "m", "workspace": "/tmp/ws"},
    {"role": "user", "content": "kept"},
], partial=b'{"role": "assistant", "content": "half wri')
check(
    "partial tail detected",
    agent._ensure_session_file_newline(partial_path) == "truncated",
)
kept = open(partial_path, "rb").read().split(b"\n")
check(
    "partial tail dropped, earlier lines intact",
    [json.loads(line).get("role") for line in kept if line] == [None, "user"],
    kept,
)
check(
    "file ends on a line boundary",
    open(partial_path, "rb").read().endswith(b"\n"),
)
with open(partial_path, "ab") as handle:
    handle.write((json.dumps({"role": "user", "content": "after crash"}) + "\n").encode())
tail_parsed = []
for line in open(partial_path, "rb").read().split(b"\n"):
    if not line:
        continue
    try:
        tail_parsed.append(json.loads(line.decode("utf-8")))
    except (UnicodeDecodeError, json.JSONDecodeError):
        pass
check(
    "append after repair stays parseable",
    any(record.get("content") == "after crash" for record in tail_parsed),
    tail_parsed,
)

# 图片以 base64 进会话，单行轻松超过 1 MiB；回扫窗口只看最后 1 MiB 时找不到
# 行首，误判成半截行会把一条完整记录整段砍掉（每次加载再砍一刀）。
big_path = os.path.join(_session_dir, "005-20261113-eeee5555.jsonl")
big_record = {"role": "user", "content": "x" * (1_500_000), "uuid": "eeee5555"}
with open(big_path, "wb") as handle:
    handle.write((json.dumps({"role": "user", "content": "small"}) + "\n").encode())
    handle.write(json.dumps(big_record).encode())  # 故意不写结尾换行
big_before = os.path.getsize(big_path)
big_result = agent._ensure_session_file_newline(big_path)
big_lines = [line for line in open(big_path, "rb").read().split(b"\n") if line]
check("oversized tail keeps its bytes", os.path.getsize(big_path) >= big_before, big_result)
check("oversized tail reported as newline fix", big_result is True, big_result)
check(
    "oversized tail still parses",
    len(big_lines) == 2 and json.loads(big_lines[1].decode("utf-8"))["uuid"] == "eeee5555",
    len(big_lines),
)

if failures:
    print("\nFAILURES:", ", ".join(failures))
    raise SystemExit(1)
print("\nFAILURES: none")
