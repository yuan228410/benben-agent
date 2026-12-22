"""Session replay on resume: only the last N turns are shown, nothing is removed.

The replay is display-only. These checks pin that down: the message list must
come back untouched, tool plumbing must be folded into one line, and the number
of replayed turns must be configurable (0 restores the old one-line output).
"""
import importlib.util
import os
import subprocess
import sys
import tempfile
from pathlib import Path

AGENT = str(Path(__file__).resolve().parents[1] / "benben-agent.py")
spec = importlib.util.spec_from_file_location("agent", AGENT)
agent = importlib.util.module_from_spec(spec)
spec.loader.exec_module(agent)

failures = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else f" {detail}"))
    if not cond:
        failures.append(name)


def user(text):
    return {"role": "user", "content": text}


def assistant(text):
    return {"role": "assistant", "content": text}


def tool_call(name):
    return {
        "role": "assistant",
        "content": "",
        "tool_calls": [{"id": f"c_{name}", "type": "function",
                        "function": {"name": name, "arguments": "{}"}}],
    }


def tool_result(text="ok"):
    return {"role": "tool", "content": text, "tool_call_id": "c"}


# A conversation with 8 user turns; each one calls a tool and answers.
conversation = []
for index in range(8):
    conversation.append(user(f"问题 {index}"))
    conversation.append(tool_call(f"read_file_{index}"))
    conversation.append(tool_result())
    conversation.append(assistant(f"回答 {index}"))


print("== turn selection ==")

body = agent.replay_history(conversation, 5, color=False)
check("shows exactly the last 5 questions",
      [f"问题 {i}" for i in range(3, 8)] == [q for q in [f"问题 {i}" for i in range(8)] if q in body],
      body)
check("drops older questions", "问题 2" not in body, body)
check("keeps their answers", "回答 7" in body and "回答 3" in body, body)
check("drops older answers", "回答 2" not in body, body)

check("turns=0 disables the replay", agent.replay_history(conversation, 0, color=False) == "")
check("negative turns disables it", agent.replay_history(conversation, -1, color=False) == "")
check("more turns than exist is harmless",
      agent.replay_history(conversation, 99, color=False).count("you> ") == 8)
check("empty history yields nothing", agent.replay_history([], 5, color=False) == "")

print("== display only ==")

before = [dict(message) for message in conversation]
agent.replay_history(conversation, 3, color=False)
check("messages are not mutated", conversation == before)

snapshot = [message.copy() for message in conversation]
agent.print_replay_history(conversation, 2, len(conversation))
check("printing does not mutate messages", conversation == snapshot)

print("== tool calls are folded ==")

body = agent.replay_history(conversation, 1, color=False)
check("tool result bodies are hidden", "tool_result" not in body and "ok" not in body.split("agent>")[-1], body)
check("tool calls collapse to one line", body.count("次工具调用") == 1, body)
check("summary names the tool", "read_file_7" in body, body)

# A turn with many distinct tools lists the first three and then "等".
busy = [user("做点事")]
for name in ("list_dir", "glob", "search", "read_file", "run_command"):
    busy.append(tool_call(name))
    busy.append(tool_result())
busy.append(assistant("做完了"))
body = agent.replay_history(busy, 1, color=False)
check("five calls are counted", "5 次工具调用" in body, body)
check("only three names are listed", "list_dir、glob、search 等" in body, body)

print("== special messages ==")

# The compact summary is a user message but must not count as a turn.
compacted = [{"role": "user", "content": agent.COMPACT_SUMMARY_MARK + "\n\n旧摘要", "_compact": True}]
compacted += conversation
check("compact summary does not count as a turn",
      agent.replay_history(compacted, 5, color=False).count("you> ") == 5)

# Tool images ride on a user message; it is not a turn either.
with_image = [user("看图")] + [{"role": "user", "content": "see image", "_tool_image": True}] + [assistant("看到了")]
body = agent.replay_history(with_image, 5, color=False)
check("tool image carrier is not a turn", body.count("you> ") == 1, body)

# A user turn with no text still shows something.
check("empty question gets a placeholder",
      "(无文字)" in agent.replay_history([{"role": "user", "content": ""}, assistant("hi")], 5, color=False))
check("image-only question says so",
      "(图片)" in agent.replay_history([{"role": "user", "content": "", "_images": ["a.png"]}], 5, color=False))

# A turn whose assistant only called tools has no answer block.
body = agent.replay_history([user("问问"), tool_call("search")], 1, color=False)
check("tool-only turn has no agent block", "agent> " not in body, body)

# Multiple assistant text blocks in one turn are all kept.
body = agent.replay_history(
    [user("q"), assistant("第一段"), tool_call("search"), tool_result(), assistant("第二段")], 1, color=False
)
check("every assistant text block is kept", "第一段" in body and "第二段" in body, body)

print("== markdown is rendered ==")

fmt = [user("表格"), assistant("| a | b |\n| --- | --- |\n| 1 | 2 |\n")]
body = agent.replay_history(fmt, 1, color=False)
check("replayed table is rendered", "│" in body and "| a | b |" not in body, body)
check("replayed bold is stripped of markers",
      "**" not in agent.replay_history([user("q"), assistant("**粗体**")], 1, color=False))
check("colour adds ANSI",
      "\x1b[" in agent.replay_history([user("q"), assistant("**粗体**")], 1, color=True))

print("== configuration ==")

