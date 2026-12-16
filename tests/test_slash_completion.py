#!/usr/bin/env python3
"""斜杠命令的单一数据源、补全引擎，以及两端一致性。

这套功能有三处容易悄悄坏掉，所以都固定成测试：

1. 命令表（SLASH_COMMANDS）和两端实际分派漂移。历史上就漂过：CLI 有
   /bot、/ssh、/memory 而 Web 没有，/help 只保留在 CLI，
   CLI 分派里还留着一个 help 没写的 /skills 别名。这里直接扫源码，检查
   表里每个命令在对应端的 if 链里真的有人处理，反过来也查。
2. 补全位置算错。补全最常见的 bug 是「补错了词」：把光标前一个词当成本
   词，或者在 `/session ` 之后不弹二级。这里用纯函数测，不依赖终端。
3. 帮助文案和命令表脱节。print_help 和 Web 帮助弹窗都由表生成，这里验证
   它们确实覆盖了表里的每个命令。

Run: python3 tests/test_slash_completion.py
"""
import importlib.util
import io
import os
import re
import sys
import tempfile
from pathlib import Path

home = tempfile.mkdtemp(prefix="slash-complete-")
os.environ["HOME"] = home
os.environ["BENBEN_CONFIG"] = os.path.join(home, "config.json")

ROOT = Path(__file__).resolve().parents[1]
AGENT = ROOT / "benben-agent.py"
spec = importlib.util.spec_from_file_location("agent_slash", str(AGENT))
agent = importlib.util.module_from_spec(spec)
sys.modules["agent_slash"] = agent
spec.loader.exec_module(agent)

failures = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else f"  {detail}"))
    if not cond:
        failures.append(name)


def labels(line, cursor=None, scope="cli", workspace=None):
    return [
        cand.label
        for cand in agent.slash_candidates(line, cursor, scope=scope, workspace=workspace)
    ]


# ---------- 1. 命令表本身 ----------
names = [cmd.name for cmd in agent.SLASH_COMMANDS]
check("command table is non-empty", len(names) > 15, len(names))
check("command names are unique", len(names) == len(set(names)), names)
check(
    "every command has a summary",
    all(cmd.summary.strip() for cmd in agent.SLASH_COMMANDS),
    [cmd.name for cmd in agent.SLASH_COMMANDS if not cmd.summary.strip()],
)
check(
    "aliases do not collide with command names",
    not (set(agent.SLASH_BY_NAME) - set(names))
    or all(agent.SLASH_BY_NAME[a].name != a for a in set(agent.SLASH_BY_NAME) - set(names)),
    set(agent.SLASH_BY_NAME),
)
# /skills 这个别名曾经只在 CLI 分派里有、帮助里没有，现在由表统一声明。
check("the skills alias is declared", agent.SLASH_BY_NAME.get("skills") is not None)
check(
    "skills alias points at skill",
    agent.SLASH_BY_NAME["skills"].name == "skill",
    agent.SLASH_BY_NAME.get("skills").name if agent.SLASH_BY_NAME.get("skills") else None,
)

cli_names = {cmd.name for cmd in agent.slash_commands_for("cli")}
web_names = {cmd.name for cmd in agent.slash_commands_for("web")}
check("cli exposes commands", len(cli_names) > 20, len(cli_names))
check("web exposes commands", len(web_names) > 10, len(web_names))
check("web is a subset of cli", web_names <= cli_names, web_names - cli_names)

# ---------- 2. 表和两端分派一致 ----------
source = io.open(AGENT, encoding="utf-8").read()

# CLI 分派有三种写法：
#   user_input == "/plan"  /  user_input.startswith("/plan ")  /
#   user_input in ("/exit", "/quit")
cli_dispatch = set(
    re.findall(r'user_input\s*(?:==|\.startswith\()\s*"(/[a-z]+)', source)
)
for group in re.findall(r"user_input\s+in\s+\(([^)]*)\)", source):
    cli_dispatch |= set(re.findall(r'"(/[a-z]+)"', group))
cli_dispatch = {name.lstrip("/") for name in cli_dispatch}
check("found the cli dispatcher", len(cli_dispatch) > 10, sorted(cli_dispatch))

missing_in_cli = cli_names - cli_dispatch
check("every cli command is dispatched", not missing_in_cli, sorted(missing_in_cli))
# 声明过的别名在分派里出现是正常的（/skills 就是 /skill 的别名）。
ghost_in_cli = cli_dispatch - cli_names - set(agent.SLASH_ALIASES)
check("no cli command is dispatched without being in the table", not ghost_in_cli, sorted(ghost_in_cli))

