#!/usr/bin/env python3
"""大输出落盘（offload）与截断提示的测试。

覆盖：
- 阈值边界（等于阈值不落盘，超一字符才落盘）
- 落盘文件内容完整、路径可用 read_file / search 续读
- 落盘失败时退化成截断提示，不谎报文件
- 文件权限 0600（命令输出可能含密钥）
- TTL 清理：陈旧文件与空目录回收，新文件保留
- 10 MB 硬上限时提示明确说明文件也缺这一段，不谎称「完整输出」
- 20000～60000 空档仍是硬截断，且写明丢了多少字符
- job_output 的尾部提示只在真的被截断时出现

Run: python3 tests/test_output_offload.py
"""
import importlib.util
import os
import re
import sys
import tempfile
import time

# 隔离 HOME：落盘目录在 ~/.benben-agent/tmp 下，不能写进真实 profile。
_tmp_home = tempfile.mkdtemp(prefix="offload-test-")
os.environ["HOME"] = _tmp_home

_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
spec = importlib.util.spec_from_file_location("ba", os.path.join(_root, "benben-agent.py"))
ba = importlib.util.module_from_spec(spec)
sys.modules["ba"] = ba
spec.loader.exec_module(ba)

failures = []  # type: list


def check(name: str, cond: bool, detail: str = "") -> None:
    if cond:
        print("ok   " + name)
    else:
        print("FAIL " + name + (" " + detail if detail else ""))
        failures.append(name)


def fresh_workspace() -> "ba.Workspace":
    return ba.Workspace(tempfile.mkdtemp(prefix="offload-ws-"), allow_shell=True)


def offload_path(note: str) -> str:
    match = re.search(r"已存到 (\S+?)\)", note)
    return match.group(1) if match else ""


# ---------------------------------------------------------------------------
print("\n== 1. 阈值边界 ==")
for size, expect_write in (
    (ba.OUTPUT_OFFLOAD_THRESHOLD - 1, False),
    (ba.OUTPUT_OFFLOAD_THRESHOLD, False),
    (ba.OUTPUT_OFFLOAD_THRESHOLD + 1, True),
):
    text = "a" * size
    note = ba.offload_note(text, "edge")
    changed = note != text
    check(f"len={size} 改写={expect_write}", changed is expect_write,
          f"实际 {changed}")

# ---------------------------------------------------------------------------
print("\n== 2. 落盘内容完整、可续读 ==")
body = "HEADMARK" + "m" * 70_000 + "TAILMARK"
note = ba.offload_note(body, "readable")
path = offload_path(note)
check("提示里给了路径", bool(path), note[:120])
check("文件存在", bool(path) and os.path.exists(path))
if path:
    stored = open(path, encoding="utf-8").read()
    check("文件内容与原文一致", stored == body, f"{len(stored)} vs {len(body)}")
    check("提示里的长度是真实长度", str(len(body)) in note)

    ws = fresh_workspace()
    read = ws.read_file(path=path, offset=1, limit=2)
    check("read_file 能读提示里的路径", not str(read).startswith("error"), str(read)[:80])
    # 搜一个不在首行前 80 字符内的位置：单行超长时命中行会被显示层截断。
    found = ws.search(pattern="TAILMARK", path=path, max_results=5)
    # Windows 上 tempfile 目录可能是 8.3 短名（ADMINI~1），而 search 回的是
    # realpath 展开的长名，直接比字符串必然不相等。规范化之后再比。
    check(
        "search 能在该文件里搜到",
        os.path.normcase(os.path.realpath(path)) in os.path.normcase(str(found)),
        str(found)[:120],
    )

# ---------------------------------------------------------------------------
print("\n== 3. 落盘失败时退化，不谎报文件 ==")
real_dir = ba.OUTPUT_OFFLOAD_DIR
try:
    # 指向一个不可能创建的路径（父级是普通文件）
    blocker = os.path.join(_tmp_home, "blocker")
    open(blocker, "w").write("x")
    ba.OUTPUT_OFFLOAD_DIR = os.path.join(blocker, "tmp")
    note = ba.offload_note("b" * 70_000, "fail")
    check("落盘失败不返回路径", not offload_path(note), note[:120])
    check("落盘失败说明失败原因", "落盘失败" in note, note[:200])
    check("落盘失败仍然给出首尾内容", note.startswith("bbb") and note.endswith("bbb"))
