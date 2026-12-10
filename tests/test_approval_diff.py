#!/usr/bin/env python3
"""审批框里要看得到「改了什么」，不只是一句摘要。

写文件的三个工具都要用户点头才落盘，而审批要判断的正是「这次改动对不对」。
原来 edit_file / multi_edit 只列改动的片段、write_file 只给新内容的前 300
字符，都看不出改动落在文件的什么位置、覆盖掉了什么。现在统一给 unified diff：
带上下文行，和工具返回给模型的是同一份内容。

Run: python3 tests/test_approval_diff.py
"""
import importlib.util
import os
import sys
import tempfile

home = tempfile.mkdtemp(prefix="approval-diff-")
os.environ["HOME"] = home
os.environ["BENBEN_CONFIG"] = os.path.join(home, "config.json")

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
spec = importlib.util.spec_from_file_location("ba", os.path.join(_ROOT, "benben-agent.py"))
ba = importlib.util.module_from_spec(spec)
sys.modules["ba"] = ba
spec.loader.exec_module(ba)

failures = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else f"  {detail}"))
    if not cond:
        failures.append(name)


def make_workspace():
    ws = ba.Workspace(tempfile.mkdtemp(prefix="ad-ws-"))
    ws.confirm = True
    return ws


class Recorder:
    """记下每次审批的 detail，一律同意。"""

    def __init__(self, ws, allow=True):
        self.calls = []
        self.allow = allow
        ws.approval_handler = self._handler

    def _handler(self, action, detail):
        self.calls.append((action, detail))
        return self.allow

    @property
    def last(self):
        return self.calls[-1][1] if self.calls else ""


# ---------------------------------------------------------------------------
print("\n== 1. edit_file 的审批框是带上下文的 diff ==")
ws = make_workspace()
source = "def outer():\n    def inner():\n        value = 1\n        return value\n    return inner\n"
with open(os.path.join(ws.root, "code.py"), "w", encoding="utf-8") as handle:
    handle.write(source)
rec = Recorder(ws)
ws.edit_file("code.py", "        value = 1", "        value = 42")
detail = rec.last
check("有 diff 头", detail.startswith("code.py (1 replacement)") or "code.py" in detail, detail[:80])
check("有 ---/+++ 标记", "--- a/" in detail and "+++ b/" in detail, detail[:200])
check("有 hunk 头", "@@" in detail, detail[:200])
check("有被删的行", "-        value = 1" in detail, detail[:300])
check("有新增的行", "+        value = 42" in detail, detail[:300])
# 上下文行：没被改的相邻行也要出现，否则看不出改动在哪个位置。
check("带上下文（return value）", "return value" in detail, detail[:300])
check("带上下文（def inner）", "def inner" in detail, detail[:300])

# ---------------------------------------------------------------------------
print("\n== 2. multi_edit 每个文件各一份 diff ==")
ws = make_workspace()
with open(os.path.join(ws.root, "a.py"), "w", encoding="utf-8") as handle:
    handle.write("alpha = 1\nbeta = 2\n")
with open(os.path.join(ws.root, "b.py"), "w", encoding="utf-8") as handle:
    handle.write("gamma = 3\n")
rec = Recorder(ws)
ws.multi_edit(edits=[
    {"path": "a.py", "old_string": "alpha = 1", "new_string": "alpha = 100"},
    {"path": "b.py", "old_string": "gamma = 3", "new_string": "gamma = 300"},
])
detail = rec.last
check("报出文件数", "2 files" in detail, detail[:120])
check("a.py 有 diff", "--- a/a.py" in detail, detail[:300])
check("b.py 有 diff", "--- a/b.py" in detail, detail[:400])
check("两个改动都在", "alpha = 100" in detail and "gamma = 300" in detail)

# ---------------------------------------------------------------------------
print("\n== 3. write_file 覆盖已有文件时给 diff ==")
ws = make_workspace()
with open(os.path.join(ws.root, "notes.txt"), "w", encoding="utf-8") as handle:
    handle.write("旧的第一行\n旧的第二行\n")
rec = Recorder(ws)
ws.write_file("notes.txt", "新的第一行\n新的第二行\n")
detail = rec.last
check("覆盖时给 diff", "--- a/notes.txt" in detail and "@@" in detail, detail[:200])
check("能看到被覆盖的原文", "-旧的第一行" in detail, detail[:300])
check("能看到新内容", "+新的第一行" in detail, detail[:300])

# ---------------------------------------------------------------------------
print("\n== 4. write_file 新建文件时给内容预览 ==")
ws = make_workspace()
rec = Recorder(ws)
ws.write_file("brand-new.txt", "全新内容\n")
detail = rec.last
check("新建没有 diff 头", "--- a/" not in detail, detail[:200])
check("新建能预览内容", "全新内容" in detail, detail[:200])

# ---------------------------------------------------------------------------
print("\n== 5. 内容没变化时不显示空 diff ==")
# 覆盖成完全一样的内容：unified_diff_text 返回空串，此时退回内容预览，
# 而不是给一个空的 diff 头让人以为发生了改动。
ws = make_workspace()
with open(os.path.join(ws.root, "same.txt"), "w", encoding="utf-8") as handle:
    handle.write("identical\n")
rec = Recorder(ws)
ws.write_file("same.txt", "identical\n")
detail = rec.last
check("内容不变时没有 ---/+++ 头", "--- a/" not in detail, detail[:200])
check("内容不变时仍显示内容", "identical" in detail, detail[:200])

# ---------------------------------------------------------------------------
print("\n== 6. 拒绝审批时文件不动（diff 只是展示，不放行）==")
ws = make_workspace()
target = os.path.join(ws.root, "guarded.txt")
with open(target, "w", encoding="utf-8") as handle:
    handle.write("before\n")
rec = Recorder(ws, allow=False)
try:
    ws.write_file("guarded.txt", "after\n")
    check("拒绝后不应写入", False, "没有抛出 ToolError")
except ba.ToolError as exc:
    check("拒绝后不应写入", "permission denied" in str(exc), str(exc))
check("文件保持原样", open(target, encoding="utf-8").read() == "before\n")
check("确实展示了 diff 再拒绝", "--- a/guarded.txt" in rec.last, rec.last[:200])

print()
if failures:
    print("FAILURES: " + ", ".join(failures))
    raise SystemExit(1)
print("all approval-diff checks passed")