# Web 分派：形如  text.match(/^\/session(?:\s+(.*))?$/) 或 /^\/status$/.test(text)
web_regex = set(re.findall(r'/\^\\/([a-z]+)', source))
web_regex |= set(re.findall(r'\\/([a-z]+)(?:\?|\\b)', source))
check("found the web dispatcher", len(web_regex) > 5, sorted(web_regex))
missing_in_web = web_names - web_regex
check("every web command is dispatched", not missing_in_web, sorted(missing_in_web))

# ---------- 3. 补全位置 ----------
# 空输入和普通消息都不该补全。
check("plain message is not completed", labels("hello world") == [])
check("empty line is not completed", labels("") == [])
check("slash mid-message is not completed", labels("say /ses") == [])

# 行首 / 列出全部一级命令。
first = labels("/")
check("bare slash lists commands", len(first) >= len(web_names), len(first))
check("bare slash is alphabetically ordered by table", first[0] == "/help", first[0])
check("slash candidates start with a slash", all(item.startswith("/") for item in first))

# 前缀筛掉不符的。
check("prefix narrows commands", labels("/sess") == ["/session"], labels("/sess"))
check("unknown prefix yields nothing", labels("/zzz") == [], labels("/zzz"))

# 第一级之后弹二级。
sub = labels("/session ")
check("subcommands are offered after a space", "list" in sub and "new" in sub, sub[:6])
check("subcommand candidates have no slash", all(not item.startswith("/") for item in sub))

# 二级前缀。
check("subcommand prefix narrows", labels("/session tr") == ["trash"], labels("/session tr"))

# 三级：/session trash delete 后面接动态的会话值。
# 没有会话数据时这一级应该为空，而不是退回上层候选。
deep = labels("/session trash ")
check("third level offers literal subcommands", set(deep) == {"delete", "empty"}, deep)

# 固定枚举。
check("plan choices", {"on", "off", "show", "approve", "reject", "rollback"} <= set(labels("/plan ")), labels("/plan "))
check("goal command listed", "goal" in {cmd.name for cmd in agent.SLASH_COMMANDS}, [cmd.name for cmd in agent.SLASH_COMMANDS])
check("goal is freeform", labels("/goal start ") == [], labels("/goal start "))
check("stream choices", set(labels("/stream ")) == {"on", "off", "auto", "status"}, labels("/stream "))

# 自由输入的位置不给候选：硬补会覆盖用户想打的字。
check("rename has no candidates", labels("/session rename ") == [], labels("/session rename "))
check(
    "rename keeps accepting text",
    labels("/session rename 我的标题") == [],
    labels("/session rename 我的标题"),
)
# 语法树外不再干预。
check("beyond the tree yields nothing", labels("/plan on extra ") == [])
check("unknown subcommand yields nothing", labels("/session nope ") == [])

# 走错分支后不该再猜。
check("closed node stops completing", labels("/status ") == [], labels("/status "))

# ---------- 4. 大小写 ----------
check("command match is case-insensitive", labels("/SESS") == ["/session"], labels("/SESS"))
check("subcommand match is case-insensitive", labels("/session TR") == ["trash"], labels("/session TR"))

# ---------- 5. 两级共享同一张表 ----------
web_slash = labels("/", scope="web")
cli_slash = labels("/", scope="cli")
check("cli has at least as many commands as web", len(cli_slash) >= len(web_slash), (len(cli_slash), len(web_slash)))
check("cli-only command is absent from web", "/ssh" in cli_slash and "/ssh" not in web_slash,
      (cli_slash[:5], web_slash[:5]))
check("web keeps the shared commands", "/session" in web_slash, web_slash)

# ---------- 6. 写回输入框 ----------
line, pos = agent.apply_slash_completion("/sess", 5, "/session ")
check("completion writes the command", line == "/session ", repr(line))
check("completion moves the cursor to the end", pos == len(line), pos)

line, pos = agent.apply_slash_completion("/session u", len("/session u"), "use ")
check("subcommand completion replaces the partial word", line == "/session use ", repr(line))
check("subcommand cursor follows", pos == len(line), pos)

# 光标在行中间时，后面的内容必须保留。
line, pos = agent.apply_slash_completion("/sess tail", len("/sess"), "/session ")
check("completion keeps the tail", line == "/session  tail", repr(line))

