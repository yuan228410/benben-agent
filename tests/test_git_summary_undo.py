#!/usr/bin/env python3
"""git 输出结构化摘要 + 写文件撤销（undo）的测试。

两块能力都为了同一件事：让模型在「输出被截断」或「改错了」的时候不至于
一无所知。

git 摘要：git diff 超预算会被首尾截断，中间整个文件的 hunk 消失。摘要放在
最前面，截断后仍然报得出改了哪些文件。
undo：write_file / edit_file / multi_edit 落盘前存快照，改错了能放回去。

Run: python3 tests/test_git_summary_undo.py
"""
import importlib.util
import os
import subprocess
import sys
import tempfile
import unittest.mock as mock

# 隔离 HOME：快照目录在 ~/.benben-agent/checkpoints 下，不能写进真实 profile。
_tmp_home = tempfile.mkdtemp(prefix="gitundo-test-")
os.environ["HOME"] = _tmp_home

_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
spec = importlib.util.spec_from_file_location("ba", os.path.join(_root, "benben-agent.py"))
ba = importlib.util.module_from_spec(spec)
sys.modules["ba"] = ba
spec.loader.exec_module(ba)

failures = []  # type: list


def check(name: str, cond: bool, detail: object = "") -> None:
    if cond:
        print("ok   " + name)
    else:
        # detail 常常是快照/条目列表：不转字符串的话，真失败时 print 会抛
        # TypeError，把「哪条断言挂了」淹没在异常栈里。
        print("FAIL " + name + (" " + str(detail) if detail else ""))
        failures.append(name)


def fresh_workspace() -> "ba.Workspace":
    ws = ba.Workspace(tempfile.mkdtemp(prefix="gu-ws-"), allow_shell=False)
    ws.session_uuid = "testsession"
    ws.checkpoint_store = ba.CheckpointStore(tempfile.mkdtemp(prefix="gu-cp-"))
    return ws


# ---------------------------------------------------------------------------
print("\n== 1. git diff 摘要 ==")
diff = (
    "diff --git a/src/a.py b/src/a.py\n"
    "index 111..222 100644\n"
    "--- a/src/a.py\n"
    "+++ b/src/a.py\n"
    "@@ -1 +1 @@\n"
    "-old\n"
    "+new1\n"
    "+new2\n"
    "diff --git a/src/b.py b/src/b.py\n"
    "--- a/src/b.py\n"
    "+++ b/src/b.py\n"
    "@@ -1 +1 @@\n"
    "-x\n"
    "+y\n"
)
summary = ba._git_summary(diff)
check("报出文件数", "2 个文件" in summary, summary)
check("报出增删数", "+3 -2" in summary, summary)
check("列出两个文件名", "src/a.py" in summary and "src/b.py" in summary, summary)
check("摘要不以 diff --git 开头", not summary.startswith("diff --git"))

# 不是 diff 的内容不应产生摘要
check("非 diff 内容无摘要", ba._git_summary("total 0\n-rw-r--r-- 1 root root") == "")
check("空内容无摘要", ba._git_summary("") == "")
check("只有 header 无文件无摘要", ba._git_summary("diff --git a/x b/\n") == "")

# 文件名过多时折叠
many = ""
for i in range(60):
    many += f"diff --git a/f{i:03d}.txt b/f{i:03d}.txt\n--- a/f{i:03d}.txt\n+++ b/f{i:03d}.txt\n@@ -1 +1 @@\n-a\n+b\n"
big = ba._git_summary(many)
check("60 个文件报出总数", "60 个文件" in big, big[:80])
check("超出部分折叠", "还有 20 个" in big, big[-80:])
check("折叠后长度受控", len(big) < 2000, str(len(big)))

# ---------------------------------------------------------------------------
print("\n== 2. git status 摘要 ==")
check("暂存+未暂存+未跟踪",
      ba._git_status_summary("M  a.py\n M b.py\n?? c.py\n")
      == "[git status] 1 已暂存，1 未暂存，1 未跟踪",
      ba._git_status_summary("M  a.py\n M b.py\n?? c.py\n"))
check("MM 两列都算",
      "1 已暂存" in ba._git_status_summary("MM a.py\n")
      and "1 未暂存" in ba._git_status_summary("MM a.py\n"),
      ba._git_status_summary("MM a.py\n"))
check("只有未跟踪",
      ba._git_status_summary("?? a.py\n") == "[git status] 1 未跟踪",
      ba._git_status_summary("?? a.py\n"))
check("长格式不解析（避免翻译依赖）",
      ba._git_status_summary("On branch master\nnothing to commit, working tree clean\n") == "")
check("空输出无摘要", ba._git_status_summary("") == "")
check("干净状态无摘要", ba._git_status_summary("On branch master\n") == "")

# ---------------------------------------------------------------------------
print("\n== 3. git log 摘要 ==")
check("oneline 计数",
      ba._git_log_summary("abc1234 msg\ndef5678 msg2\n") == "[git log] 2 条提交",
      ba._git_log_summary("abc1234 msg\ndef5678 msg2\n"))
check("完整格式计数",
      "2 条提交" in ba._git_log_summary("commit aaa\n\n    m\ncommit bbb\n\n    m2\n"),
      ba._git_log_summary("commit aaa\n\n    m\ncommit bbb\n\n    m2\n"))
check("完整格式有标记",
      "完整格式" in ba._git_log_summary("commit aaa\n\n    m\n"))
check("diff 里的 -hash 不算提交",
      ba._git_log_summary("-deadbeef not a commit\n") == "",
      ba._git_log_summary("-deadbeef not a commit\n"))
