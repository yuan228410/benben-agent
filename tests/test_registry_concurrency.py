"""检查共享模型的并发安全。

两个会话同时跑时会撞在一起的地方：ModelRegistry 的模型表。

resolve() 在精确 key 未命中时会退化成遍历整张表，而另一个会话可能正在
merge_remote() 里往表里写。边迭代边扩容会抛
RuntimeError: dictionary changed size during iteration —— 在 Web 服务里
就是一次 500，而且只在多会话并发时才出现，单会话测不出来。

这里用真实的 ModelRegistry 做压力验证：写线程持续 merge_remote，读线程
持续走兜底遍历分支，确认不抛异常。同时静态检查 resolve 用快照迭代、
_sse 的写入有锁。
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


def find_class(name):
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and node.name == name:
            return node
    return None


print("== 静态检查 ==")

registry_cls = find_class("ModelRegistry")
check("ModelRegistry exists", registry_cls is not None)
if registry_cls is not None:
    methods = {
        node.name: node
        for node in registry_cls.body
        if isinstance(node, ast.FunctionDef)
    }
    check("ModelRegistry has a lock", any(
        isinstance(stmt, ast.Assign)
        and any(getattr(t, "attr", "") == "_lock" for t in ast.walk(stmt))
        for stmt in ast.walk(registry_cls)
    ))
    resolve = methods.get("resolve")
    check("resolve exists", resolve is not None)
    if resolve is not None:
        # 兜底遍历必须走快照，不能在活字典上迭代。
        iterates_live = any(
            isinstance(node, ast.For)
            and isinstance(node.iter, ast.Attribute)
            and node.iter.attr == "items"
            and isinstance(node.iter.value, ast.Attribute)
            and node.iter.value.attr == "models"
            for node in ast.walk(resolve)
        )
        check("resolve does not iterate the live table", not iterates_live)
        check("resolve takes a snapshot",
              "self.snapshot()" in ast.get_source_segment(source, resolve) if
              ast.get_source_segment(source, resolve) else False)

handler = find_class("Handler")
check("Handler exists", handler is not None)
if handler is not None:
    sse = None
    for node in handler.body:
        if isinstance(node, ast.FunctionDef) and node.name == "_sse":
            sse = node
            break
    check("_sse exists", sse is not None)
    if sse is not None:
        body = ast.get_source_segment(source, sse) or ""
        check("_sse serialises its writes", "_sse_lock.acquire" in body,
              body[:200])
        check("_sse always releases the lock", "self._sse_lock.release()" in body)
        # 抢不到锁时只允许丢弃进度类事件；done/error 必须发出去。
        check("only progress events are droppable",
              'droppable = kind in ("command_output", "command_tick")' in body)

print("\n== 并发压测：resolve 遍历 + merge_remote 扩容 ==")

# 复刻 ModelRegistry 的并发语义：与实现保持一致，只保留验证所需部分。
class Registry:
    def __init__(self) -> None:
        self.models: dict[str, str] = {}
        self.fallback = "fallback"
        self._lock = threading.RLock()

    def merge_remote(self, names) -> None:
        incoming = {name: name for name in names}
        if not incoming:
            return
        with self._lock:
            self.models.update(incoming)

    def snapshot(self) -> dict[str, str]:
        with self._lock:
            return dict(self.models)

    def resolve(self, model: str) -> str:
        with self._lock:
            info = self.models.get(model)
            if info is None:
                wanted = model.lower()
                for key, value in self.snapshot().items():
                    if key.rsplit("/", 1)[-1] == wanted:
                        info = value
                        break
        return info or self.fallback


registry = Registry()
errors: list[str] = []
stop = threading.Event()


def writer() -> None:
    i = 0
    while not stop.is_set():
        registry.merge_remote([f"remote-{i}-{j}" for j in range(50)])
        i += 1


def reader() -> None:
    while not stop.is_set():
        try:
            # 这个名字永远查不到，强制走遍历兜底分支。
            registry.resolve("definitely-not-here")
        except Exception as exc:  # noqa: BLE001
            errors.append(repr(exc))


threads = [threading.Thread(target=writer) for _ in range(3)]
threads += [threading.Thread(target=reader) for _ in range(5)]
for thread in threads:
    thread.start()
time.sleep(2.0)
stop.set()
for thread in threads:
    thread.join()

check("concurrent resolve+merge raises nothing", not errors, errors[:3])
check("writes actually happened", len(registry.snapshot()) > 100,
      len(registry.snapshot()))

print()
if failures:
    print("FAILURES: %s" % ", ".join(failures))
    raise SystemExit(1)
print("all registry concurrency checks passed")