# ---------- 7. 帮助文案由表生成 ----------
help_cli = agent.slash_help_lines("cli")
check("cli help lists every command", len(help_cli) == len(cli_names), (len(help_cli), len(cli_names)))
for name in cli_names:
    check(f"cli help mentions /{name}", any(f"/{name}" in row for row in help_cli))

web_html = agent.WEB_HTML
check(
    "web has no help tab",
    'data-tab="help"' not in web_html
    and 'data-panel="help"' not in web_html
    and 'id="help-slash-commands"' not in web_html,
)
check("web no longer loads a help slash table", "fillHelpSlashCommands" not in web_html)
check("web slash commands do not include /help", "help" not in web_names, sorted(web_names))
check("web html has the slash menu", 'id="slash-menu"' in web_html)
check("web html styles the slash menu", ".slash-menu" in web_html)

# print_help 不应该再写死命令清单。
check(
    "print_help is generated from the table",
    "slash_help_lines(\"cli\")" in source,
)

# ---------- 8. 序列化给前端 ----------
payload = [cmd.to_dict() for cmd in agent.slash_commands_for("web")]
check("serialised commands carry names", all(item["name"] for item in payload))
session_spec = next(item for item in payload if item["name"] == "session")
check("serialised tree keeps subcommands", any(node["word"] == "list" for node in session_spec["tree"]))
# repeat 槽是自引用，序列化必须断开，否则 JSON 会炸。
import json as _json

try:
    _json.dumps(payload)
    serialised_ok = True
except Exception as exc:  # noqa: BLE001
    serialised_ok = False
    serialised_error = repr(exc)
check("serialised tree is JSON-safe", serialised_ok, "" if serialised_ok else serialised_error)

# ---------- 9. 「空格 = 看下一级」这条约定 ----------
# 这是用户明确约定的语义：打完一级命令按空格，应该弹出下一级候选，
# 而不是把空格当普通字符吞掉。尾随空格必须在 context 里被识别成
# 「这个词已输完」，否则 /session␣ 会被当成半截词继续过滤。
ctx = agent.parse_slash_context("/session ")
check(
    "trailing space finishes the word",
    ctx is not None and ctx.tokens == ["/session"] and ctx.partial == "",
    (ctx.tokens, ctx.partial) if ctx else None,
)
# 「空格看下一级」只该在斜杠行生效：普通消息里的空格不能有特殊行为。
check("plain message ignores spaces", agent.parse_slash_context("hello world ") is None)
# 行中间按空格不该误判成「输完了一级」。
mid = agent.parse_slash_context("/session x ")
check("space mid-command keeps partial empty", mid is not None and mid.partial == "" and len(mid.tokens) == 2)

# 前端把空格单独识别出来才弹二级。这段行为在 Web 的输入监听里，
# HTML 里找不到等价物就无法回归，所以直接断言那段代码确实存在。
check(
    "web input handler reacts to a typed space",
    'data === " "' in web_html,
    "web input handler has no space branch",
)
check(
    "space branch is limited to slash lines",
    'currentLine.startsWith("/")' in web_html,
    "space branch does not check for a slash line",
)

# ---------- 10. 浮层定位用 offsetParent 坐标系 ----------
# 曾经写成 window.innerHeight - boxRect.top，把视口坐标和绝对定位混用，
# 页面滚动后浮层会跑偏。这里固定住「必须换算到 offsetParent」这一点。
check(
    "menu positions against offsetParent",
    "offsetParent" in web_html and "anchorRect.bottom" in web_html,
    "menu geometry does not use offsetParent",
)
check(
    "menu no longer uses viewport height",
    "window.innerHeight - boxRect.top" not in web_html,
    "menu still mixes viewport and offset coordinates",
)

# ---------- 11. CLI 补全回调的位置解析 ----------
# readline 传进来的 text 按分隔符切过，不能拿去算前缀：分隔符含空格时
# ``/session `` 之后 text 是空串，不含空格时 text 是整段 "/session "，
# 两种都会让二级补全失效（后者表现为按 Tab 只响铃）。回调必须自己从
# get_line_buffer 解析位置。这里用一个假的 readline 复现那两种情况。
class _FakeReadline:
    __doc__ = ""

    def __init__(self, line):
        self._line = line

    def get_line_buffer(self):
        return self._line

    def get_endidx(self):
        return len(self._line)

    def get_begidx(self):
        # 分隔符含空格时 readline 认为当前词为空，begidx 就是行尾。
        return len(self._line)


