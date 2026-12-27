from pathlib import Path
import re
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
AGENT = ROOT / "benben-agent.py"
HARNESS = Path(__file__).resolve().with_name("web_js_harness.js")
failures = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else f" {detail}"))
    if not cond:
        failures.append(name)


node = shutil.which("node")
if node is None:
    print("skip web js runtime (node not found)")
    print()
    print("FAILURES: none")
    raise SystemExit(0)

text = AGENT.read_text(encoding="utf-8")
scripts = re.findall(r"<script>\n(.*?)\n</script>", text, re.S)
# 页面里可以有多段内联脚本：一段在 <head> 里抢在样式前设置主题，
# 避免深色用户看到白屏；主脚本永远在最后。
check("at least one inline script", len(scripts) >= 1, len(scripts))
check("theme bootstrap script present", any("benben-theme" in s for s in scripts))
js = scripts[-1]

base = tempfile.mkdtemp(prefix="web-js-")
js_path = str(Path(base) / "benben-web.js")
Path(js_path).write_text(js, encoding="utf-8")

result = subprocess.run(
    [node, str(HARNESS), js_path],
    capture_output=True,
    text=True,
    encoding="utf-8",
    errors="replace",
    timeout=60,
)
output = result.stdout + result.stderr
check(
    "web js executes without runtime errors",
    result.returncode == 0 and "JS_RUNTIME_OK" in result.stdout,
    output[-2000:],
)

# Make sure the harness actually catches use-before-initialization, which is
# what node --check cannot detect.
broken_path = str(Path(base) / "broken.js")
Path(broken_path).write_text(
    "useSkillGroup();\n"
    'const skillGroupEl = document.getElementById("skill-group");\n'
    "function useSkillGroup() { return skillGroupEl; }\n",
    encoding="utf-8",
)
broken = subprocess.run(
    [node, str(HARNESS), broken_path],
    capture_output=True,
    text=True,
    encoding="utf-8",
    errors="replace",
    timeout=60,
)
broken_output = broken.stdout + broken.stderr
check(
    "harness catches TDZ errors",
    broken.returncode != 0
    and "Cannot access" in broken_output,
    broken_output[-1000:],
)

# The session bookkeeping in the browser: a new conversation starts under a
# placeholder id and the first turn replaces it with the real one. The pane
# holding the rendered message must move with it, or the next message opens
# an empty pane and hides the content.
perf = subprocess.run([node, str(Path(__file__).with_name('web_js_stream_render_perf_test.js')), js_path],
                      capture_output=True, text=True, timeout=20)
check('stream frame scheduling', perf.returncode == 0, perf.stdout[-600:] + perf.stderr[:500])

PANE_TEST = Path(__file__).resolve().with_name("web_js_pane_test.js")
if PANE_TEST.exists():
    pane_result = subprocess.run(
        [node, str(PANE_TEST), js_path],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
    )
    pane_output = pane_result.stdout + pane_result.stderr
    check(
        "session pane follows the id change",
        pane_result.returncode == 0 and "all pane checks passed" in pane_result.stdout,
        pane_output[-2000:],
    )
else:
    check("pane test harness present", False, str(PANE_TEST))

# 一轮结束后按钮要换回"发送"。这条专门防作用域错误：doneEvent 一旦声明在
# try 里面，finally 就够不到，抛 ReferenceError 之后同步按钮那步不执行，
# 按钮会一直停在"停止"。node --check 看不出这种问题。
SETTLE_TEST = Path(__file__).resolve().with_name("web_js_send_settle_test.js")
if SETTLE_TEST.exists():
    settle_result = subprocess.run(
        [node, str(SETTLE_TEST), js_path],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
    )
    settle_output = settle_result.stdout + settle_result.stderr
    check(
        "stop button turns back into send after a turn",
        settle_result.returncode == 0
        and "all send-settle checks passed" in settle_result.stdout,
        settle_output[-2000:],
    )
else:
    check("send-settle test harness present", False, str(SETTLE_TEST))

# 侧栏圆点的状态合成：跑着 / 等确认 / 出错 / 新会话占位行。
DOT_TEST = Path(__file__).resolve().with_name("web_js_dot_state_test.js")
if DOT_TEST.exists():
    dot_result = subprocess.run(
        [node, str(DOT_TEST), js_path],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
    )
    dot_output = dot_result.stdout + dot_result.stderr
    check(
        "sidebar dot reflects running / waiting / error",
        dot_result.returncode == 0
        and "all dot state checks passed" in dot_result.stdout,
        dot_output[-2000:],
    )
else:
    check("dot state test harness present", False, str(DOT_TEST))