check("空输出无摘要", ba._git_log_summary("") == "")

# ---------------------------------------------------------------------------
print("\n== 4. 命令识别 ==")
for cmd in ("git diff", "git -C . diff", "GIT_DIR=/x git diff",
            "git  diff", "git --no-pager diff", "git -c core.x=1 diff"):
    out = ba._structure_git_output(cmd, diff)
    check(f"识别 {cmd!r}", out.startswith("[git diff]"), out[:40])
for cmd in ("sudo git diff", "sh -c 'git diff'", "ls -la", "git add .", "echo hi"):
    out = ba._structure_git_output(cmd, diff)
    check(f"不识别 {cmd!r}", out == diff, out[:40])

# ---------------------------------------------------------------------------
print("\n== 5. 摘要在截断后仍然存活 ==")
# 造一个超阈值的 diff，确认摘要出现在进上下文的内容里
huge = ""
for i in range(400):
    huge += (
        f"diff --git a/f{i:03d}.txt b/f{i:03d}.txt\n"
        "--- a/f{i:03d}.txt\n+++ b/f{i:03d}.txt\n@@ -1,50 +1,51 @@\n"
        + "".join(f" line {j}\n" for j in range(50))
        + "+modified\n"
    )
check("造出了超阈值内容", len(huge) > ba.OUTPUT_OFFLOAD_THRESHOLD, str(len(huge)))
ws = fresh_workspace()
result = ws._format_command_result(
    ws.shell_state.current, (0, huge, "", False), command="git diff --cached"
)
head = result[:400]
check("截断后仍能看到文件数", "400 个文件" in result, result[:120])
check("摘要在最前面", "[git diff]" in head, head[:120])

# ---------------------------------------------------------------------------
print("\n== 6. undo：write_file ==")
ws = fresh_workspace()
target = os.path.join(ws.root, "a.txt")
with open(target, "w", encoding="utf-8") as handle:
    handle.write("ORIGINAL")
ws.write_file("a.txt", "WRONG")
check("写坏了", open(target, encoding="utf-8").read() == "WRONG")
msg = ws.undo()
check("undo 报告恢复", "undid the last change" in msg, msg)
check("内容恢复", open(target, encoding="utf-8").read() == "ORIGINAL")
check("快照已消耗", ws.checkpoint_store.list(ws._checkpoint_namespace()) == [])

# ---------------------------------------------------------------------------
print("\n== 7. undo：edit_file ==")
ws = fresh_workspace()
target = os.path.join(ws.root, "b.txt")
with open(target, "w", encoding="utf-8") as handle:
    handle.write("line1\nline2\n")
ws.edit_file("b.txt", "line2", "line2-changed")
check("改坏了", "line2-changed" in open(target, encoding="utf-8").read())
ws.undo()
check("内容恢复", open(target, encoding="utf-8").read() == "line1\nline2\n")

# ---------------------------------------------------------------------------
print("\n== 8. undo：multi_edit 逐文件 ==")
ws = fresh_workspace()
for name, body in (("c.txt", "C1"), ("d.txt", "D1")):
    with open(os.path.join(ws.root, name), "w", encoding="utf-8") as handle:
        handle.write(body)
ws.multi_edit("", [
    {"path": "c.txt", "old_string": "C1", "new_string": "C2"},
    {"path": "d.txt", "old_string": "D1", "new_string": "D2"},
])
pending = ws.checkpoint_store.list(ws._checkpoint_namespace())
check("两个文件各存一份", len(pending) == 2, str(len(pending)))
ws.undo()
ws.undo()
check("c 恢复", open(os.path.join(ws.root, "c.txt"), encoding="utf-8").read() == "C1")
check("d 恢复", open(os.path.join(ws.root, "d.txt"), encoding="utf-8").read() == "D1")

# ---------------------------------------------------------------------------
print("\n== 9. undo 的边界 ==")
ws = fresh_workspace()
try:
    ws.undo()
    check("无快照时报错", False)
except ba.ToolError as exc:
    check("无快照时报错", "no checkpoints" in str(exc), str(exc))
    check("错误说明覆盖范围", "run_command" in str(exc), str(exc))

ws = fresh_workspace()
target = os.path.join(ws.root, "e.txt")
with open(target, "w", encoding="utf-8") as handle:
    handle.write("E1")
ws.write_file("e.txt", "E2")
stamp = ws.checkpoint_store.list(ws._checkpoint_namespace())[-1]["stamp"]
ws.undo(stamp)
check("指定 stamp 能撤销", open(target, encoding="utf-8").read() == "E1")
# 快照被撤销消耗掉了，再要同一个 id 时报的是「没有快照了」而不是
# 「没有这个 id」——前者先触发，因为它检查的是列表是否为空。两个错误
# 都对模型有用：前者告诉它没得撤了，后者告诉它 id 不对。
try:
    ws.undo(stamp)
    check("撤销后快照不可再用", False)
except ba.ToolError as exc:
    check("撤销后快照不可再用",
          "no checkpoints" in str(exc) or "no such checkpoint" in str(exc),
          str(exc))

# 有多个快照时，用掉一个再要它，报的才是「没有这个 id」
ws2 = fresh_workspace()
for name in ("h1.txt", "h2.txt"):
    with open(os.path.join(ws2.root, name), "w", encoding="utf-8") as handle:
        handle.write("1")