_orig_readline = agent.readline
try:
    agent._COMPLETER_WORKSPACE = agent.Workspace(tempfile.mkdtemp(prefix="comp-"))

    def _callback(line, wanted):
        agent.readline = _FakeReadline(line)
        agent._COMPLETER_CACHE.clear()
        got = []
        for state in range(30):
            item = agent._slash_completer_cached("", state)
            if item is None:
                break
            got.append(item)
        agent.readline = _orig_readline
        return got == wanted, got

    ok, got = _callback("/session ", ["list ", "new ", "use ", "info ", "rename ",
                                      "export ", "delete ", "pin ", "unpin ", "archive ",
                                      "unarchive ", "trash ", "restore ", "prune "])
    check("cli completes level 2 after a space", ok, got)
    ok, got = _callback("/session tr", ["trash "])
    check("cli completes level 2 with a prefix", ok, got)
    ok, got = _callback("/plan ", ["on ", "off ", "show ", "approve ", "reject ", "answer ", "history ", "rollback "])
    check("cli completes choices", ok, got)
    ok, got = _callback("hello", [])
    check("cli ignores plain messages", ok, got)
finally:
    agent.readline = _orig_readline
    agent._COMPLETER_CACHE.clear()

# 分隔符必须把空格算进去：readline 靠它决定替换哪个词。
check(
    "cli completer keeps space as a delimiter",
    'set_completer_delims(" \\t\\n")' in source,
    "completer_delims no longer includes spaces",
)

# ---------- 12. 一级命令可以单独提交 ----------
# Web 端曾经有个问题：浮层一打开就把 Enter 当成「选中候选」，导致
# /session 这种本身就能用的命令永远被补成 /session list。判断依据是
# 「这一行是不是一条完整命令」+「用户有没有动过方向键」。
complete_cases = [
    ("/session", True),
    ("/model", True),
    ("/plan", True),
    ("/goal", True),
    ("/help", True),
    ("/session ", False),      # 接了空格 = 想填参数
    ("/session list", False),  # 已经有参数
    ("/session l", False),     # 参数打到一半
    ("/", False),              # 只有斜杠
    ("/zzz", False),           # 不存在的命令
    ("hello", False),          # 普通消息
    ("/session\nmore", False), # 多行是普通消息
]
for line, want in complete_cases:
    got = agent.slash_is_complete(line, len(line))
    check(f"complete({line!r}) == {want}", got == want, got)

# 层级：光标所在的那个词排第几，命令名算第 1 个。
level_cases = [
    ("/", 1),
    ("/session", 1),
    ("/session ", 1),
    ("/session l", 2),
    ("/session list", 2),
    ("/session list ", 2),
    ("/session trash ", 2),
    ("hello", 0),
]
for line, want in level_cases:
    got = agent.slash_level(line, len(line))
    check(f"level({line!r}) == {want}", got == want, got)

# 前端必须真的用这两个字段决定 Enter，否则上面的判断形同虚设。
check("web sends complete flag to the frontend", '"complete": slash_is_complete(' in source)
check("web sends level to the frontend", '"level": slash_level(' in source)
check("frontend honours complete before accepting", "slashState.complete" in web_html)
check("frontend tracks whether the user navigated", "slashState.navigated" in web_html)
# Enter 分支必须同时看「是否完整」和「是否动过方向键」，缺一不可：
# 只看完整会让方向键失效，只看方向键又会把一级命令劫持成补全。
check(
    "enter decision uses both flags",
    "slashState.complete && !slashState.navigated" in web_html,
    "enter branch does not combine complete and navigated",
)
# 补完之后不能自动弹下一级：否则刚补出的一级命令（/sess → /session ）会
# 立刻挂着二级候选，用户接着按 Enter 又被当成选中候选，命令发不出去。
check(
    "accept does not reopen the menu",
    "slashSchedule(true)" not in web_html,
    "accept still refreshes candidates right after completing",
)