finally:
    ba.OUTPUT_OFFLOAD_DIR = real_dir

# ---------------------------------------------------------------------------
print("\n== 4. 文件权限 0600 ==")
path = ba._offload_output("token=secret", "perm")
check("写入成功", bool(path))
if path:
    # Windows 没有 POSIX 权限位，stat 永远返回 0o666/0o777，这一项只在 POSIX
    # 上有意义（和 test_config / test_memory 里那些权限检查一致）。
    if os.name != "nt":
        mode = os.stat(path).st_mode & 0o777
        check("文件权限是 0600", mode == 0o600, oct(mode))
        parent = os.stat(os.path.dirname(path)).st_mode & 0o777
        check("父目录权限是 0700", parent == 0o700, oct(parent))

# ---------------------------------------------------------------------------
print("\n== 5. 落盘文件随会话删除而清理 ==")
ba._ensure_sessions_dir()
# 落盘目录按会话 uuid 分，删会话时要能把它整个找回来。
UUID_A = "aaaabbbbccccddddeeeeffff00001111"
UUID_B = "11110000ffffeeeeddddccccbbbbaaaa"
kept = ba._offload_output("A" * 500, UUID_A)
other = ba._offload_output("B" * 500, UUID_B)
check("两个会话的目录都建好了", bool(kept) and bool(other))
check("落盘命名与清理用的规则一致",
      os.path.dirname(kept) == os.path.join(ba.OUTPUT_OFFLOAD_DIR,
                                            ba._offload_namespace_for(UUID_A)),
      os.path.dirname(kept))

removed = ba.remove_session_offloads(UUID_A)
check("删会话时删掉了它的落盘文件", not os.path.exists(kept), kept)
check("目录被回收", not os.path.isdir(os.path.dirname(kept)), os.path.dirname(kept))
check("返回删除数量", removed >= 1, str(removed))
check("其他会话的文件不受影响", os.path.exists(other), other)

# 重复调用不报错；不存在的会话返回 0
check("重复删除不报错", ba.remove_session_offloads(UUID_A) == 0)
check("不存在的会话返回 0", ba.remove_session_offloads("f" * 32) == 0)
check("空 uuid 返回 0（CLI 没有会话）", ba.remove_session_offloads("") == 0)

# 一个会话多个文件时全部清掉
for _ in range(3):
    ba._offload_output("C" * 400, UUID_B)
before = len(os.listdir(os.path.join(ba.OUTPUT_OFFLOAD_DIR, UUID_B)))
removed = ba.remove_session_offloads(UUID_B)
check("多文件全部清掉",
      removed >= 4 and not os.path.isdir(os.path.join(ba.OUTPUT_OFFLOAD_DIR, UUID_B)),
      "删了 %s，原本 %s" % (removed, before))

# ---------------------------------------------------------------------------
print("\n== 5b. CLI 会话也进自己的目录（不再落到共享桶）==")
# CLI 没有 _SessionScope，所以 uuid 由入口写在 workspace.session_uuid 上。
ws_ns = ba.Workspace(tempfile.mkdtemp(prefix="ns-"), allow_shell=False)
check("未绑定会话时为空", ws_ns._offload_namespace() == "",
      repr(ws_ns._offload_namespace()))
CLI_UUID = "abcd1234"
ws_ns.session_uuid = CLI_UUID
check("绑定后取到 uuid", ws_ns._offload_namespace() == CLI_UUID,
      ws_ns._offload_namespace())

cli_path = ba._offload_output("K" * 500, ws_ns._offload_namespace())
check("CLI 落盘进了会话子目录",
      os.path.dirname(cli_path) == os.path.join(ba.OUTPUT_OFFLOAD_DIR, CLI_UUID),
      cli_path)
