#!/usr/bin/env python3
"""工具元数据一致性：schema、dispatch 目标、行为集合不能各说各的。

历史上工具名、只读/并行/GUI 集合、dispatch 的 handlers 字典是几张手写表，
改名或加工具时最容易漏掉其中一张。这里把能静态核对的部分钉死：

- 每个 schema 名字都有对应的 Workspace 方法（dispatch 的最终目标）；
- 只读/并行/GUI/SSH 集合只包含已知工具名；
- 并行安全集合必须是只读集合的子集；
- 写工具不能同时出现在只读集合里。

Run: python3 tests/test_tool_registry.py
"""
import importlib.util
import os
import sys
import tempfile
from pathlib import Path

home = tempfile.mkdtemp(prefix="tool-registry-")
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


def schema_names(value):
    names = set()
    if isinstance(value, dict) and "function" in value:
        name = (value.get("function") or {}).get("name")
        if isinstance(name, str):
            names.add(name)
    elif isinstance(value, (list, tuple)):
        for item in value:
            names |= schema_names(item)
    elif isinstance(value, dict):
        for item in value.values():
            names |= schema_names(item)
    return names


declared = set()
for global_name in dir(agent):
    if not global_name.endswith("_SCHEMA") and not global_name.endswith("_SCHEMAS"):
        continue
    declared |= schema_names(getattr(agent, global_name))

check("tool schemas found", len(declared) >= 60, len(declared))
check(
    "metadata table covers every schema",
    declared == set(agent.TOOL_METADATA),
    sorted(declared ^ set(agent.TOOL_METADATA)),
)
for flag, value in (
    ("readonly", agent.READ_ONLY_TOOL_NAMES),
    ("parallel", agent.PARALLEL_SAFE_TOOL_NAMES),
    ("write", agent.WRITE_TOOL_NAMES),
    ("gui", agent.GUI_TOOL_NAMES),
    ("schedule", agent.SCHEDULE_TOOL_NAMES),
    ("plan_guarded", agent.PLAN_GUARDED_TOOL_NAMES),
    ("skill_manage", agent.SKILL_MANAGE_TOOL_NAMES),
    ("memory_read", agent.MEMORY_READ_TOOL_NAMES),
    ("memory_write", agent.MEMORY_WRITE_TOOL_NAMES),
    ("ssh", agent.SSH_TOOL_NAMES),
):
    expected = frozenset(
        name for name, flags in agent.TOOL_METADATA.items() if flag in flags
    )
    check(f"{flag} set is derived from metadata", value == expected, value ^ expected)

# MCP resources are dispatched by McpManager before the Workspace handler table.
special = {"mcp_list_resources", "mcp_read_resource"}
missing_methods = sorted(
    name for name in declared - special if not hasattr(agent.Workspace, name)
)
check("every schema has a Workspace handler", not missing_methods, missing_methods)

known = declared | set(agent.TOOL_NAME_ALIASES) | {
    name for names in agent.TOOL_NAME_ALIASES.values() for name in names
}
for label, value in (
    ("READ_ONLY_TOOL_NAMES", agent.READ_ONLY_TOOL_NAMES),
    ("PARALLEL_SAFE_TOOL_NAMES", agent.PARALLEL_SAFE_TOOL_NAMES),
    ("GUI_TOOL_NAMES", agent.GUI_TOOL_NAMES),
    ("SSH_TOOL_NAMES", agent.SSH_TOOL_NAMES),
    ("WRITE_TOOL_NAMES", agent.WRITE_TOOL_NAMES),
):
    unknown = sorted(set(value) - known)
    check(f"{label} only names known tools", not unknown, unknown)

check(
    "parallel-safe tools are a subset of read-only tools",
    set(agent.PARALLEL_SAFE_TOOL_NAMES) <= set(agent.READ_ONLY_TOOL_NAMES),
    sorted(set(agent.PARALLEL_SAFE_TOOL_NAMES) - set(agent.READ_ONLY_TOOL_NAMES)),
)
check(
    "write tools are not also read-only",
    not (set(agent.WRITE_TOOL_NAMES) & set(agent.READ_ONLY_TOOL_NAMES)),
    sorted(set(agent.WRITE_TOOL_NAMES) & set(agent.READ_ONLY_TOOL_NAMES)),
)
check(
    "GUI tools are not parallel-safe",
    not (set(agent.GUI_TOOL_NAMES) & set(agent.PARALLEL_SAFE_TOOL_NAMES)),
    sorted(set(agent.GUI_TOOL_NAMES) & set(agent.PARALLEL_SAFE_TOOL_NAMES)),
)

# dispatch 现在从 TOOL_METADATA 派生 handlers；条件工具另行注册。核对
# 每个名字都有同名 Workspace 方法（MCP resources 由 McpManager 处理）。
dispatch_names = (
    set(agent.TOOL_METADATA)
    - set(agent.CONDITIONAL_TOOL_HANDLERS)
    - set(agent.MCP_RESOURCE_TOOLS)
)
bad = sorted(name for name in dispatch_names if not hasattr(agent.Workspace, name))
check("dispatch targets exist", not bad, bad)
conditional = set(agent.CONDITIONAL_TOOL_HANDLERS)
bad_conditional = sorted(name for name in conditional if not hasattr(agent.Workspace, name))
check("conditional handlers exist", not bad_conditional, bad_conditional)
unmapped = sorted(set(declared) - set(agent.TOOL_METADATA))
check("every standard schema is in metadata", not unmapped, unmapped)
check(
    "dispatch derives handlers from metadata",
    "for name in TOOL_METADATA" in (ROOT / "benben-agent.py").read_text(encoding="utf-8"),
)

print()
if failures:
    print("FAILURES: " + ", ".join(failures))
    raise SystemExit(1)
print("all tool registry checks passed")