# ---------- 13. 提示符只把 ANSI 转义标成零宽 ----------
# readline 认为 \001...\002 之间的内容不占列。曾经把整段彩色提示符都包进去，
# 连提示符文字本身也被算成 0 宽，于是光标位置算错：回车后提示符在同一行
# 重复、退格删错字符。这里用一个带可见文本的提示符验证标记只包转义。
_orig_readline = agent.readline
_orig_stdin = agent.sys.stdin
try:
    class _TtyStdin:
        def isatty(self):
            return True

    agent.sys.stdin = _TtyStdin()
    agent.readline = object()  # 只要不是 None，走到 tty 分支即可
    if agent.supports_color():
        prompt = agent._input_prompt("you> ", agent.CYAN)
        # 可见文本必须在标记外面，否则 readline 会把它算成 0 宽。
        visible = prompt.replace("\001" + agent.CYAN + "\002", "").replace("\001" + agent.RESET + "\002", "")
        check("prompt keeps text outside zero-width markers", "you> " in visible, repr(prompt))
        check(
            "prompt wraps escapes only",
            prompt.count("\001") == 2 and prompt.count("\002") == 2,
            repr(prompt),
        )
        check(
            "prompt display width is correct",
            # readline 认得 \001\002，但 _display_width 会把这两个标记字符
            # 也算成 1 格，所以先剥掉标记再比宽度。
            agent._display_width(prompt.replace("\001", "").replace("\002", "")) == len("you> "),
            (agent._display_width(prompt.replace("\001", "").replace("\002", "")), len("you> ")),
        )
    else:
        # NO_COLOR 环境下不产生标记，断言退化为无标记。
        prompt = agent._input_prompt("you> ", agent.CYAN)
        check("prompt has no markers without color", "\001" not in prompt, repr(prompt))
finally:
    agent.readline = _orig_readline
    agent.sys.stdin = _orig_stdin

# ---------- 14. 斜杠指令输出在 Web 端的样式 ----------
# 斜杠指令的输出以前是 12px 淡灰、无边框、无内边距，还带负上边距，
# 和上下对话糊成一片。现在它是一张独立卡片：浅底 + 边框 + 圆角 + 等宽字体
# （多列输出靠等宽才对齐）。这里固定住这几个关键属性，防止被改回裸文本。
import re as _re

tool_rule = _re.search(r"\.tool\s*\{([^}]*)\}", agent.WEB_HTML)
check("slash output has a style rule", tool_rule is not None)
if tool_rule:
    body = tool_rule.group(1)
    for prop, why in [
        ("background:", "no background, blends into the conversation"),
        ("border:", "no border, no visual boundary"),
        ("border-left:", "no accent bar"),
        ("border-radius:", "no rounded corners"),
        ("padding:", "no padding"),
        ("font-family:", "not monospace, columns will not line up"),
    ]:
        check(f".tool sets {prop.rstrip(':')}", prop in body, why)
    check(
        ".tool no longer pulls itself upwards",
        "margin: -6px" not in body,
        "negative top margin is back",
    )
    check(
        ".tool uses body text colour, not dim grey",
        "color: var(--text-body)" in body,
        "output is dim grey again",
    )
    check(
        ".tool is a flat block with no scroll container",
        "overflow: visible" in body,
        "output scrolls instead of flowing",
    )
    # 只看声明本身，注释里提到这些属性名不算。overflow-x: auto 会连带把
    # overflow-y 算成 auto，单行输出也可能冒出纵向滚动条。
    declarations = _re.sub(r"/\*[\s\S]*?\*/", "", body)
    check(
        ".tool does not set overflow per axis",
        "overflow-x:" not in declarations and "overflow-y:" not in declarations,
        "per-axis overflow reintroduces a scrollbar",
    )
    check(
        ".tool wraps long lines instead of clipping",
        "white-space: pre-wrap" in body and "word-break: break-word" in body,
        "long output would be clipped",
    )

# 每条斜杠指令都要先回显命令本身，否则几段输出连在一起分不清来源。
check(
    "slash commands are echoed as a user message",
    'if (!auto && text.startsWith("/"))' in agent.WEB_HTML
    and "addUserMessage(text, [])" in agent.WEB_HTML,
    "slash command echo is missing",
)
# 回显只能加一次：真正的对话由后面的 addUserMessage 负责，不能重复。
check(
    "echo happens before the slash dispatch",
    agent.WEB_HTML.index('text.startsWith("/"))')
    < agent.WEB_HTML.index('text.match(/^\\/stream'),
    "echo is not at the top of send()",
)

# ---------- 14. /model list 与 /model list all 的语义 ----------
# 两端的映射必须一致（用户明确要求过）：
#   /model list      列出已保存的连接
#   /model list all  列出网关可用模型（带编号）
# 历史上 Web 端把两者都指向 /api/connections，CLI 端则相反，
# 于是同一个命令在两个端给出完全不同的东西。
import re as _re2