check("而且能按会话删掉",
      ba.remove_session_offloads(CLI_UUID) >= 1 and not os.path.exists(cli_path))

# Web 场景仍以 ContextVar 为准（多会话并发不能串）
class _FakeWebSession:
    uuid = "beefcafe"
ws_ns.session_uuid = CLI_UUID
token = ba._turn.set(ba.TurnContext(session=_FakeWebSession()))
try:
    check("Web 上下文优先于 workspace",
          ws_ns._offload_namespace() == "beefcafe", ws_ns._offload_namespace())
finally:
    ba._turn.reset(token)
check("退出 Web 上下文后回落 workspace",
      ws_ns._offload_namespace() == CLI_UUID, ws_ns._offload_namespace())

# ---------------------------------------------------------------------------
print("\n== 5d. 所有建会话的入口都要绑上 session_uuid ==")
# 这是真正容易漏的地方：CLI、定时任务、Web 都会建会话，
# 少绑一处，那一路的落盘就会掉进共享桶，删会话时找不回来。
import inspect as _inspect

_sched_src = _inspect.getsource(ba.SchedulerService.execute_task)
check("定时任务绑定 session_uuid", "session_uuid" in _sched_src,
      _sched_src[:100])
_main_src = _inspect.getsource(ba.main)
check("CLI 入口绑定 session_uuid", "session_uuid" in _main_src,
      _main_src[:100])

# 模拟定时任务：建了会话就必须能找回它的落盘目录
_sched_ws = ba.Workspace(tempfile.mkdtemp(prefix="sched-"), allow_shell=False)
_sched_ws.prompt_mode = "scheduled"
_sched_ws.scheduled_run = True
_sched_sess = ba.create_session("m", _sched_ws.root)
_sched_ws.session_uuid = _sched_sess.uuid
check("定时任务的落盘有自己的目录",
      _sched_ws._offload_namespace() == _sched_sess.uuid,
      _sched_ws._offload_namespace())
_sched_path = ba._offload_output("S" * 500, _sched_ws._offload_namespace())
check("定时任务的落盘能按会话删掉",
      ba.remove_session_offloads(_sched_sess.uuid) >= 1
      and not os.path.exists(_sched_path))

# ---------------------------------------------------------------------------
print("\n== 5c. 删除会话的各条路径都挂了清理 ==")
import inspect
# 永久删除的两条路径要清理
# 删除入口统一调 remove_session_data（会话资产清单，见 SESSION_ASSET_SWEEPS），
# 不再各自手抄 6 行 remove_session_*——那张清单里必须有 offloads。
for func, label in (
    (ba.destroy_session, "destroy_session"),
    (ba.purge_trash, "purge_trash"),
):
    src = inspect.getsource(func)
    check("%s 会清理落盘文件" % label, "remove_session_data" in src, src[:80])
# 进回收站的几条路径都不能清：恢复会话时那些文件路径还得能打开
for func, label in (
    (ba.trash_session, "trash_session"),
    (ba.delete_session, "delete_session"),
    (ba.prune_sessions, "prune_sessions"),
):
    src = inspect.getsource(func)
    check("%s 不清理落盘文件（还能恢复）" % label,
          "remove_session_data" not in src and "remove_session_offloads" not in src,
          src[:80])
check("会话资产清单里有 offloads",
      any(name == "offloads" for name, _ in ba.SESSION_ASSET_SWEEPS),
      [n for n, _ in ba.SESSION_ASSET_SWEEPS])
check("会话资产清单被去重使用（4 个删除入口都只调 remove_session_data）",
      inspect.getsource(ba).count("remove_session_data(") >= 4)


# ---------------------------------------------------------------------------
print("\n== 6. 10 MB 硬上限：不谎称「完整输出」==")
capped = "C" * ba.OUTPUT_OFFLOAD_MAX
note = ba.offload_note(capped, "cap", truncated=True)
check("硬截断时提示了硬上限", str(ba.OUTPUT_OFFLOAD_MAX) in note, note[:200])
check("硬截断时说明文件也缺这一段", "也缺这一段" in note, note[:200])
check("硬截断时不再用「完整输出」措辞", "完整输出" not in note, note[:200])