ws2.write_file("h1.txt", "2")
ws2.write_file("h2.txt", "2")
used = ws2.checkpoint_store.list(ws2._checkpoint_namespace())[0]["stamp"]
ws2.undo(used)
try:
    ws2.undo(used)
    check("用掉的 stamp 不能再要", False)
except ba.ToolError as exc:
    check("用掉的 stamp 不能再要", "no such checkpoint" in str(exc), str(exc))
    check("错误里列出剩下的 id",
          ws2.checkpoint_store.list(ws2._checkpoint_namespace())[0]["stamp"] in str(exc),
          str(exc))

# 非法 stamp 不泄露路径
try:
    ws.undo("../../etc/passwd")
    check("非法 stamp 被拒", False)
except ba.ToolError:
    check("非法 stamp 被拒", True)

# ---------------------------------------------------------------------------
print("\n== 9b. undo 走写文件审批 ==")
# undo 直接调 _write_text 写盘，如果不经过审批，就是一条绕过 write_file
# 审批的通道：模型可以反复 undo 覆盖同一文件而用户全程不知情。
def approval_workspace(decision: bool) -> "tuple[ba.Workspace, list]":
    ws = fresh_workspace()
    ws.confirm = True
    audit: list = []
    ws.approval_handler = lambda action, detail: (audit.append(action), decision)[1]
    return ws, audit

# 审批拒绝时：文件不变、有审批记录、快照还在（拒绝不能消耗回滚机会）
ws_d, audit_d = approval_workspace(False)
target = os.path.join(ws_d.root, "ap.txt")
with open(target, "w", encoding="utf-8") as handle:
    handle.write("ORIGINAL")
ws_d.approval_handler = lambda action, detail: True
ws_d.write_file("ap.txt", "WRONG")
ws_d.approval_handler = lambda action, detail: (audit_d.append(action), False)[1]
before = ws_d.checkpoint_store.list(ws_d._checkpoint_namespace())
try:
    ws_d.undo()
    check("审批拒绝时 undo 被拦", False)
except ba.ToolError as exc:
    check("审批拒绝时 undo 被拦", "permission denied" in str(exc), str(exc))
check("拒绝时有审批记录", audit_d == ["undo"], str(audit_d))
check("拒绝后文件未被改写", open(target, encoding="utf-8").read() == "WRONG")
check("拒绝后快照仍在（没被消耗）",
      len(ws_d.checkpoint_store.list(ws_d._checkpoint_namespace())) == len(before),
      str(ws_d.checkpoint_store.list(ws_d._checkpoint_namespace())))

# 审批通过时：文件恢复、有审批记录
ws_a2, audit_a = approval_workspace(True)
target2 = os.path.join(ws_a2.root, "ap.txt")
with open(target2, "w", encoding="utf-8") as handle:
    handle.write("ORIGINAL")
ws_a2.approval_handler = lambda action, detail: True
ws_a2.write_file("ap.txt", "WRONG")
audit_a.clear()
ws_a2.approval_handler = lambda action, detail: (audit_a.append(action), True)[1]
ws_a2.undo()
check("审批通过时 undo 生效", open(target2, encoding="utf-8").read() == "ORIGINAL")
check("通过时有审批记录", audit_a == ["undo"], str(audit_a))

# 审批提示里带快照内容预览，用户才知道要恢复成什么
seen_detail: list = []
ws_p = fresh_workspace()
ws_p.confirm = True
target3 = os.path.join(ws_p.root, "pv.txt")
with open(target3, "w", encoding="utf-8") as handle:
    handle.write("PREVIEW-ME")
ws_p.approval_handler = lambda action, detail: True
ws_p.write_file("pv.txt", "CHANGED")
ws_p.approval_handler = lambda action, detail: (
    seen_detail.append(detail), True)[1]
ws_p.undo()
check("审批详情含文件路径", seen_detail and "pv.txt" in seen_detail[0], str(seen_detail))
check("审批详情含快照内容预览",
      seen_detail and "PREVIEW-ME" in seen_detail[0], str(seen_detail))

# confirm 关闭时不问，直接写（与 write_file 的行为一致）
ws_nc = fresh_workspace()
ws_nc.confirm = False
target4 = os.path.join(ws_nc.root, "nc.txt")
with open(target4, "w", encoding="utf-8") as handle:
    handle.write("ORIG")
ws_nc.write_file("nc.txt", "NEW")
ws_nc.undo()
check("confirm 关闭时 undo 不问", open(target4, encoding="utf-8").read() == "ORIG")

# ---------------------------------------------------------------------------
print("\n== 10. 会话隔离 ==")
ws_a = fresh_workspace()
ws_a.session_uuid = "sess-a"
ws_a.checkpoint_store = ba.CheckpointStore(tempfile.mkdtemp(prefix="gu-cp-"))
ws_b = fresh_workspace()
ws_b.session_uuid = "sess-b"
ws_b.checkpoint_store = ba.CheckpointStore(ws_a.checkpoint_store.root)
path_a = os.path.join(ws_a.root, "f.txt")
path_b = os.path.join(ws_b.root, "f.txt")
for path in (path_a, path_b):
    with open(path, "w", encoding="utf-8") as handle:
        handle.write("A" if path is path_a else "B")
ws_a.write_file("f.txt", "A-changed")
ws_b.write_file("f.txt", "B-changed")
ws_a.undo()
check("a 恢复成 A", open(path_a, encoding="utf-8").read() == "A")
check("b 没被 a 影响", open(path_b, encoding="utf-8").read() == "B-changed")