web_model = _re2.search(r"async function handleModelCommand[\s\S]*?\n}\n", agent.WEB_HTML)
check("web has a model command handler", web_model is not None, "handleModelCommand not found")
if web_model:
    body = web_model.group(0)
    # 分支顺序：先判 "list" 且不是 "list all"，走连接表；再判 "list all"，走网关模型。
    conn_branch = body.find('head === "list" && tail !== "all"')
    models_branch = body.find('head === "list" && tail === "all"')
    check("web handles bare 'list' first", conn_branch >= 0, "no bare-list branch")
    check("web handles 'list all' separately", models_branch >= 0, "no list-all branch")
    check(
        "bare list comes before list all",
        conn_branch >= 0 and models_branch >= 0 and conn_branch < models_branch,
        (conn_branch, models_branch),
    )
    conn_part = body[conn_branch:models_branch] if conn_branch >= 0 and models_branch > conn_branch else ""
    models_part = body[models_branch:] if models_branch >= 0 else ""
    check(
        "bare list queries saved connections",
        "/api/connections" in conn_part,
        "bare list does not read connections",
    )
    check(
        "list all queries gateway models",
        "/api/models" in models_part,
        "list all does not read gateway models",
    )

# CLI 端同样要求：'list all' 走 client.list_models()，'list' 走 config connections。
cli_model = source[source.index('if argument.lower() == "list" or argument.isdigit():'):]
check(
    "cli list all reads gateway models",
    "client.list_models()" in source.split('in ("all", "list all")')[1][:1200],
    "cli list all does not call list_models",
)
check(
    "cli bare list reads saved connections",
    'config.get("connections")' in cli_model[:1200],
    "cli bare list does not read connections",
)

# 文档与命令表必须跟着改，否则用户按旧的帮助操作会得到意外结果。
check(
    "cli help documents /model list",
    "/model list                   列出已保存的连接" in source,
    "cli help missing the new /model list meaning",
)
check(
    "web no longer has a static help table",
    "<tr><td>/model list</td><td>列出已保存的连接</td></tr>" not in agent.WEB_HTML,
    "web still contains the removed help table",
)
model_cmd = agent.SLASH_BY_NAME["model"]
list_node = next(n for n in model_cmd.children if n.word == "list")
check(
    "completion describes list as connections",
    "连接" in list_node.summary,
    list_node.summary,
)
check(
    "completion describes list all as gateway models",
    "网关" in list_node.children[0].summary,
    list_node.children[0].summary,
)

# ---------- 15. Web 端输入历史（↑ / ↓）----------
# 以前 Web 端完全没绑方向键，翻不了之前发过的消息。现在浮层没开时
# ↑/↓ 翻历史，浮层开着时仍然归候选列表。
check(
    "history is keyed in localStorage",
    "benben-input-history" in agent.WEB_HTML,
    "no persistence key",
)
check(
    "history caps its size",
    "INPUT_HISTORY_LIMIT" in agent.WEB_HTML,
    "history can grow without bound",
)
check(
    "sending records history",
    "rememberInput(text)" in agent.WEB_HTML,
    "send does not record history",
)
check(
    "typing leaves history mode",
    "inputHistoryIndex = -1;" in agent.WEB_HTML,
    "history index is never reset",
)
# 连续发同一条只留一条，否则翻历史要先跳过一串重复。
check(
    "history skips consecutive duplicates",
    "inputHistory[inputHistory.length - 1] === value" in agent.WEB_HTML,
    "duplicates are not collapsed",
)
check(
    "arrow keys recall history",
    "inputHistoryStep(" in agent.WEB_HTML,
    "arrow keys are not wired to history",
)
# 顺序很关键：候选浮层的方向键分支必须在历史之前 return，
# 否则浮层开着时按 ↑ 会跳出候选列表去翻历史。
keydown = agent.WEB_HTML[agent.WEB_HTML.index('inputEl.addEventListener("keydown"'):]
menu_arrow = keydown.find("slashMove(-1)")
history_arrow = keydown.find("inputHistoryStep(")
check(
    "menu takes arrows before history",
    menu_arrow >= 0 and history_arrow >= 0 and menu_arrow < history_arrow,
    (menu_arrow, history_arrow),
)
# 多行输入时方向键优先在正文里移动，不能一按就跳历史。
check(
    "history waits for the cursor to reach an edge",
    "atBoundary" in keydown,
    "arrow keys hijack multi-line editing",
)