defaults = agent.default_settings()
check("default is 5 turns", defaults.get("resume_history_turns") == 5, defaults.get("resume_history_turns"))
check("constant matches", agent.RESUME_HISTORY_TURNS == 5)

# Validation accepts 0 and in-range values, rejects nonsense.
for value, expected in ((0, 0), (3, 3), (200, 200)):
    errors = []
    normalised = agent._normalize_defaults({"resume_history_turns": value}, errors)
    check(f"accepts {value}",
          normalised.get("resume_history_turns") == expected and not errors,
          (normalised.get("resume_history_turns"), errors))
for bad in (201, -1, "5", 2.5, True):
    errors = []
    normalised = agent._normalize_defaults({"resume_history_turns": bad}, errors)
    check(f"rejects {bad!r}",
          normalised.get("resume_history_turns") == 5 and bool(errors),
          (normalised.get("resume_history_turns"), errors))

print("== CLI ==")

home = tempfile.mkdtemp(prefix="replay-cli-")
env = dict(os.environ, HOME=home, BENBEN_CONFIG=os.path.join(home, "config.json"))
# 会话按工作区分目录存放：这个文件的 meta 声明 workspace=home，
# 所以必须落在 home 对应的子目录里，否则启动时根本扫不到。
# 目录名用和运行期一致的规则算，但根目录是这次测试的临时 HOME。
_ws_dir = os.path.join(
    home, ".benben-agent", "sessions", agent._workspace_dir_name(os.path.realpath(home))
)
sessions = _ws_dir
os.makedirs(sessions, exist_ok=True)

# Build a session file directly: 4 turns, so a limit of 2 must hide the first.
records = [
    {"_type": "meta", "version": 1, "uuid": "abcdef01", "sequence": 1,
     "created": "2026-01-01T00:00:00", "model": "m", "workspace": home},
]
for index in range(4):
    records.append({"role": "user", "content": f"唯一编号问题{index}", "_ts": "t"})
    records.append({"role": "assistant", "content": f"唯一编号回答{index}", "_ts": "t"})
path = os.path.join(sessions, "001-20260101-abcdef01.jsonl")
with open(path, "w", encoding="utf-8") as handle:
    for record in records:
        handle.write(agent.json.dumps(record, ensure_ascii=False) + "\n")

import json as _json
# max_retries=0：base_url 是个死端口，默认的 5 次退避重试白白烧 30 秒（全量
# 里这个文件曾经是最慢的三个之一）。我们验的是恢复回放，不是重试。
with open(env["BENBEN_CONFIG"], "w", encoding="utf-8") as handle:
    _json.dump({"defaults": {"resume_history_turns": 2, "max_retries": 0}}, handle)

run = subprocess.run(
    [sys.executable, AGENT, "--no-env", "--base-url", "http://127.0.0.1:1/v1",
     "--api-key", "k", "-m", "m", "--yes", "-c", "abcdef01", "--version"],
    text=True, encoding="utf-8", errors="replace", capture_output=True, env=env, timeout=60,
)
check("--version exits early without resuming", run.returncode == 0, run.stderr[-400:])

# Now actually resume; the model call is never reached because we exit via stdin.
run = subprocess.run(
    [sys.executable, AGENT, "--no-env", "--base-url", "http://127.0.0.1:1/v1",
     "--api-key", "k", "-m", "m", "--yes", "-c", "abcdef01", "/exit\n"],
    input="/exit\n",
    text=True, encoding="utf-8", errors="replace", capture_output=True, env=env, timeout=60,
)
# /exit makes the agent stop on its own; a connection error from the fake
# base URL does not affect the replay we are checking.
# 只看“除了预期的连接失败之外没有别的 error”，比旧写法（看第一次 retry 之前
# 有没有 error）更严——max_retries=0 时根本没有 retry 行。
unexpected_errors = [
    line for line in run.stderr.splitlines()
    if line.startswith("error: ") and "Cannot reach" not in line
]
check("resume exits without crashing",
      "Traceback" not in run.stderr and not unexpected_errors,
      (run.stderr[-600:], unexpected_errors))
check("resume replays only the configured 2 turns",
      "唯一编号问题2" in run.stdout and "唯一编号问题3" in run.stdout
      and "唯一编号问题0" not in run.stdout and "唯一编号问题1" not in run.stdout,
      run.stdout[-1200:])
check("resume states the turn count", "最近 2 轮" in run.stdout, run.stdout[-600:])
check("resume points at the full context", "完整历史都在上下文里" in run.stdout, run.stdout[-600:])

# 0 turns restores the old behaviour: only the one-line banner.
with open(env["BENBEN_CONFIG"], "w", encoding="utf-8") as handle:
    _json.dump({"defaults": {"resume_history_turns": 0, "max_retries": 0}}, handle)
run = subprocess.run(
    [sys.executable, AGENT, "--no-env", "--base-url", "http://127.0.0.1:1/v1",
     "--api-key", "k", "-m", "m", "--yes", "-c", "abcdef01"],
    input="/exit\n",
    text=True, encoding="utf-8", errors="replace", capture_output=True, env=env, timeout=60,
)
check("0 turns prints no replay", "唯一编号问题" not in run.stdout, run.stdout[-800:])
check("0 turns still prints the banner", "resumed session:" in run.stdout, run.stdout[-800:])

print()
if failures:
    print(f"{len(failures)} failed: {failures}")
    sys.exit(1)
print("all session replay checks passed")
