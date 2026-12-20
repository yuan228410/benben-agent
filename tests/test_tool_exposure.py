"""工具按需暴露：低频/配置类工具不再常驻，降低每次请求的 schema 体积。

- `search_tools` 只在工具列表被撑大（>= SEARCH_TOOLS_MIN_TOOLS）时给；
- `list_shells` 只在存在不止一种 shell 语法（Windows 的 pwsh/cmd/git-bash）时给；
- `manage_task_profile` 默认关（defaults.manage_task_profile），和 create_bot 一样；
- `http_enabled=false`（`--no-http`）后 `http_request` 既不给 schema，dispatch 也拒绝；
- `spawn_tasks` 并入 `spawn_task`（`tasks` 批量），旧名仍可 dispatch；
- `todo` 的描述只留规则要点（不再是最大的一张 schema）。
"""
import importlib.util
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "agent_tool_exposure", str(ROOT / "benben-agent.py")
)
agent = importlib.util.module_from_spec(spec)
sys.argv = ["benben-agent.py"]
spec.loader.exec_module(agent)

failures = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else f" {detail}"))
    if not cond:
        failures.append(name)


def names(ws):
    return [t["function"]["name"] for t in agent.tool_schemas(ws)]


root = tempfile.mkdtemp(prefix="tool-exposure-")

# ---------- defaults ----------
defaults = agent.default_settings()
check("defaults.http_enabled 默认开", defaults.get("http_enabled") is True)
check("defaults.manage_task_profile 默认关", defaults.get("manage_task_profile") is False)
check("http_enabled 进 LIVE_DEFAULT_KEYS", "http_enabled" in agent.LIVE_DEFAULT_KEYS)
check("manage_task_profile 进 LIVE_DEFAULT_KEYS",
      "manage_task_profile" in agent.LIVE_DEFAULT_KEYS)

# ---------- search_tools 按工具数量 ----------
ws = agent.Workspace(root)
plain = names(ws)
check("默认不暴露 search_tools", "search_tools" not in plain, plain)


class FakeMcp:
    def __init__(self, count):
        self.count = count

    def tool_schemas(self, read_only=False):
        return [
            {"type": "function", "function": {
                "name": f"mcp__s__t{i}", "description": "x",
                "parameters": {"type": "object", "properties": {}}}}
            for i in range(self.count)
        ]

    def has_resources(self):
        return False

    def tools_revision(self):
        return 1

    def has_prompts(self):
        return False


ws.mcp = FakeMcp(agent.SEARCH_TOOLS_MIN_TOOLS)
ws.invalidate_tool_schemas()
big = names(ws)
check("工具撑大后暴露 search_tools", "search_tools" in big, len(big))
ws.mcp = None
ws.invalidate_tool_schemas()
check("去掉 MCP 后又收起 search_tools", "search_tools" not in names(ws))

# ---------- list_shells 按 shell 语法种类 ----------
posix = agent.ShellInfo("/bin/sh", "sh", "posix")
ws.shell_state = agent.ShellState(posix, [posix])
ws.invalidate_tool_schemas()
check("单一 shell 语法不暴露 list_shells", "list_shells" not in names(ws))
ws.shell_state = agent.ShellState(
    posix, [posix, agent.ShellInfo("pwsh", "pwsh", "powershell")]
)
ws.invalidate_tool_schemas()
check("多种 shell 语法暴露 list_shells", "list_shells" in names(ws))
check("shell_choice_available 反映可用语法",
      agent.shell_choice_available(ws.shell_state) is True
      and agent.shell_choice_available(agent.ShellState(posix, [posix])) is False)

# ---------- manage_task_profile 默认关 ----------
ws2 = agent.Workspace(root)
check("默认不暴露 manage_task_profile", "manage_task_profile" not in names(ws2))
ws2.manage_task_profile_enabled = True
ws2.invalidate_tool_schemas()
check("打开开关后暴露 manage_task_profile", "manage_task_profile" in names(ws2))
ws2.read_only = True
ws2.invalidate_tool_schemas()
check("只读会话即便开了开关也不暴露 manage_task_profile",
      "manage_task_profile" not in names(ws2))

# ---------- http_enabled / --no-http ----------
ws3 = agent.Workspace(root, allow_http=False)
check("allow_http=False 不给 http_request", "http_request" not in names(ws3))
try:
    ws3.dispatch("http_request", {"url": "http://127.0.0.1:1/"})
    check("allow_http=False 时 dispatch 拒绝", False)
except agent.ToolError as exc:
    check("allow_http=False 时 dispatch 拒绝", "disabled" in str(exc), str(exc))
ws3.allow_http = True
ws3.invalidate_tool_schemas()
check("allow_http=True 时 http_request 回来", "http_request" in names(ws3))

# ---------- spawn_tasks 并入 spawn_task ----------
ws4 = agent.Workspace(root)
names4 = names(ws4)
check("spawn_tasks 不再单独暴露", "spawn_tasks" not in names4, names4)
spawn = next(t for t in agent.tool_schemas(ws4)
             if t["function"]["name"] == "spawn_task")
props = spawn["function"]["parameters"]["properties"]
check("spawn_task 带 tasks / max_parallel", "tasks" in props and "max_parallel" in props)
check("spawn_task 不再把 task 标成必填（task/tasks 二选一）",
      spawn["function"]["parameters"]["required"] == [],
      spawn["function"]["parameters"]["required"])
try:
    ws4.dispatch("spawn_task", {"task": "A", "tasks": [{"task": "B"}]})
    check("task 与 tasks 不能同时给", False)
except agent.ToolError as exc:
    check("task 与 tasks 不能同时给", "either task or tasks" in str(exc), str(exc))
try:
    ws4.dispatch("spawn_task", {})
    check("task / tasks 都不给时报错", False)
except agent.ToolError as exc:
    check("task / tasks 都不给时报错", "task" in str(exc), str(exc))
try:
    ws4.dispatch("spawn_tasks", {"tasks": []})
    check("旧名 spawn_tasks 仍可 dispatch 并做空列表校验", False)
except agent.ToolError as exc:
    check("旧名 spawn_tasks 仍可 dispatch 并做空列表校验",
          "tasks must be a non-empty list" in str(exc), str(exc))

# ---------- todo 描述瘦身 ----------
todo_schema = next(t for t in agent.tool_schemas(ws4)
                   if t["function"]["name"] == "todo")
check("todo 描述压到 700 字以内",
      len(todo_schema["function"]["description"]) <= 700,
      len(todo_schema["function"]["description"]))
check("todo 规则要点仍在",
      all(word in todo_schema["function"]["description"]
          for word in ("version", "in_progress", "user_title", "batch_title", "source=plan/goal")))

print()
if failures:
    print("FAILURES: " + ", ".join(failures))
    raise SystemExit(1)
print("all tool exposure checks passed")