# ---------- 16. 压缩按钮的档位弹窗 ----------
# 以前点「压缩」直接跑固定的 keep=2，用户没法选。现在弹一个自绘弹窗
# （不用浏览器原生 confirm/prompt），默认仍停在 keep=2，保持原有行为。
check(
    "compact button opens a modal instead of compacting directly",
    "compactEl.onclick = () => openCompactModal();" in agent.WEB_HTML,
    "compact still runs with a hard-coded level",
)
check(
    "compact modal exists in the html",
    'id="compact-modal"' in agent.WEB_HTML and 'id="compact-levels"' in agent.WEB_HTML,
    "compact modal markup is missing",
)
# 必须是自己画的弹窗，不能是原生对话框。全站都不许出现原生的
# confirm/prompt/alert：它们和界面风格完全脱节，也没法显示多行说明。
for native in ["window.confirm(", "window.prompt(", "window.alert("]:
    check(
        f"no native dialog: {native}",
        native not in agent.WEB_HTML,
        f"{native} is still used somewhere",
    )
# 自绘对话框提供 Promise 版确认/输入。
check("confirm helper exists", "function askConfirm(" in agent.WEB_HTML, "askConfirm missing")
check("input helper exists", "function askInput(" in agent.WEB_HTML, "askInput missing")
check(
    "dialog returns a promise",
    "return new Promise((resolve) => {" in agent.WEB_HTML and "promptResolver = resolve" in agent.WEB_HTML,
    "dialog does not resolve asynchronously",
)
check(
    "dialog body keeps line breaks",
    "white-space: pre-wrap" in agent.WEB_HTML
    and "#prompt-body" in agent.WEB_HTML,
    "multi-line warnings would collapse",
)
check(
    "dialog closes on escape",
    'event.key === "Escape" && !promptModalEl.hidden' in agent.WEB_HTML,
    "escape does not close the dialog",
)

# 删除工作区：空工作区直接删，有会话才确认。
del_ws = agent.WEB_HTML[agent.WEB_HTML.index("async function deleteWorkspaceFromGroupMenu"):
                        agent.WEB_HTML.index("async function bulkWorkspaceAction")]
check(
    "empty workspace skips confirmation",
    "if (count > 0) {" in del_ws,
    "confirmation is not conditional on the session count",
)
check(
    "workspace deletion still goes through the dialog when non-empty",
    "askConfirm({" in del_ws,
    "the non-empty path lost its confirmation",
)
check(
    "deletion is awaited before the API call",
    del_ws.index("await askConfirm") < del_ws.index("/api/workspace/delete"),
    "API is called before the user answers",
)
check(
    "compact levels are declared",
    "const COMPACT_LEVELS = [" in agent.WEB_HTML,
    "no level list",
)
check(
    "default level is 2",
    "let compactChoice = 2;" in agent.WEB_HTML and "compactChoice = 2;" in agent.WEB_HTML,
    "default level is not 2",
)
check(
    "opening resets to the default level",
    agent.WEB_HTML.count("compactChoice = 2;") >= 2,
    "reopening keeps the previous choice",
)
check(
    "selected level is passed to compaction",
    "compactContext(keep)" in agent.WEB_HTML and "const keep = compactChoice;" in agent.WEB_HTML,
    "modal choice is not used",
)
# 六个档位覆盖 keep 16/8/5/2/1/0，和自动压缩的档位概念对齐。
for keep in ("16", "8", "5", "2", "1", "0"):
    check(
        f"level keep {keep} offered",
        f'{{ keep: {keep}, name:' in agent.WEB_HTML,
        f"keep {keep} missing",
    )
# 弹窗要能关掉：Esc、遮罩点击、取消按钮。
check(
    "compact modal closes on escape",
    'event.key === "Escape" && !compactModalEl.hidden' in agent.WEB_HTML,
    "escape does not close it",
)
check(
    "compact modal closes on backdrop click",
    "event.target === compactModalEl" in agent.WEB_HTML,
    "backdrop click does not close it",
)