# ---------------------------------------------------------------------------
print("\n== 11. 快照上限 ==")
store = ba.CheckpointStore(tempfile.mkdtemp(prefix="gu-cap-"))
saved = ba.CHECKPOINTS_MAX
try:
    ba.CHECKPOINTS_MAX = 5
    for i in range(12):
        store.save("cap", f"/tmp/f{i}.txt", f"content-{i}")
    listing = store.list("cap")
    check("不超过上限", len(listing) <= 5, str(len(listing)))
    check("保留的是最新的", listing[-1]["path"] == "/tmp/f11.txt", str(listing[-1]))
    check("最旧的被丢掉", listing[0]["path"] == "/tmp/f7.txt", str(listing[0]))
finally:
    ba.CHECKPOINTS_MAX = saved

# ---------------------------------------------------------------------------
print("\n== 12. 快照失败不阻断写入 ==")
store = ba.CheckpointStore(tempfile.mkdtemp(prefix="gu-fail-"))
# 空 namespace 表示「没法归属到会话」，此时不存快照，但写入照常
check("空 namespace 不存", store.save("", "/tmp/x", "y") == "")
ws = fresh_workspace()
ws.session_uuid = ""
target = os.path.join(ws.root, "g.txt")
with open(target, "w", encoding="utf-8") as handle:
    handle.write("G1")
ws.write_file("g.txt", "G2")
check("无会话时写入仍然成功", open(target, encoding="utf-8").read() == "G2")

# ---------------------------------------------------------------------------
print("\n== 13. 真实 git 仓库端到端 ==")
if subprocess.run(["git", "--version"], capture_output=True).returncode == 0:
    repo = tempfile.mkdtemp(prefix="gu-repo-")
    env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t",
               GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")

    def git(*args: str) -> str:
        return subprocess.run(["git", *args], cwd=repo, capture_output=True,
                              text=True, env=env).stdout

    git("init", "-q")
    for i in range(3):
        with open(os.path.join(repo, f"f{i}.txt"), "w", encoding="utf-8") as handle:
            handle.write("orig\n")
    git("add", ".")
    git("commit", "-qm", "init")
    with open(os.path.join(repo, "f0.txt"), "a", encoding="utf-8") as handle:
        handle.write("changed\n")
    git("add", ".")
    status = git("status", "--short")
    summary = ba._git_status_summary(status)
    check("真实 status 有摘要", summary.startswith("[git status]"), f"{status!r} -> {summary!r}")
    check("真实 status 报出 1 已暂存", "1 已暂存" in summary, summary)

    diff_out = git("diff", "--cached")
    diff_summary = ba._git_summary(diff_out)
    check("真实 diff 有摘要", "1 个文件" in diff_summary, diff_summary[:80])
    check("真实 diff 列出文件", "f0.txt" in diff_summary, diff_summary[:80])

    # 未跟踪文件
    with open(os.path.join(repo, "new.txt"), "w", encoding="utf-8") as handle:
        handle.write("new\n")
    status2 = git("status", "--short")
    check("未跟踪被报出", "未跟踪" in ba._git_status_summary(status2),
          f"{status2!r} -> {ba._git_status_summary(status2)}")
else:
    print("skip 没装 git")

# ---------------------------------------------------------------------------
print("\n== 14. undo 在只读模式下被拦 ==")
ws = fresh_workspace()
ws.read_only = True
try:
    ws.dispatch("undo", {})
    check("只读模式拦 undo", False)
except ba.ToolError as exc:
    check("只读模式拦 undo", "read-only" in str(exc), str(exc))

# ---------------------------------------------------------------------------
print("\n== 15. undo 同样要过审批 ==")
# undo 会写盘，所以和 write_file 一样要征求同意。少了这一步，模型就有了一
# 条绕过审批改文件的通道：先写一次拿到快照，再反复 undo 覆盖回去。
ws = fresh_workspace()
ws.confirm = True
seen = []
ws.approval_handler = lambda action, detail: (seen.append(action), False)[1]
target = os.path.join(ws.root, "approve.txt")
with open(target, "w", encoding="utf-8") as handle:
    handle.write("CURRENT")
ws._snapshot(target, "ORIGINAL")
try:
    ws.undo()
    check("审批拒绝时 undo 被拦下", False, "没有抛出 ToolError")
except ba.ToolError as exc:
    check("审批拒绝时 undo 被拦下", "permission denied" in str(exc), str(exc))
check("undo 触发了审批", seen == ["undo"], seen)
check(
    "审批拒绝后文件没被改",
    open(target, encoding="utf-8").read() == "CURRENT",
)
check(
    "审批拒绝后快照还在（可以重试）",
    len(ws.checkpoint_store.list(ws._checkpoint_namespace())) == 1,
)

# ---------------------------------------------------------------------------
print("\n== 16. 写盘失败时快照不能被吃掉 ==")
# restore 早先会先删快照再让调用方写盘。写盘失败（权限、磁盘满）时，文件没
# 改回去、快照也没了，undo 就永久失效了。
ws = fresh_workspace()
ws.confirm = False
subdir = os.path.join(ws.root, "locked")
os.makedirs(subdir, exist_ok=True)
locked = os.path.join(subdir, "x.txt")
with open(locked, "w", encoding="utf-8") as handle:
    handle.write("CURRENT")
