from pathlib import Path
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile

HOME = tempfile.mkdtemp(prefix="session-home-")
os.environ["HOME"] = HOME
AGENT = str(Path(__file__).resolve().parents[1] / "benben-agent.py")
spec = importlib.util.spec_from_file_location("agent", AGENT)
agent = importlib.util.module_from_spec(spec)
spec.loader.exec_module(agent)

failures = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else f" {detail}"))
    if not cond:
        failures.append(name)


os.makedirs(agent.SESSIONS_DIR, exist_ok=True)
# 会话现在按工作区分目录存放：写进该工作区自己的子目录，扫描才看得见。
session_dir = agent._session_workspace_dir("/tmp/ws")
os.makedirs(session_dir, exist_ok=True)
path = os.path.join(session_dir, "001-20261111-a1b2c3d4.jsonl")
records = [
    {"_type": "meta", "version": 1, "uuid": "a1b2c3d4", "sequence": 1,
     "created": "2026-11-11T10:00:00", "model": "m", "workspace": "/tmp/ws"},
    {"role": "user", "content": "第一个问题"},
    {"role": "assistant", "content": "回答一"},
    {"role": "user", "content": "第二个问题"},
    {"role": "assistant", "content": "回答二"},
    {"_type": "compact", "version": 1, "keep": 1, "tail_count": 2,
     "summary": "摘要内容"},
    {"role": "user", "content": "保留的问题"},
    {"role": "assistant", "content": "保留的回答"},
]
with open(path, "w", encoding="utf-8") as handle:
    for record in records:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")

rows = agent.session_summaries()
check("one session", len(rows) == 1, rows)
row = rows[0]
check("uuid", row["uuid"] == "a1b2c3d4", row)
check("title from first user", row["title"] == "第一个问题", row)
check("count after compact", row["count"] == 3, row)
check("meta model", row["model"] == "m", row)
check("meta workspace", row["workspace"] == "/tmp/ws", row)

original_count = agent._scan_session_summary
calls = []


def counting(target, key):
    calls.append(target)
    return original_count(target, key)


agent._SESSION_SUMMARY_CACHE.clear()
agent._scan_session_summary = counting
agent.session_summaries()
agent.session_summaries()
check("cache avoids recount", len(calls) == 1, calls)

with open(path, "a", encoding="utf-8") as handle:
    handle.write(json.dumps({"role": "user", "content": "新消息"}, ensure_ascii=False) + "\n")
rows2 = agent.session_summaries()
check("cache invalidated", len(calls) == 2, calls)
check("new count", rows2[0]["count"] == 4, rows2[0])

new_session = agent.create_session("m", "/tmp/ws")
check("new session in workspace dir",
      os.path.dirname(new_session.path) == agent._session_workspace_dir("/tmp/ws"),
      new_session.path)
# 留一个第二会话，后面的列表/解析断言需要两条记录。
second_path = os.path.join(agent._session_workspace_dir("/tmp/ws"), "002-20261111-b2c3d4e5.jsonl")
with open(second_path, "w", encoding="utf-8") as handle:
    handle.write(json.dumps({
        "_type": "meta", "version": 1, "uuid": "b2c3d4e5", "sequence": 2,
        "created": "2026-11-11T10:00:00", "model": "m", "workspace": "/tmp/ws",
    }, ensure_ascii=False) + "\n")
os.remove(new_session.path)

# ---------- command helpers ----------
rows = agent.session_summaries()
check("two sessions listed", len(rows) == 2, rows)
lines = agent.format_session_list(rows, "a1b2c3d4")
check("list has header", lines[0].startswith("  #"), lines)
check("list marks current", any(line.startswith("*") and "a1b2c3d4" in line for line in lines), lines)
check("resolve by number", agent.resolve_session_ref("1", rows)["uuid"] == rows[0]["uuid"])
check("resolve by uuid", agent.resolve_session_ref("a1b2c3d4", rows)["uuid"] == "a1b2c3d4")
try:
    agent.resolve_session_ref("99", rows)
    check("resolve out of range", False)
