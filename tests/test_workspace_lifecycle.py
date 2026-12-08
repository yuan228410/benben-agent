"""工作区的生命周期：工作区是独立于会话的东西。

用户的要求很直接：删掉会话不该把工作区一起带走；没有明确的删除操作，
工作区就不该消失。这条测试守住三件事：

  1. 删光一个工作区里的全部会话之后，工作区还在（表里还在、列表里还在）；
  2. 侧栏用的 /api/sessions 会带回工作区列表，前端才有东西可渲染；
  3. 只有显式的 /api/workspace/delete 才真的删掉工作区，别的路径都不删。

Run: python tests/test_workspace_lifecycle.py
"""
import importlib.util
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# 工作区表、回收站、会话文件都在 HOME 底下，测试用一份干净的。
home = tempfile.mkdtemp(prefix="ws-lifecycle-")
os.environ["HOME"] = home
os.environ["USERPROFILE"] = home
os.environ["BENBEN_CONFIG"] = os.path.join(home, "config.json")
os.environ["BENBEN_HOME"] = home

spec = importlib.util.spec_from_file_location("agent", str(ROOT / "benben-agent.py"))
agent = importlib.util.module_from_spec(spec)
spec.loader.exec_module(agent)

failures = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else f" {detail}"))
    if not cond:
        failures.append(name)


def table_keys():
    return set(agent._load_workspaces().keys())


def listings():
    return {item["workspace"]: item for item in agent.workspace_listings()}


print("== 登记工作区 ==")
ws_a = tempfile.mkdtemp(prefix="ws-a-")
ws_b = tempfile.mkdtemp(prefix="ws-b-")

agent._register_workspace(ws_a)
agent._register_workspace(ws_b)
check("two workspaces registered", table_keys() == {agent._workspace_key(ws_a), agent._workspace_key(ws_b)},
      table_keys())
check("listing shows both", set(listings()) == {agent._workspace_key(ws_a), agent._workspace_key(ws_b)},
      list(listings()))

print("== 删光会话，工作区还在 ==")
# 在 ws_a 下建一个会话，再彻底删掉它。
session = agent.create_session("m", ws_a)
uuid = session.uuid
check("session created", bool(uuid), uuid)
check("workspace listed while it has a session",
      agent._workspace_key(ws_a) in listings(), list(listings()))

agent.destroy_session(uuid)
check("session file gone", not os.path.exists(session.path), session.path)
check(
    "workspace survives its last session",
    agent._workspace_key(ws_a) in table_keys(),
    f"table={table_keys()}",
)
check(
    "workspace still listed after the session is gone",
    agent._workspace_key(ws_a) in listings(),
    list(listings()),
)

print("== 归档会话也算还在 ==")
# 归档只是隐藏，不是删除：工作区更不该消失。
session2 = agent.create_session("m", ws_b)
agent.set_session_flags(session2.uuid, archived=True)
check(
    "workspace survives an archived session",
    agent._workspace_key(ws_b) in table_keys(),
    f"table={table_keys()}",
)

print("== 移到回收站 / 清空回收站 ==")
# 会话进回收站再彻底清掉，工作区依然在。
session3 = agent.create_session("m", ws_a)
agent.delete_session(session3.uuid)
try:
    agent.purge_trashed_sessions()
except AttributeError:
    # 老名字：清空回收站的函数名可能不一样。
    for name in ("empty_trash", "purge_trash"):
        fn = getattr(agent, name, None)
        if callable(fn):
            fn()
            break
check(
    "workspace survives a trashed session",
    agent._workspace_key(ws_a) in table_keys(),
    f"table={table_keys()}",
)

print("== 整组会话批量删除 ==")
# /api/workspace/bulk 的 purge 会删掉整组的会话，工作区不能跟着没。
session4 = agent.create_session("m", ws_a)
session5 = agent.create_session("m", ws_a)
result = agent.bulk_workspace_sessions(ws_a, "purge", None)
check("bulk purge removed the sessions", len(result["done"]) >= 2, result)
check(
    "workspace survives a bulk purge of its sessions",
    agent._workspace_key(ws_a) in table_keys(),
    f"table={table_keys()}",
)

print("== 只有显式删除才真的删工作区 ==")
agent._delete_workspace(ws_b)
check("explicit delete removes the workspace", agent._workspace_key(ws_b) not in table_keys(),
      f"table={table_keys()}")
check("explicit delete removes it from the listing", agent._workspace_key(ws_b) not in listings(),
      list(listings()))
check("the other workspace is untouched", agent._workspace_key(ws_a) in table_keys(),
      f"table={table_keys()}")

print("== 删掉的工作区不会自己回来 ==")
# ensure_startup_workspace 有 initialised 标记：用户删掉的工作区不该在重启后复活。
agent.ensure_startup_workspace(ws_b)
check(
    "a deleted workspace does not come back on startup",
    agent._workspace_key(ws_b) not in table_keys(),
    f"table={table_keys()}",
)

print("== 删工作区会连带删掉它的会话 ==")
# 语义：删工作区是"连这个工作区的会话一起删"，和删单个会话（工作区留下）
# 正好相反。所以断言改成"目录和文件都没了"，而且不碰别的目录。
other_ws = tempfile.mkdtemp(prefix="ws-other-")
agent._register_workspace(other_ws, "别的工作区")
other_session = agent.create_session("m", other_ws)
other_path = other_session.path

session6 = agent.create_session("m", ws_a)
path6 = session6.path
session_dir6 = os.path.dirname(path6)
check("删除前会话文件存在", os.path.exists(path6))
result6 = agent._delete_workspace(ws_a)
check("transcript is gone after the workspace delete", not os.path.exists(path6), path6)
check(
    "the workspace directory is gone too",
    not os.path.isdir(session_dir6),
    session_dir6,
)
check(
    "the reply reports how many sessions went with it",
    result6.get("removed_sessions") == 1,
    result6,
)
check(
    "another workspace's transcript is untouched",
    os.path.exists(other_path),
    other_path,
)

print("== 空工作区的目录也会被清掉 ==")
empty_ws = tempfile.mkdtemp(prefix="ws-empty-")
agent._register_workspace(empty_ws, "空工作区")
empty_dir = agent._session_workspace_dir(empty_ws)
os.makedirs(empty_dir, exist_ok=True)
check("空目录已建立", os.path.isdir(empty_dir))
agent._delete_workspace(empty_ws)
check("删除空工作区后目录也没了", not os.path.isdir(empty_dir), empty_dir)

print()
shutil.rmtree(home, ignore_errors=True)
for path in (ws_a, ws_b):
    shutil.rmtree(path, ignore_errors=True)

if failures:
    print("FAILURES:", ", ".join(failures))
    raise SystemExit(1)
print("FAILURES: none")