ws._snapshot(locked, "ORIGINAL")
namespace = ws._checkpoint_namespace()
# 写盘失败必须在每个平台上都能造出来。chmod 只读目录在 Linux 上写不进去，
# 在 Windows 上目录的只读属性根本不阻止写入，所以那条路径在 Windows 上从
# 来没被验证过。这里直接让落盘那一步（原子替换）失败。
with mock.patch.object(ba.os, "replace", side_effect=OSError("disk full")):
    try:
        ws.undo()
        check("写盘失败要报错", False, "没有抛出 ToolError")
    except ba.ToolError as exc:
        check("写盘失败要报错", "retried" in str(exc), str(exc))
    check(
        "写盘失败后快照仍在",
        len(ws.checkpoint_store.list(namespace)) == 1,
        ws.checkpoint_store.list(namespace),
    )
# 故障排除后应当能重试成功。
try:
    ws.undo()
    check("恢复后可以重试 undo", True)
except ba.ToolError as exc:
    check("恢复后可以重试 undo", False, str(exc))
check("重试后文件已还原", open(locked, encoding="utf-8").read() == "ORIGINAL")
check(
    "重试成功后快照被消费",
    len(ws.checkpoint_store.list(namespace)) == 0,
)

# ---------------------------------------------------------------------------
print("\n== 17. CRLF 文件的快照要字节保真 ==")
# Windows 上文本模式写会把 "\n" 变成 "\r\n"：快照存的是 CRLF 文件，再读
# 回来就成了 "\r\r\n"，undo 写回去时每行之间会多出一个空行，文件被改坏。
ws = fresh_workspace()
crlf_file = os.path.join(ws.root, "crlf.txt")
with open(crlf_file, "wb") as handle:
    handle.write(b"line1\r\nline2\r\n")
ws.edit_file("crlf.txt", "line2", "line2-changed")
ws.undo()
with open(crlf_file, "rb") as handle:
    restored = handle.read()
check("CRLF 文件 undo 后字节一致", restored == b"line1\r\nline2\r\n", repr(restored))

# write_file 覆盖 CRLF 文件后，undo 要把原来的 CRLF 原样写回去。
ws = fresh_workspace()
crlf_file2 = os.path.join(ws.root, "crlf2.txt")
with open(crlf_file2, "wb") as handle:
    handle.write(b"keep\r\n")
ws.write_file("crlf2.txt", "new\ncontent\n")
with open(crlf_file2, "rb") as handle:
    written = handle.read()
check("write_file 原样落盘", written == b"new\ncontent\n", repr(written))
ws.undo()
with open(crlf_file2, "rb") as handle:
    restored2 = handle.read()
check("write_file 后 undo 恢复 CRLF", restored2 == b"keep\r\n", repr(restored2))

# ---------------------------------------------------------------------------
print("\n== 18. 超过快照上限的批次：宁可不记，也不留撤不动的半成品 ==")
ws = fresh_workspace()
ws._approve = lambda *a, **k: True
over = []
for index in range(ba.CHECKPOINTS_MAX + 5):
    name = f"over{index}.txt"
    with open(os.path.join(ws.root, name), "w", encoding="utf-8") as handle:
        handle.write("old\n")
    over.append({"path": name, "old_string": "old", "new_string": "new"})
report = ws.multi_edit("", over)
check("超上限批次整批不记快照", ws.checkpoint_store.list(ws._checkpoint_namespace()) == [],
      len(ws.checkpoint_store.list(ws._checkpoint_namespace())))
check("返回里说明整批撤不了", "batch undo unavailable" in report, report[-160:])
try:
    ws.undo(batch=True)
    check("超上限批次之后没有可撤的快照", False, "没有报错")
except ba.ToolError as exc:
    check("超上限批次之后没有可撤的快照", "no checkpoints" in str(exc), str(exc))

# 淘汰要以「批次」为单位：两批各 30 个（合计 60 > 50）时，旧批整组淘汰、新批完整可撤。
ws = fresh_workspace()
ws._approve = lambda *a, **k: True
def _batch(prefix, count):
    edits = []
    for index in range(count):
        name = f"{prefix}{index}.txt"
        with open(os.path.join(ws.root, name), "w", encoding="utf-8") as handle:
            handle.write("old\n")
        edits.append({"path": name, "old_string": "old", "new_string": "new"})
    return ws.multi_edit("", edits)
_batch("px", 30)
_batch("py", 30)
items = ws.checkpoint_store.list(ws._checkpoint_namespace())
groups = {item["group"] for item in items}
check("上限内只留得下一整批", len(items) == 30 and len(groups) == 1, (len(items), len(groups)))
check("留下的是新批（旧批整组淘汰）",
      all(not item["path"].endswith(".txt") or os.path.basename(item["path"]).startswith("py") for item in items),
      sorted({os.path.basename(item["path"]) for item in items})[:3])
check("新批仍能整批撤销", "undid batch of 30 files" in ws.undo(batch=True))

# ---------------------------------------------------------------------------
print("\n== 19. 批次报错说清原因 / 单文件 undo 命中组员要提示 ==")
ws = fresh_workspace()
ws._approve = lambda *a, **k: True
for name in ("q1.txt", "q2.txt"):
    with open(os.path.join(ws.root, name), "w", encoding="utf-8") as handle:
        handle.write("1")
ws.multi_edit("", [{"path": "q1.txt", "old_string": "1", "new_string": "2"},
                    {"path": "q2.txt", "old_string": "1", "new_string": "2"}])
msg = ws.undo()
check("单文件撤销会说这是批次的一部分", "part of a 2-file batch" in msg, msg)
check("单文件撤销会说整批已不能整批撤", "no longer be undone as a whole" in msg, msg)
try:
    ws.undo(batch=True)
    check("撤了一部分之后 batch=true 要拒绝", False, "没有报错")