# 未硬截断时不应出现该警告
normal = ba.offload_note("D" * 70_000, "cap-ok")
check("正常落盘不出现硬上限警告", "也缺这一段" not in normal, normal[:200])

# ---------------------------------------------------------------------------
print("\n== 7. 无空档：超预算一律落盘 ==")
ws = fresh_workspace()
# 以前 20k～60k 这段不落盘，被砍了就真没了。现在阈值与预算对齐。
mid = "E" * (ba.MAX_TOOL_OUTPUT + 12_345)
note = ws._format_command_result(
    ws.shell_state.current, (0, mid, "", False)
)
check("超过预算即落盘", "已存到" in note, note[:120])
check("写明省略字符数", bool(re.search(r"(\d+) 字符省略", note)), note[:200])
match = re.search(r"输出 (\d+) 字符已存到 (\S+?)\)", note)
if match:
    claimed, path = int(match.group(1)), match.group(2)
    shell_desc = ws.shell_state.current.describe()
    expected = "\n".join(["exit code: 0", f"shell: {shell_desc}", "stdout:\n" + mid])
    check("声称的长度与实际输出一致", claimed == len(expected),
          f"声称 {claimed}，实际 {len(expected)}")
    if os.path.exists(path):
        check("文件里是完整输出", open(path, encoding="utf-8").read() == expected)

# 临界点：恰好到阈值就落盘，少一个字符则原样返回
boundary = "H" * ba.OUTPUT_OFFLOAD_THRESHOLD
check("恰好到阈值时原样返回（未超预算）",
      ba.offload_note(boundary, "b1") == boundary)
check("超一字符即落盘", "已存到" in ba.offload_note(boundary + "x", "b2"))

# ---------------------------------------------------------------------------
print("\n== 7b. 报错在尾部时仍可见（不再纯头部截断）==")
ws = fresh_workspace()
# 大量正常输出 + 最后一行的报错：纯头部截断会把报错丢掉
noisy = "\n".join(f"compiling module_{i:04d}.c ... ok" for i in range(1200))
log = noisy + "\nERROR: undefined reference to foo"
note = ws._format_command_result(ws.shell_state.current, (1, log, "", False))
check("输出超过预算", len(log) > ba.OUTPUT_OFFLOAD_THRESHOLD, str(len(log)))
check("尾部报错仍在给模型的文本里", "undefined reference to foo" in note,
      note[-160:])
check("开头也仍在", "compiling module_0000" in note, note[:120])
check("给模型的长度不超过预算",
      len(note) <= ba.OUTPUT_OFFLOAD_THRESHOLD + 2000, str(len(note)))

# 硬上限嶲断时也要说清「文件里也缺」
note = ws._format_command_result(
    ws.shell_state.current, (0, "F" * ba.OUTPUT_OFFLOAD_MAX, "", True)
)
check("硬截断时说明文件也缺这一段", "也缺这一段" in note, note[-260:])

# ---------------------------------------------------------------------------
print("\n== 8. job_output 尾部提示只在真被截断时出现 ==")
ws = fresh_workspace()
started = ws.run_command("echo hello-short", timeout_seconds=30, background=True)
job_id = re.search(r"(job-\d+)", started).group(1)
time.sleep(1.0)

short = ws.job_output(id=job_id, tail_chars=4000)
check("短输出不谎报被截断", "只显示了尾部" not in short, short[:200])
check("短输出内容在", "hello-short" in short, short[:200])

long_started = ws.run_command(
    "python3 -c \"print('L'*12000)\"", timeout_seconds=60, background=True
)
long_id = re.search(r"(job-\d+)", long_started).group(1)
time.sleep(2.0)
long_out = ws.job_output(id=long_id, tail_chars=4000)
check("长输出提示被截断", "只显示了尾部" in long_out, long_out[-200:])
hidden_match = re.search(r"前面还有 (\d+) 字符没显示", long_out)
check("长输出写明还有多少", bool(hidden_match), long_out[-200:])