# ---------- 17. 会话多选与批量操作 ----------
# Ctrl/Shift 点选后右键（或工具条）批量归档 / 移回收站 / 永久删除。
check(
    "selection state exists",
    "const chosenSessions = new Set();" in agent.WEB_HTML,
    "no multi-select state",
)
check(
    "shift range selection supported",
    'selectSession(s.uuid, "range")' in agent.WEB_HTML and "selectionAnchor" in agent.WEB_HTML,
    "shift-click range selection missing",
)
check(
    "ctrl click toggles a row",
    'selectSession(s.uuid, "toggle")' in agent.WEB_HTML,
    "ctrl-click toggle missing",
)
check(
    "selected rows get their own class",
    'chosenSessions.has(s.uuid) ? " selected"' in agent.WEB_HTML,
    "selection has no visual state",
)
check(
    "right click opens the bulk menu",
    "showMultiMenu(event)" in agent.WEB_HTML
    and 'id="session-menu-multi"' in agent.WEB_HTML,
    "no bulk context menu",
)
# 右键默认针对单条会话：置顶/归档/改名称/导出/删除都在那张菜单里。
# 只有已经多选时右键才升级成批量菜单。之前这里写成「右键一律批量」，
# 把原来的单条菜单整个弄没了。
check(
    "right click without a selection opens the single menu",
    "if (chosenSessions.size === 0) {\n      openSessionMenu(event, s);" in agent.WEB_HTML,
    "plain right-click no longer opens the per-session menu",
)
check(
    "the single menu still has its actions",
    'id="session-pin"' in agent.WEB_HTML
    and 'id="session-rename"' in agent.WEB_HTML
    and 'id="session-export"' in agent.WEB_HTML
    and 'id="session-destroy"' in agent.WEB_HTML,
    "per-session actions were dropped",
)
check(
    "the two session menus are mutually exclusive",
    "hideMultiMenu();" in agent.WEB_HTML[agent.WEB_HTML.index("function openSessionMenu("):
                                      agent.WEB_HTML.index("function openSessionMenu(") + 400],
    "menus can stack on top of each other",
)
# 批量操作只走右键菜单，侧栏不放常驻工具条：多选时多出一条工具条会把
# 会话列表往下挤，而右键本来就是这类操作的入口。
check(
    "no permanent bulk toolbar in the sidebar",
    'id="session-bulk"' not in agent.WEB_HTML,
    "a bulk toolbar was added back to the sidebar",
)
check(
    "bulk menu shows how many are selected",
    'id="multi-heading"' in agent.WEB_HTML and "已选 " in agent.WEB_HTML,
    "bulk menu does not state the selection size",
)
# 批量走已有的单条接口，不新增后端端点。
run_bulk = agent.WEB_HTML[agent.WEB_HTML.index("async function runBulk("):
                          agent.WEB_HTML.index("function renderSessionRows()")]
check(
    "bulk archive uses the flags endpoint",
    '/api/session/flags' in run_bulk and "archived: true" in run_bulk,
    "bulk archive does not use flags",
)
check(
    "bulk removal uses the delete endpoint",
    '/api/delete' in run_bulk,
    "bulk removal does not use delete",
)
check(
    "bulk delete distinguishes trash from purge",
    '"purge: destroy"' in run_bulk or "purge: destroy" in run_bulk,
    "trash and purge are not distinguished",
)
check(
    "bulk asks for confirmation",
    "await askConfirm({" in run_bulk,
    "bulk runs without confirming",
)
# 后端会拒绝正在跑的会话，所以批量必须逐条容错并汇总失败。
check(
    "bulk keeps going after a failure",
    "const failures = [];" in run_bulk and "failures.push(" in run_bulk,
    "one failure aborts the whole batch",
)
check(
    "bulk reports which sessions failed",
    "failures.join(" in run_bulk,
    "failures are swallowed",
)
check(
    "bulk clears the selection afterwards",
    "chosenSessions.clear();" in run_bulk,
    "selection survives the batch",
)

# ---------- 18. 输入框背景 ----------
# 输入区必须是白底（默认主题下 --surface 是 #ffffff），而不是原来的灰色
# --surface-2；页面底色是 #f7f7f8，两者靠色差和边框分层。
composer = agent.WEB_HTML[agent.WEB_HTML.index(".composer-box {"):
                          agent.WEB_HTML.index(".composer-box:focus-within")]
check(
    "input box uses the surface colour",
    "background: var(--surface);" in composer,
    "input box is not using --surface",
)
check(
    "input box no longer uses the grey surface",
    "background: var(--surface-2);" not in composer,
    "input box still uses the grey surface",
)
# 每个主题的 --surface 都必须是独立定义好的值，否则白底会用错颜色。
for theme in ["dark", "light", "sand", "ocean", "rose", "forest"]:
    marker = f':root[data-theme="{theme}"] {{'
    check(f"theme {theme} defines its own surface", marker in agent.WEB_HTML)

print()
if failures:
    print(f"{len(failures)} check(s) failed: {failures}")
    sys.exit(1)
print("all slash completion checks passed")