except agent.SessionError:
    check("resolve out of range", True)

# ---------- titles ----------
session_obj = agent.Session(path, "a1b2c3d4", 1)
check("set title", session_obj.set_title("自定义标题") == "自定义标题")
with open(path, encoding="utf-8") as transcript:
    marker = json.loads(transcript.readlines()[-1])
check("title marker read", marker.get("_type") == "title" and marker.get("title") == "自定义标题")
rows = agent.session_summaries()
row = next(item for item in rows if item["uuid"] == "a1b2c3d4")
check("summary custom title", row["title"] == "自定义标题", row)
agent.set_session_title("b2c3d4e5", "另一个标题")
rows = agent.session_summaries()
row = next(item for item in rows if item["uuid"] == "b2c3d4e5")
check("title by uuid", row["title"] == "另一个标题", row)
check("second title saved", session_obj.set_title("第二个标题") == "第二个标题")
latest = next(item for item in agent.session_summaries() if item["uuid"] == session_obj.uuid)
check("title marker latest wins", latest["title"] == "第二个标题", latest)
try:
    session_obj.set_title("  ")
    check("empty title rejected", False)
except agent.SessionError:
    check("empty title rejected", True)
loaded_title = []
agent.load_session("a1b2c3d4", loaded_title)
check(
    "title marker not a message",
    bool(loaded_title) and all(item.get("role") and not item.get("_type") for item in loaded_title),
    loaded_title,
)

# ---------- CLI /session ----------
# 下面的 #1/#2 编号依赖 session_summaries 的排序（置顶 → 日期倒序 → mtime
# 倒序 → sequence）。两个文件的日期都是 20261111，谁更新完全看上面那几次
# set_title 写到哪一秒；机器稍慢时 mtime 会翻过来，#2 变成第二个（空）会话，
# 「导出 2」和「删除 2」就随机指向错的那一个。显式固定 mtime，把顺序钉死。
stale_stamp = 1_700_000_000.0
os.utime(path, (stale_stamp, stale_stamp))
os.utime(second_path, (stale_stamp + 60, stale_stamp + 60))
env = dict(os.environ, HOME=HOME, BENBEN_CONFIG=os.path.join(HOME, "config.json"))
export_path = os.path.join(HOME, "session-export.md")
result = subprocess.run(
    [sys.executable, AGENT, "--shell", "auto"],
    input=(
        "/session\n"
        "/session use 1\n"
        "/session rename 我的会话\n"
        "/session info\n"
        f"/session export 2 --tool --thinking {export_path}\n"
        "/session delete 2\n"
        "y\n"
        "/session\n"
        "/exit\n"
    ),
    text=True,
    encoding="utf-8",
    errors="replace",
    capture_output=True,
    env=env,
    timeout=30,
)
check("cli session exit", result.returncode == 0, result.stderr[-500:])
check("cli session list", "sessions in" in result.stdout, result.stdout[-800:])
check("cli session use", "resumed session" in result.stdout, result.stdout[-800:])
check("cli session rename", "session title updated: 我的会话" in result.stdout, result.stdout[-800:])
check("cli session info", "current session" in result.stdout and "我的会话" in result.stdout, result.stdout[-800:])
check("cli session export", "exported session" in result.stdout and os.path.exists(export_path), result.stdout[-800:])
if os.path.exists(export_path):
    exported_text = open(export_path, encoding="utf-8").read()
    check("cli export markdown", "# 会话记录" in exported_text and "## 用户" in exported_text, exported_text[:300])
check("cli session delete", "deleted session" in result.stdout, result.stdout[-800:])
check("cli delete removed file", not os.path.exists(path))
check("cli kept other file", os.path.exists(second_path), os.listdir(agent.SESSIONS_DIR))

shutil.rmtree(HOME, ignore_errors=True)
print()
print("FAILURES:", failures if failures else "none")
if failures:
    raise SystemExit(1)