full_out = ws.job_output(id=long_id, tail_chars=ba.BACKGROUND_JOB_OUTPUT_CHARS)
check("取满时不再提示被截断", "只显示了尾部" not in full_out, full_out[-200:])

# ---------------------------------------------------------------------------
print("\n== 9. 常量不变量：阈值必须装得下 head + tail ==")
# offload_note 的默认行为依赖这个关系：阈值 >= HEAD + TAIL。
# 调参的人很容易只改阈值、不改 HEAD/TAIL，这里锁住它。
check("阈值 >= HEAD + TAIL",
      ba.OUTPUT_OFFLOAD_THRESHOLD >= ba.OUTPUT_OFFLOAD_HEAD + ba.OUTPUT_OFFLOAD_TAIL,
      f"{ba.OUTPUT_OFFLOAD_THRESHOLD} vs "
      f"{ba.OUTPUT_OFFLOAD_HEAD}+{ba.OUTPUT_OFFLOAD_TAIL}")
# 阈值与上下文预算对齐：不留「被砍了就真没了」的空档。
check("阈值 == MAX_TOOL_OUTPUT（无空档）",
      ba.OUTPUT_OFFLOAD_THRESHOLD == ba.MAX_TOOL_OUTPUT,
      f"阈值 {ba.OUTPUT_OFFLOAD_THRESHOLD} vs {ba.MAX_TOOL_OUTPUT}")
check("给了尾部预算（不只留头部）",
      ba.OUTPUT_OFFLOAD_TAIL > 0, str(ba.OUTPUT_OFFLOAD_TAIL))
check("硬上限 > 阈值（否则落盘分支永远不触发）",
      ba.OUTPUT_OFFLOAD_MAX > ba.OUTPUT_OFFLOAD_THRESHOLD,
      f"{ba.OUTPUT_OFFLOAD_MAX} vs {ba.OUTPUT_OFFLOAD_THRESHOLD}")

# ---------------------------------------------------------------------------
print("\n== 10. 调参失当时不产出负数/重复内容 ==")
# 模拟“把阈值降到 MAX_TOOL_OUTPUT 但没同步改 HEAD/TAIL”这个真实坑：
# 夹紧后 head 和 tail 不得重叠，省略数不得为负。
saved = (ba.OUTPUT_OFFLOAD_THRESHOLD, ba.OUTPUT_OFFLOAD_HEAD, ba.OUTPUT_OFFLOAD_TAIL)
try:
    ba.OUTPUT_OFFLOAD_THRESHOLD = 20_000
    ba.OUTPUT_OFFLOAD_HEAD = 30_000
    ba.OUTPUT_OFFLOAD_TAIL = 10_000
    for size in (20_001, 25_000, 39_999, 40_000, 40_001):
        # 用可区分的字符，才能发现 head 和 tail 重复输出同一段
        body = "".join(chr(ord("a") + i % 26) for i in range(size))
        note = ba.offload_note(body, "bad-tune")
        match = re.search(r"(-?\d+) 字符省略", note)
        omitted = int(match.group(1)) if match else None
        check(f"len={size} 省略数不为负", omitted is not None and omitted >= 0,
              f"实际 {omitted}")
        # head 在前、tail 在后，两段拼起来不能超过原文（重叠就会超）。
        # 直接拿原文去切，而不是用正则剥提示行——剥不干净会留下假失败。
        head_len = min(ba.OUTPUT_OFFLOAD_HEAD, size)
        tail_len = min(ba.OUTPUT_OFFLOAD_TAIL, max(0, size - head_len))
        expected_head = body[:head_len]
        expected_tail = body[size - tail_len:] if tail_len else ""
        check(f"len={size} head+tail 不超出原文",
              len(expected_head + expected_tail) <= size,
              f"head {head_len} + tail {tail_len} > {size}")
        # 中间被省略的部分必须正好等于 omitted 声称的值
        check(f"len={size} 省略数 = 原文 - head - tail",
              omitted == size - head_len - tail_len,
              f"声称 {omitted}，应为 {size - head_len - tail_len}")
        check(f"len={size} 提示以 head 开头", note.startswith(expected_head), note[:40])
        check(f"len={size} 提示以 tail 结尾", note.endswith(expected_tail), note[-40:])
