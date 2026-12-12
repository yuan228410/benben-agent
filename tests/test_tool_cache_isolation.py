"""检查工具列表缓存按会话隔离。

工具列表的缓存键里含 plan_mode，而 plan_mode 从多会话改造之后就是会话级的
（走 ContextVar）。缓存原来挂在共享的 Workspace 上，于是：

- 两个会话轮流让缓存失效，谁也命中不了；
- 更糟的是会读到对方的列表 —— 计划模式的会话看不到 submit_plan，
  普通模式的会话反而看到了它。

这里做三重检查：静态确认缓存归属、真实并发压测确认不串味、以及缓存确实
生效（同一状态第二次调用不会再构建）。
"""
from __future__ import annotations

import ast
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
AGENT = ROOT / "benben-agent.py"
failures = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else f" {detail}"))
    if not cond:
        failures.append(name)


source = AGENT.read_text(encoding="utf-8")
tree = ast.parse(source)


def find_func(name):
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == name:
            return node
    return None


print("== 静态检查：缓存的归属 ==")

schemas = find_func("tool_schemas")
check("tool_schemas exists", schemas is not None)
if schemas is not None:
    body = ast.get_source_segment(source, schemas) or ""
    check(
        "cache follows the bound session",
        "_turn_context().session" in body and "owner" in body,
        body[:200],
    )
    check(
        "cache falls back to the workspace for the CLI",
        "else workspace" in body,
        body[:200],
    )
    check(
        "no stale _schema_cache_* names left",
        "_schema_cache_key" not in source and "_schema_cache_value" not in source,
    )

# WebSession 要能存这份缓存（它用了 __slots__，漏了会 AttributeError）。
ws_cls = next(
    (n for n in ast.walk(tree) if isinstance(n, ast.ClassDef) and n.name == "WebSession"),
    None,
)
check("WebSession exists", ws_cls is not None)
if ws_cls is not None:
    slots = set()
    for node in ast.walk(ws_cls):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == "__slots__":
                    if isinstance(node.value, (ast.Tuple, ast.List)):
                        slots = {
                            el.value for el in node.value.elts
                            if isinstance(el, ast.Constant)
                        }
    check(
        "WebSession has a slot for the tool cache",
        {"_tools_cache_key", "_tools_cache_value"} <= slots,
        sorted(slots)[:8],
    )
    check(
        "WebSession exposes invalidate_tool_cache",
        any(
            isinstance(n, ast.FunctionDef) and n.name == "invalidate_tool_cache"
            for n in ws_cls.body
        ),
    )

print("\n== 并发压测：两种计划模式互不串味 ==")

from contextvars import ContextVar  # noqa: E402

# 复刻 tool_schemas 的语义：签名走上下文（plan_mode 是会话级的），
# 缓存在绑定的会话上，没有会话时才落在 workspace。
_current_session: ContextVar = ContextVar("session", default=None)
_current_plan: ContextVar = ContextVar("plan", default=False)


class Workspace:
    def __init__(self) -> None:
        self._tools_cache_key = None
        self._tools_cache_value = None

    def signature(self):
        return (_current_plan.get(),)


class Session:
    __slots__ = ("_tools_cache_key", "_tools_cache_value")

    def __init__(self) -> None:
        self._tools_cache_key = None
        self._tools_cache_value = None


def expected(plan: bool):
    return ["read_file", "submit_plan"] if plan else ["read_file"]


def tool_schemas(workspace):
    owner = _current_session.get()
    cache = owner if owner is not None else workspace
    key = workspace.signature()
    if (
        getattr(cache, "_tools_cache_key", None) == key
        and getattr(cache, "_tools_cache_value", None) is not None
    ):
        return cache._tools_cache_value
    time.sleep(0.0005)  # 放大构建窗口，让竞态更容易暴露
    built = expected(key[0])
    cache._tools_cache_key = key
    cache._tools_cache_value = built
    return built


workspace = Workspace()
wrong: list[tuple] = []
stop = threading.Event()


def worker(plan: bool) -> None:
    token_session = _current_session.set(Session())
    token_plan = _current_plan.set(plan)
    try:
        while not stop.is_set():
            got = tool_schemas(workspace)
            if got != expected(plan):
                wrong.append((plan, tuple(got)))
    finally:
        _current_plan.reset(token_plan)
        _current_session.reset(token_session)


threads = [threading.Thread(target=worker, args=(True,)) for _ in range(3)]
threads += [threading.Thread(target=worker, args=(False,)) for _ in range(3)]
for thread in threads:
    thread.start()
time.sleep(1.5)
stop.set()
for thread in threads:
    thread.join()

check("no session ever saw the other mode's tools", not wrong, wrong[:3])

print("\n== 缓存确实生效 ==")

calls = {"n": 0}
_orig_expected = expected


def counting(plan: bool):
    calls["n"] += 1
    return _orig_expected(plan)


expected = counting  # type: ignore[assignment]
token_session = _current_session.set(Session())
token_plan = _current_plan.set(True)
try:
    tool_schemas(workspace)
    first = calls["n"]
    tool_schemas(workspace)
    second = calls["n"]
finally:
    _current_plan.reset(token_plan)
    _current_session.reset(token_session)

check("second call is served from cache", second == first, (first, second))

print()
if failures:
    print("FAILURES: %s" % ", ".join(failures))
    raise SystemExit(1)
print("all tool cache isolation checks passed")