except ba.ToolError as exc:
    check("撤了一部分之后 batch=true 要拒绝", "batch is incomplete" in str(exc), str(exc))
    check("报错写明记了几个 / 剩几个", "recorded 2 file(s) but only 1" in str(exc), str(exc))

ws = fresh_workspace()
ws._approve = lambda *a, **k: True
with open(os.path.join(ws.root, "solo.txt"), "w", encoding="utf-8") as handle:
    handle.write("1")
ws.write_file("solo.txt", "2")
try:
    ws.undo(batch=True)
    check("单文件快照用 batch=true 要被指出", False, "没有报错")
except ba.ToolError as exc:
    check("单文件快照用 batch=true 要被指出", "not a multi-file batch" in str(exc), str(exc))

# ---------------------------------------------------------------------------
print("\n== 20. 非 UTF-8 文件：write_file 要说清不支持，而不是报冲突 ==")
ws = fresh_workspace()
gbk = os.path.join(ws.root, "gbk.txt")
with open(gbk, "wb") as handle:
    handle.write("中文一行\n".encode("gbk"))
try:
    ws.write_file("gbk.txt", "新内容\n")
    check("非 UTF-8 文件 write_file 被拒", False, "没有报错")
except ba.ToolError as exc:
    check("非 UTF-8 文件 write_file 被拒", "not a UTF-8 text file" in str(exc), str(exc))
    check("报的不是冲突（否则模型会死循环重试）", "conflict" not in str(exc), str(exc))
with open(gbk, "rb") as handle:
    check("被拒后文件原样", handle.read() == "中文一行\n".encode("gbk"))
try:
    ws.edit_file("gbk.txt", old_string="x", new_string="y")
    check("edit_file 的报错与 write_file 一致", False, "没有报错")
except ba.ToolError as exc:
    check("edit_file 的报错与 write_file 一致", "not a UTF-8 text file" in str(exc), str(exc))

# ---------------------------------------------------------------------------
print("\n== 21. checkpoints() 状态与 checkpoints_text() ==")
ws = fresh_workspace()
ws._approve = lambda *a, **k: True
p1 = os.path.join(ws.root, "st1.txt")
with open(p1, "w", encoding="utf-8") as handle:
    handle.write("A")
ws.write_file("st1.txt", "B")
items = ws.checkpoints()
check("写完之后状态是 ready", items and items[-1]["state"] == "ready", items[-1] if items else None)
check("条目带路径与预览", items[-1]["path"].endswith("st1.txt") and items[-1]["preview"] == "A", items[-1])
with open(p1, "w", encoding="utf-8") as handle:
    handle.write("外部改的")
check("外部改过之后状态是 conflict", ws.checkpoints()[-1]["state"] == "conflict", ws.checkpoints()[-1])
os.unlink(p1)
check("文件没了之后状态是 missing", ws.checkpoints()[-1]["state"] == "missing", ws.checkpoints()[-1])
text = ws.checkpoints_text()
check("清单文本带路径与 stamp", "st1.txt" in text and ws.checkpoints()[-1]["stamp"] in text, text)
check("清单文本指出文件没了", "已经不在了" in text, text)
check("空清单也有说明", "没有可撤销的快照" in fresh_workspace().checkpoints_text())

# ---------------------------------------------------------------------------
print("\n== 22. /undo 开放给人：斜杠命令 + 接口 + Web 入口 ==")
check("undo 斜杠命令对 cli 与 web 都可用",
      ba.SLASH_BY_NAME.get("undo") is not None and ba.SLASH_BY_NAME["undo"].scopes == ba.BOTH,
      ba.SLASH_BY_NAME.get("undo"))
check("undo 命令带 list/batch/stamp 子项",
      {"list", "batch"} <= {node.word for node in ba.SLASH_BY_NAME["undo"].children},
      [node.word for node in ba.SLASH_BY_NAME["undo"].children])
source = open(os.path.join(_root, "benben-agent.py"), encoding="utf-8").read()
check("接入 /api/checkpoints 路由",
      'router.add("POST", "/api/checkpoints", route_post_api_checkpoints' in source)
check("Web 的 api() 会自动带上 session",
      '"/api/checkpoints",' in source.split("const SESSION_SCOPED_PATHS")[1].split("]);")[0])
check("Web 分派 /undo", r"text.match(/^\/undo(?:\s+(.*))?$/)" in source)
check("CLI 分派 /undo", 'user_input == "/undo"' in source)
check("TUI 分派 /undo", 'line == "/undo"' in source)
check("Web 有 /undo 处理函数", "async function handleUndoCommand(" in ba.WEB_HTML)
check("「高级」菜单里有撤销入口", 'id="undo-last"' in ba.WEB_HTML and "handleUndoCommand(\"\")" in ba.WEB_HTML)

from types import SimpleNamespace
ws = fresh_workspace()
ws._approve = lambda *a, **k: True
web = ba.WebSession(ws.session_uuid, {"role": "system", "content": "s"},
                    conn_resolver=None, client_factory=None, timeout_applier=None,
                    default_workspace=ws)
web.bind_workspace(ws.root)
results = []
request = SimpleNamespace(
    app=SimpleNamespace(workspace=ws, registry=SimpleNamespace(ensure=lambda _: web)),
    _json=lambda status, payload: results.append((status, payload)),
    _error=lambda status, payload: results.append((status, payload)),
    require_idle=lambda *_: True,
)
def cp_post(**kw):
    ba.route_post_api_checkpoints(request, SimpleNamespace(
        body=dict(session=ws.session_uuid, **kw)))
    return results[-1]