# 设置面板里"连接"和"模型"两个下拉框必须讲同一件事：切连接后模型列表要跟着
# 换成那条连接的，配置里那个在该连接上根本不存在的模型名要被自动换掉（留着
# 发请求必然被网关拒成 unknown model），改模型下拉要写回连接配置。
MODEL_SYNC_TEST = Path(__file__).resolve().with_name("web_js_model_sync_test.js")
if MODEL_SYNC_TEST.exists():
    sync_result = subprocess.run(
        [node, str(MODEL_SYNC_TEST), js_path],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
    )
    sync_output = sync_result.stdout + sync_result.stderr
    check(
        "connection and model pickers stay in sync",
        sync_result.returncode == 0
        and "all model-sync checks passed" in sync_result.stdout,
        sync_output[-2000:],
    )
else:
    check("model sync test harness present", False, str(MODEL_SYNC_TEST))

# 切会话时整块日志区消失的回归：syncEmptyState 不能拿「当前这一格还没渲染」
# 当成空状态，把 #log-wrap 藏掉。那种情况下 renderHistory 一旦被跳过（这一格
# 正在跑），日志区就永久空白，只有刷新才回来。
BLANK_TEST = Path(__file__).resolve().with_name("web_js_blank_pane_test.js")
if BLANK_TEST.exists():
    blank_result = subprocess.run(
        [node, str(BLANK_TEST), js_path],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
    )
    blank_output = blank_result.stdout + blank_result.stderr
    check(
        "switching to an unrendered pane keeps the log area visible",
        blank_result.returncode == 0
        and "JS_RUNTIME_OK" in blank_result.stdout,
        blank_output[-2000:],
    )
else:
    check("blank pane test harness present", False, str(BLANK_TEST))

# 删掉刚新建的会话之后，同工作区其它会话的消息区空白：removeSession 删掉
# 当前这一格后会切到 "__pending__"，syncEmptyState 把它当成"没有任何会话"，
# 于是藏掉整个 #log-wrap。而 #log 装着所有会话格子，藏了就是每一格都看不见，
# 并且没有回调把它放回来（观察器只盯 #log 的子节点），刷新才恢复。
DELETE_NEW_SESSION_TEST = Path(__file__).resolve().with_name("web_js_delete_new_session_test.js")
if DELETE_NEW_SESSION_TEST.exists():
    delete_result = subprocess.run(
        [node, str(DELETE_NEW_SESSION_TEST), js_path],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
    )
    delete_output = delete_result.stdout + delete_result.stderr
    check(
        "deleting a freshly created session keeps other sessions visible",
        delete_result.returncode == 0
        and "JS_RUNTIME_OK" in delete_result.stdout,
        delete_output[-2000:],
    )
else:
    check("delete-new-session test harness present", False, str(DELETE_NEW_SESSION_TEST))

# renderHistory 的清空目标不能是根容器 #log。#log 装着所有会话格子，
# 哪次调用时 logEl 还指着它，一句 textContent = "" 就把工作区里其它会话的
# 格子一起抹掉；sessionPanes 里的条目还在，paneFor 看 Map 有值就不再重建 DOM，
# 于是切回去永久空白，只有刷新才恢复。已修过两处调用方，这里守住防线本身。
RENDER_HISTORY_TEST = Path(__file__).resolve().with_name("web_js_render_history_guard_test.js")
if RENDER_HISTORY_TEST.exists():
    history_result = subprocess.run(
        [node, str(RENDER_HISTORY_TEST), js_path],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=90,
    )
    history_output = history_result.stdout + history_result.stderr
    check(
        "renderHistory never clears the shared session container",
        history_result.returncode == 0
        and "JS_RUNTIME_OK" in history_result.stdout,
        history_output[-2000:],
    )
else:
    check("render-history guard test harness present", False, str(RENDER_HISTORY_TEST))

# 点开会话时消息区空白：以前 openSession 只看本地的 pane.busy，审批超时后
# 那个标志卡在 true，就跳过 renderHistory，消息区一直空着，刷新才恢复。
# 现在以 /api/open 返回的 running 为准。
OPEN_SESSION_TEST = Path(__file__).resolve().with_name("web_js_open_session_test.js")
if OPEN_SESSION_TEST.exists():
    open_result = subprocess.run(
        [node, str(OPEN_SESSION_TEST), js_path],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
    )
    open_output = open_result.stdout + open_result.stderr
    check(
        "opening a session renders its history even after a stale busy flag",
        open_result.returncode == 0
        and "all open-session checks passed" in open_result.stdout,
        open_output[-2000:],
    )
else:
    check("open-session test harness present", False, str(OPEN_SESSION_TEST))