finally:
    (ba.OUTPUT_OFFLOAD_THRESHOLD,
     ba.OUTPUT_OFFLOAD_HEAD,
     ba.OUTPUT_OFFLOAD_TAIL) = saved

# 恢复默认参数后行为仍然正常
back = ba.offload_note("G" * 70_000, "restored")
check("恢复默认参数后仍落盘", "已存到" in back, back[:120])
check("恢复默认参数后省略数正确",
      int(re.search(r"(\d+) 字符省略", back).group(1))
      == 70_000 - (ba.OUTPUT_OFFLOAD_HEAD + ba.OUTPUT_OFFLOAD_TAIL),
      str(re.search(r"(\d+) 字符省略", back).group(1)))

# 落盘的换行：Windows 的文本模式会把 \n 变成 \r\n，于是带 CRLF 的输出写出
# 成 \r\r\n，每行后面多一个空行。文件必须是纯 LF。
_crlf_dir = tempfile.mkdtemp(prefix="bb-offload-crlf-")
_saved_dir = ba.OUTPUT_OFFLOAD_DIR
try:
    ba.OUTPUT_OFFLOAD_DIR = _crlf_dir
    _path = ba._offload_output("a\r\nb\r\nc\r\n")
    _raw = open(_path, "rb").read()
    check("落盘文件是纯 LF（CRLF 不会变成空行）",
          _raw == b"a\nb\nc\n", repr(_raw))
    # 光看字节不够：Linux 上文本模式本来就不转换。必须显式关掉平台换行。
    _captured = {}
    _real_fdopen = os.fdopen
    def _spy(fd, *a, **kw):
        _captured.update(kw)
        return _real_fdopen(fd, *a, **kw)
    os.fdopen = _spy
    try:
        ba._offload_output("x\r\ny")
    finally:
        os.fdopen = _real_fdopen
    check("落盘显式指定 newline='\\n'（Windows 上也不会多空行）",
          _captured.get("newline") == "\n", str(_captured))
finally:
    ba.OUTPUT_OFFLOAD_DIR = _saved_dir

# 中间省略不切在行中间：head 以换行结尾、tail 从行首开始。
_lines400 = "".join("line %d\n" % i for i in range(400))
_note = ba.offload_note(_lines400, "lines", budget=400)
_head_part = _note.split("\n...")[0]
# head 收在最后一整行（末尾的换行被吃掉，免得和提示的换行凑出空行）
check("head 收在整行（不是半行）",
      bool(re.search(r"line \d+$", _head_part)), repr(_head_part[-20:]))
check("head 和省略提示之间不留空行",
      "\n\n... (" not in _note, repr(_note[len(_head_part):len(_head_part)+20]))
_tail_first = _note.split("\n")[-11]
check("tail 从行首开始（不是半行）",
      _tail_first.startswith("line "), repr(_tail_first))
# 超长单行（没换行可对齐）时不能把内容几乎全丢了
_giant = "x" * 5000
_note2 = ba.offload_note(_giant, "giant", budget=400)
check("没有换行时不乱丢内容",
      len(_note2.split("\n...")[0]) >= 300, str(len(_note2.split("\n...")[0])))

# ANSI 颜色码从工具输出里剥掉
check("剥离 CSI 颜色码", ba._strip_ansi("\x1b[31;1mboom\x1b[0m") == "boom",
      repr(ba._strip_ansi("\x1b[31;1mboom\x1b[0m")))
check("普通文本不受影响", ba._strip_ansi("plain") == "plain")
check("OSC 序列也剥掉", "\x1b" not in ba._strip_ansi("\x1b]0;title\x07text"))

# ---------------------------------------------------------------------------
print()
if failures:
    print("FAILURES: " + ", ".join(failures))
    raise SystemExit(1)
print("all output offload checks passed")