target = os.path.join(ws.root, "api.txt")
with open(target, "w", encoding="utf-8") as handle:
    handle.write("ORIG\n")
ws.write_file("api.txt", "CHANGED\n")
status, body = cp_post(action="list")
check("接口 list 拿到快照", status == 200 and len(body["checkpoints"]) == 1, body)
check("接口 list 带状态与上限", body["checkpoints"][0]["state"] == "ready"
      and body["max"] == ba.CHECKPOINTS_MAX, body["checkpoints"][0])
status, body = cp_post(action="undo")
check("不带 confirm 的 undo 被拒", status == 400 and "confirm" in body, (status, body))
check("被拒时文件没变", open(target, encoding="utf-8").read() == "CHANGED\n")
status, body = cp_post(action="undo", confirm=True)
check("带 confirm 的 undo 成功并回文", status == 200 and "undid the last change" in body.get("message", ""), (status, body))
check("接口 undo 真把文件恢复了", open(target, encoding="utf-8").read() == "ORIG\n")
check("undo 不需要背后的审批通道（人已经点过确认）", not ws.checkpoint_store.list(ws._checkpoint_namespace()))
status, body = cp_post(action="undo", confirm=True)
check("没有快照时 undo 是 400 并说清原因", status == 400 and "no checkpoints" in body, (status, body))
status, body = cp_post(action="bogus")
check("未知 action 是 400", status == 400, (status, body))
request.require_idle = lambda *_: False
cp_post(action="undo", confirm=True)
check("会话运行中不许撤销", results[-1][0] != 200 or results[-1][1] == "busy", results[-1])

# ---------------------------------------------------------------------------
print("\n== 23. 快照在写盘之前记 / 体积上限 ==")
ws = fresh_workspace()
ws._approve = lambda *a, **k: True
target = os.path.join(ws.root, "before-write.txt")
with open(target, "w", encoding="utf-8") as handle:
    handle.write("ORIGINAL")
# 写盘失败时，这一批已记的快照要一起丢掉（不能留下孤儿：文件没变、却多一份快照）。
with mock.patch.object(ba.os, "replace", side_effect=OSError("disk full")):
    try:
        ws.write_file("before-write.txt", "NEW")
        check("写盘失败要报错", False, "没有抛出")
    except ba.ToolError:
        check("写盘失败要报错", True)
check("写盘失败后不留孤儿快照",
      ws.checkpoint_store.list(ws._checkpoint_namespace()) == [],
      ws.checkpoint_store.list(ws._checkpoint_namespace()))
check("写盘失败后文件没变", open(target, encoding="utf-8").read() == "ORIGINAL")
# 写成功：快照在（说明是写前/写后都无所谓的语义仍在，但不再依赖写盘成功才记）
ws.write_file("before-write.txt", "NEW")
check("写成功后有一份快照", len(ws.checkpoint_store.list(ws._checkpoint_namespace())) == 1)

# 单份体积上限：超了就不记（份数有上限但体积没有 = 没上限）
ws = fresh_workspace()
ws._approve = lambda *a, **k: True
huge = os.path.join(ws.root, "huge.txt")
with open(huge, "w", encoding="utf-8") as handle:
    handle.write("a" * 16)
saved_cap = ba.CHECKPOINT_MAX_BYTES
try:
    ba.CHECKPOINT_MAX_BYTES = 1024
    with open(huge, "w", encoding="utf-8") as handle:
        handle.write("a" * 4096)   # 旧内容 4096 字节 > 上限
    ws.write_file("huge.txt", "small")
    check("超单份上限的快照不记", ws.checkpoint_store.list(ws._checkpoint_namespace()) == [],
          ws.checkpoint_store.list(ws._checkpoint_namespace()))
    check("写入本身照常成功", open(huge, encoding="utf-8").read() == "small")
finally:
    ba.CHECKPOINT_MAX_BYTES = saved_cap

# 单会话总字节预算：超了按「整组淘汰最旧」压回来，不超预算
ws = fresh_workspace()
ws._approve = lambda *a, **k: True
saved_budget = ba.CHECKPOINT_BUDGET_BYTES
try:
    ba.CHECKPOINT_BUDGET_BYTES = 40 * 1024
    store_x = ws.checkpoint_store
    body = "b" * (10 * 1024)
    for index in range(6):
        store_x.save(ws._checkpoint_namespace(), f"/tmp/x{index}.txt", body)
    items = store_x.list(ws._checkpoint_namespace())
    total = sum(item["bytes"] for item in items)
    check("字节预算生效（不留 6 份）", len(items) < 6, (len(items), total))
    check("总字节不超预算", total <= ba.CHECKPOINT_BUDGET_BYTES, (total, ba.CHECKPOINT_BUDGET_BYTES))
    check("留的是最新的", items[-1]["path"].endswith("x5.txt"), items[-1]["path"])
finally:
    ba.CHECKPOINT_BUDGET_BYTES = saved_budget

# ---------------------------------------------------------------------------
print("\n== 24. observe_paths 里的文件：命令改过就能 undo ==")
ws = fresh_workspace()
ws.allow_shell = True
ws._approve = lambda *a, **k: True
obs_file = os.path.join(ws.root, "obs.txt")
with open(obs_file, "w", encoding="utf-8") as handle:
    handle.write("old\n")
ws.run_command("sed -i 's/old/new/' obs.txt", timeout_seconds=10, observe_paths=["obs.txt"])
check("命令改过的被观察文件有快照",
      len(ws.checkpoint_store.list(ws._checkpoint_namespace())) == 1,
      ws.checkpoint_store.list(ws._checkpoint_namespace()))