# 工作区是独立于会话的东西。侧栏的组以前按会话列表分桶，会话删光，
# 那个工作区的组就整个不见了——用户看到的是"删会话顺带把工作区删了"。
# 这条守住：工作区列表才是权威，空工作区照样列出来。
WORKSPACE_GROUP_TEST = Path(__file__).resolve().with_name("web_js_workspace_group_test.js")
if WORKSPACE_GROUP_TEST.exists():
    group_result = subprocess.run(
        [node, str(WORKSPACE_GROUP_TEST), js_path],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
    )
    group_output = group_result.stdout + group_result.stderr
    check(
        "a workspace stays in the sidebar after its sessions are gone",
        group_result.returncode == 0
        and "all workspace group checks passed" in group_result.stdout,
        group_output[-2000:],
    )
else:
    check("workspace group test harness present", False, str(WORKSPACE_GROUP_TEST))

# 工作区默认模型（前端）：组头 ◆ 标记、右键菜单文案、askSelect 单选框、
# 新建弹窗默认项随工作区（手选后不覆盖）、相同不钉。
WORKSPACE_MODEL_TEST = Path(__file__).resolve().with_name("web_js_workspace_model_test.js")
if WORKSPACE_MODEL_TEST.exists():
    ws_model_result = subprocess.run(
        [node, str(WORKSPACE_MODEL_TEST), js_path],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
    )
    ws_model_output = ws_model_result.stdout + ws_model_result.stderr
    check(
        "workspace default model: chip, menu, askSelect, dialog default, pin only when changed",
        ws_model_result.returncode == 0
        and "all workspace-model checks passed" in ws_model_result.stdout,
        ws_model_output[-2000:],
    )
else:
    check("workspace model test harness present", False, str(WORKSPACE_MODEL_TEST))

# 侧栏"+ 新建"曾经把事件对象当工作区路径传进去，一打开就抛
# "(workspace || "").trim is not a function"。这条守住它的两条修法：
# 调用点不传事件对象，函数内部也只认字符串。
NEW_SESSION_TEST = Path(__file__).resolve().with_name("web_js_new_session_test.js")
if NEW_SESSION_TEST.exists():
    new_session_result = subprocess.run(
        [node, str(NEW_SESSION_TEST), js_path],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
    )
    new_session_output = new_session_result.stdout + new_session_result.stderr
    check(
        "opening the new-session dialog survives a click event",
        new_session_result.returncode == 0
        and "all new-session checks passed" in new_session_result.stdout,
        new_session_output[-2000:],
    )
else:
    check("new-session test harness present", False, str(NEW_SESSION_TEST))

# 切换会话时，历史必须重新渲染。以前拿"这一格是否已有内容"当条件，有就
# 跳过；残留的空壳或过期内容于是永远留在那儿，切过去看着是空的，刷新才好。
# 只有正在跑的会话才该跳过——它还在往这一格里写。
# #log 是所有会话格子的容器。空状态曾经把它整个藏起来，结果一切换会话
# 每一格都看不见（"切回来内容没了，刷新才出来"）。藏的必须是外层 wrap。
# 空状态的判据也必须是"有没有会话"，不能是"这一格有没有子元素"：切到还没
# 渲染的会话时 pane 本来就是空的，按它判断会把整块日志区藏掉。
check(
    "empty state hides the wrapper, never the pane container",
    "logWrapEl.hidden = !hasSession" in text
    and "logRootEl.hidden" not in text,
)
check(
    "empty state keys off having a session, not a non-empty pane",
    "const hasSession = !!(curPaneKey && curPaneKey !== \"__pending__\")" in text
    and "childElementCount > 0" not in text
    and "sessionRows.length > 0" in text,
)

# 压缩完成后摘要块在底部；紧随其后的 done/turn_snapshot 重拉（自动压缩是在
# 回合开始前触发的，回合一结束 done 立刻就来）仍按底部渲染一次；之后的任何
# 加载按真实时间位置。以前没有这个一次性标志，done 重拉把刚堆到底部的块
# 换回了中间——"压完没在底部"。
COMPACT_POS_TEST = Path(__file__).resolve().with_name("web_js_compact_position_test.js")
if COMPACT_POS_TEST.exists():
    compact_pos_result = subprocess.run(
        [node, str(COMPACT_POS_TEST), js_path],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
    )
    compact_pos_output = compact_pos_result.stdout + compact_pos_result.stderr
    check(
        "compact block: bottom right after compaction, real position on later reloads",
        compact_pos_result.returncode == 0
        and "all compact-position checks passed" in compact_pos_result.stdout,
        compact_pos_output[-2000:],
    )
else:
    check("compact-position test harness present", False, str(COMPACT_POS_TEST))

print()
if failures:
    print("FAILURES:", ", ".join(failures))
    raise SystemExit(1)
print("FAILURES: none")