ws.undo()
check("undo 把 shell 改的文件也放回去了", open(obs_file, encoding="utf-8").read() == "old\n",
      open(obs_file, encoding="utf-8").read())

# 内容没变的不记（只是被 observe 了，不是改动）
ws = fresh_workspace()
ws.allow_shell = True
ws._approve = lambda *a, **k: True
plain_file = os.path.join(ws.root, "same.txt")
with open(plain_file, "w", encoding="utf-8") as handle:
    handle.write("same\n")
ws.run_command("true", timeout_seconds=10, observe_paths=["same.txt"])
check("内容没变的被观察文件不记快照",
      ws.checkpoint_store.list(ws._checkpoint_namespace()) == [],
      ws.checkpoint_store.list(ws._checkpoint_namespace()))

# 一次命令改两个被观察文件 → 归成一批，能整批撤
ws = fresh_workspace()
ws.allow_shell = True
ws._approve = lambda *a, **k: True
for name in ("m1.txt", "m2.txt"):
    with open(os.path.join(ws.root, name), "w", encoding="utf-8") as handle:
        handle.write("old\n")
ws.run_command("sed -i 's/old/new/' m1.txt m2.txt", timeout_seconds=10,
               observe_paths=["m1.txt", "m2.txt"])
items = ws.checkpoint_store.list(ws._checkpoint_namespace())
check("两个文件归成一批", len(items) == 2 and len({item["group"] for item in items}) == 1
      and items[0]["group"], items)
check("整批撤销成功", "undid batch of 2 files" in ws.undo(batch=True))

# 没在 observe_paths 里的文件被命令改了：仍然没有快照（老边界不变）
ws = fresh_workspace()
ws.allow_shell = True
ws._approve = lambda *a, **k: True
hidden = os.path.join(ws.root, "not-observed.txt")
with open(hidden, "w", encoding="utf-8") as handle:
    handle.write("old\n")
ws.run_command("sed -i 's/old/new/' not-observed.txt", timeout_seconds=10)
check("没被观察的文件改完仍然没有快照",
      ws.checkpoint_store.list(ws._checkpoint_namespace()) == [],
      ws.checkpoint_store.list(ws._checkpoint_namespace()))

# ---------------------------------------------------------------------------
print("\n== 25. 文件被删掉之后的 undo 报错要说得明白 ==")
ws = fresh_workspace()
ws._approve = lambda *a, **k: True
gone = os.path.join(ws.root, "gone.txt")
with open(gone, "w", encoding="utf-8") as handle:
    handle.write("v1\n")
ws.write_file("gone.txt", "v2\n")
os.unlink(gone)
try:
    ws.undo()
    check("文件没了之后 undo 要拒绝", False, "没有报错")
except ba.ToolError as exc:
    text = str(exc)
    check("文件没了之后 undo 要拒绝", "no longer exists" in text, text)
    check("报错说明了是「不存在」而不是「内容变了」",
          "post-image" not in text and "增" not in text, text)
    check("报错说快照还在（可再试）", "checkpoint retained" in text, text)
check("被删的文件没被偷偷写回来", not os.path.exists(gone))
check("快照还在", len(ws.checkpoint_store.list(ws._checkpoint_namespace())) == 1)

# ---------------------------------------------------------------------------
print("\n== 26. 变更日志：按会话分桶 + 报可读的「前后」 ==")
journal = ba._ChangeJournal()
jf = os.path.join(ws.root, "journal.txt")
with open(jf, "w", encoding="utf-8") as handle:
    handle.write("5 个字节")
with journal.watch("sess-A", [jf], "direct"):
    with open(jf, "w", encoding="utf-8") as handle:
        handle.write("十一个字节的内容")
text = journal.report("sess-A", set())
check("report 用大小而不是哈希", " -> " in text and "字节" in text
      and not any(long in text for long in ("a1b2",)), text)
check("report 仍带 <动作> <种类> <路径>", " direct " in text and jf in text, text)
check("recent 的形状不变（Web 面板在用）",
      journal.recent("sess-A") and set(journal.recent("sess-A")[0]) == {"kind", "path", "before", "after"},
      journal.recent("sess-A"))
# 别的会话写得再多，也不会把 A 的记录挤掉（以前是全进程一个 512 条 deque）
for _ in range(600):
    with journal.watch("sess-B", [jf], "observed"):
        with open(jf, "a", encoding="utf-8") as handle:
            handle.write("x")
check("别的会话挤不掉本会话的记录", len(journal.recent("sess-A")) == 1,
      len(journal.recent("sess-A")))
check("单个会话有自己的上限", len(journal.buckets["sess-B"]) == journal.PER_OWNER,
      len(journal.buckets["sess-B"]))
check("桶数量有上限（超了丢最早的）", len(journal.buckets) <= journal.OWNERS,
      len(journal.buckets))
# 文件从不存在 → 存在的记录里，前值是「不存在」（以前只印一个哈希看不出）
journal2 = ba._ChangeJournal()
fresh_file = os.path.join(ws.root, "appears.txt")
with journal2.watch("sess-C", [fresh_file], "observed"):
    with open(fresh_file, "w", encoding="utf-8") as handle:
        handle.write("hi")
check("文件从无到有记成「不存在 -> N 字节」",
      "不存在 -> " in journal2.report("sess-C", set()), journal2.report("sess-C", set()))

# ---------------------------------------------------------------------------
print()
if failures:
    print("FAILURES: " + ", ".join(failures))
    raise SystemExit(1)
print("all git-summary/undo checks passed")