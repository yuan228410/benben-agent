"""工具在真实会话里暴露出来的几类失败，不能悄悄回来。

数据来自 ~/.benben-agent/sessions 里 027 那轮（5 个用户回合、304 次工具
调用），几个反复出现的模式：

1. `search`/`glob` 的 `path` 传文件名会被直接拒（"not a directory"），而
   这恰恰是想只搜一个文件时的自然写法。
2. `search` 收 Python 正则，模型却写 grep 的 `a\\|b`，于是静默返回
   "(no matches)"，模型会以为代码不存在——比报错更糟。
3. 86% 的 `run_command` 以 `cd <workspace> &&` 开头，纯属浪费 token。
4. `edit_file` 只回一句 "old_string not found"，模型只能重读文件盲试。
"""
import importlib.util
import os
import sys
import tempfile
import time
from pathlib import Path

AGENT_SCRIPT = Path(__file__).resolve().parents[1] / "benben-agent.py"
spec = importlib.util.spec_from_file_location("agent_tool_ergonomics", AGENT_SCRIPT)
agent = importlib.util.module_from_spec(spec)
sys.argv = ["benben-agent.py"]
spec.loader.exec_module(agent)

failures = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else f" {detail}"))
    if not cond:
        failures.append(name)


root = tempfile.mkdtemp(prefix="tool-ergonomics-")
workspace = agent.Workspace(root)

one = os.path.join(root, "one.py")
Path(one).write_text("def alpha():\n    return 1\n\ndef beta():\n    return 2\n",
                     encoding="utf-8")
Path(root, "other.py").write_text("def gamma():\n    return 3\n", encoding="utf-8")
Path(root, "notes.md").write_text("# Title\n", encoding="utf-8")

# ---------- 1. search / glob 接受单个文件 ----------
result = workspace.search(pattern="def al", path="one.py")
check("search: single file is accepted", "one.py:1:" in result, result)
check("search: single file does not leak other files", "gamma" not in result, result)

result = workspace.search(pattern="def ", path="one.py", output="lines")
check("search: lines mode on a single file", result.strip() == "one.py:1\none.py:4", result)

result = workspace.search(pattern="def ", path="notes.md")
check("search: file without matches says so", "(no matches)" in result, result)

result = workspace.glob(pattern="one.py", path="one.py")
check("glob: single file matches itself", "one.py" in result, result)

result = workspace.glob(pattern="*.md", path="one.py")
check("glob: single file that does not match says so", "(no matches)" in result, result)

try:
    workspace.search(pattern="x", path="does-not-exist")
    check("search: missing path still errors", False, "no error")
except agent.ToolError as exc:
    check("search: missing path error names the tool", "search" in str(exc), str(exc))

# ---------- 2. grep 方言不再静默漏搜 ----------
translated = agent._translate_bre_pattern
check("bre: a\\|b becomes a|b", translated(r"a\|b") == "a|b")
check("bre: a\\+b becomes a+b", translated(r"a\+b") == "a+b")
check("bre: plain regex untouched", translated("a|b") == "a|b")
check("bre: escape of a backslash is preserved", translated(r"\\|") == r"\\|")
check("bre: \\d+ is left alone", translated(r"\d+") == r"\d+")

result = workspace.search(pattern=r"def alpha\|def beta", path="one.py")
check("search: grep alternation now matches", "alpha" in result and "beta" in result, result)
check("search: grep alternation is called out", "[note]" in result, result)

result = workspace.search(pattern=r"zzznope\|qqq", path="one.py")
check("search: translated miss still reports no matches", "(no matches)" in result, result)
check("search: translated miss keeps the note", "[note]" in result, result)

result = workspace.search(pattern="def zzznope", path="one.py")
check("search: plain miss has no note", "[note]" not in result and "(no matches)" in result, result)

# ---------- 3. 冗余 cd 前缀 ----------
strip = agent._strip_workspace_cd
check("cd: exact workspace prefix dropped", strip(f"cd {root} && echo hi", root) == "echo hi")
check("cd: quoted path dropped", strip(f"cd '{root}' && echo hi", root) == "echo hi")
check("cd: no spaces around && dropped", strip(f"cd {root}&&echo hi", root) == "echo hi")
check("cd: other directory is preserved", strip("cd /tmp && echo hi", root) == "cd /tmp && echo hi")
check("cd: subdirectory is preserved", strip(f"cd {root}/sub && echo hi", root) == f"cd {root}/sub && echo hi")
check("cd: command without cd untouched", strip("echo hi", root) == "echo hi")
check("cd: trailing empty command keeps the original", strip(f"cd {root} && ", root) == f"cd {root} && ")
check("cd: semicolon form is not touched", strip(f"cd {root}; echo hi", root) == f"cd {root}; echo hi")
# Windows shells are case-insensitive, so `CD` has to be recognized too.
check("cd: uppercase CD is dropped", strip(f"CD {root} && echo hi", root) == "echo hi")
check("cd: mixed case Cd is dropped", strip(f"Cd {root} && echo hi", root) == "echo hi")
check("cd: leading whitespace is tolerated", strip(f"  cd {root} && echo hi", root) == "echo hi")
check("cd: trailing slash still matches", strip(f"cd {root}/ && echo hi", root) == "echo hi")
check("cd: parent directory preserved", strip("cd .. && echo hi", root) == "cd .. && echo hi")
check("cd: ~ preserved (not expanded here)", strip("cd ~ && echo hi", root) == "cd ~ && echo hi")
check("cd: shell variable preserved", strip("cd $HOME && echo hi", root) == "cd $HOME && echo hi")
check("cd: cd - preserved", strip("cd - && echo hi", root) == "cd - && echo hi")
check("cd: cda is not cd", strip("cda /x && echo hi", root) == "cda /x && echo hi")
check("cd: only a leading cd counts", strip("echo cd /x && e", root) == "echo cd /x && e")
check("cd: second cd left alone", strip(f"cd {root} && cd /tmp && pwd", root) == "cd /tmp && pwd")

executed = workspace.run_command(f"cd {root} && echo workspace-cd-ok", timeout_seconds=30)
check("cd: stripped command still runs", "workspace-cd-ok" in executed, executed)
check("cd: stripping is reported", "dropped a redundant" in executed, executed)

other = workspace.run_command("cd /tmp && pwd", timeout_seconds=30)
check("cd: a real cd is not reported as stripped", "dropped a redundant" not in other, other)

# ---------- 4. edit_file 失败时给出线索 ----------
try:
    workspace.edit_file(one, "def gama():\n    return 3", "x")
    check("edit: missing snippet raises", False, "no error")
except agent.ToolError as exc:
    message = str(exc)
    check("edit: missing snippet names candidate lines", "closest lines" in message, message)
    check("edit: candidate includes the near match", "def alpha" in message or "def beta" in message, message)

try:
    workspace.edit_file(one, "zzzzzzzzzzzzzzzz", "x")
    check("edit: unrelated snippet raises", False, "no error")
except agent.ToolError as exc:
    check("edit: unrelated snippet has no bogus hint", "closest lines" not in str(exc), str(exc))

try:
    workspace.edit_file(one, "return", "yield")
    check("edit: ambiguous snippet raises", False, "no error")
except agent.ToolError as exc:
    message = str(exc)
    check("edit: ambiguous snippet lists line numbers", "around line" in message, message)
    check("edit: ambiguous snippet keeps the count", "2 times" in message, message)

# 大文件不能让一次失败的 edit 变成秒级卡顿（SequenceMatcher 逐行跑要 1.5-2.3s）
large = os.path.join(root, "large.py")
Path(large).write_text(
    "".join(f"def func_{i}():\n    return {i}\n" for i in range(10000)),
    encoding="utf-8",
)
started = time.monotonic()
try:
    workspace.edit_file(large, "def func_5000():\n    return 9999", "x")
except agent.ToolError as exc:
    hint = str(exc)
elapsed = time.monotonic() - started
check("edit: large file hint finds the near line", "closest lines" in hint, hint)
check("edit: large file hint stays fast", elapsed < 1.0, f"{elapsed:.3f}s")

# 正常编辑不受影响
ok = workspace.edit_file(one, "def beta():\n    return 2", "def beta():\n    return 22")
check("edit: normal edit still works", "1 replacement" in ok, ok)

# ---------- 5. 提示词把专用工具放在前面 ----------
prompt = agent.build_system_prompt(root, {}, workspace.shell_state, "web")
check(
    "prompt: read tools are preferred over grep",
    "Prefer dedicated tools" in prompt,
)

schema = {
    tool["function"]["name"]: tool["function"]
    for tool in agent.tool_schemas(workspace)
}
check(
    "schema: search says a file path is allowed",
    "single file" in schema["search"]["description"]
    and "File or directory" in schema["search"]["parameters"]["properties"]["path"]["description"],
    schema["search"]["parameters"]["properties"]["path"]["description"],
)
check(
    "schema: search warns about the grep dialect",
    "a\\|b" in schema["search"]["description"],
    schema["search"]["description"],
)
check(
    "schema: glob says a file path is allowed",
    "single file" in schema["glob"]["parameters"]["properties"]["path"]["description"],
    schema["glob"]["parameters"]["properties"]["path"]["description"],
)

# ---------- 5. 编辑不用先读文件、不用背版本号 ----------
# 以前：读过之后 shell 改一下别处，edit_file 就报 "conflict: … read again"，
# 模型只好重读整个文件（4000 行一次几万 token）才能继续；行/符号模式还
# 强制要 version（必须先 read_file/read_symbol）。
import shutil  # noqa: E402

W = agent.Workspace(tempfile.mkdtemp(prefix="tool-ease-"), confirm=False)


def write(name, text):
    path = os.path.join(W.root, name)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)
    return path


# 5a. old_string 精确匹配本身就是内容证明：shell 改了别处也不拦
p = write("a.txt", "one\ntwo\nthree\n")
W.read_file("a.txt")
with open(p, "a") as fh:
    fh.write("four\n")
out = W.edit_file("a.txt", old_string="two", new_string="TWO")
check("edit_file: shell edit elsewhere does not force a re-read",
      "1 replacement" in out and open(p).read() == "one\nTWO\nthree\nfour\n", out)

# 5b. shell 改掉了要匹配的那段 → 自然失败（不是 conflict 让你重读）
with open(p, "w") as fh:
    fh.write("one\nTWO-CHANGED\nthree\n")
try:
    W.edit_file("a.txt", old_string="two", new_string="TWO")
    check("edit_file: changed target text fails cleanly", False, "no error")
except agent.ToolError as exc:
    check("edit_file: changed target text fails cleanly",
          "old_string not found" in str(exc), str(exc)[:120])

# 5c. write_file（整文件覆盖）仍然要求最近读过，并告诉怎么廉价刷新
p3 = write("c.txt", "one\ntwo\n")
W.read_file("c.txt")
with open(p3, "a") as fh:
    fh.write("three\n")
try:
    W.write_file("c.txt", "overwrite\n")
    check("write_file: still guarded after external change", False, "no error")
except agent.ToolError as exc:
    text = str(exc)
    check("write_file: still guarded after external change",
          "conflict" in text and "offset=1, limit=1" in text, text[:200])
check("write_file: conflict left the file alone", open(p3).read() == "one\ntwo\nthree\n")

# 5d. 行/符号模式：version 可选，不给就直接改当前文件
p4 = write("d.txt", "a\nb\nc\n")
out = W.edit_file("d.txt", start_line=2, end_line=2, new_string="B")
check("edit_file: line mode works without version", open(p4).read() == "a\nB\nc\n", out)
# 给了旧 version 仍然拦，且消息里带当前 version
stale = agent._edit_version(p4, agent._digest_text(open(p4).read()))
W.edit_file("d.txt", version=stale, start_line=3, end_line=3, new_string="C")
try:
    W.edit_file("d.txt", version=stale, start_line=1, end_line=1, new_string="A")
    check("edit_file: stale version rejected with the current one", False, "no error")
except agent.ToolError as exc:
    check("edit_file: stale version rejected with the current one",
          "stale version" in str(exc) and "current is" in str(exc), str(exc)[:160])

# 5e. symbol 模式：Python 与非 Python 都不用 version；JS 按函数名换整段
p5 = write("m.py", "def f():\n    return 1\n\ndef g():\n    return 2\n")
W.edit_file("m.py", symbol="f", new_string="def f():\n    return 9\n")
check("edit_file: python symbol without version", "return 9" in open(p5).read())
p6 = write("app.js", "function makeRidge(x, z) {\n  return 1;\n}\n\nconst haze = 0;\n")
out = W.edit_file("app.js", symbol="makeRidge", new_string="function makeRidge(x, z) {\n  return 2;\n}\n")
check("edit_file: js symbol without version",
      "return 2;" in open(p6).read() and "const haze = 0;" in open(p6).read(), out)

# 5f. expect_first_line：行号错了拒绝且不写盘
p7 = write("e.txt", "alpha\nbeta\ngamma\n")
try:
    W.edit_file("e.txt", start_line=3, end_line=3, expect_first_line="not-gamma", new_string="X")
    check("edit_file: expect_first_line guards a wrong line number", False, "no error")
except agent.ToolError as exc:
    check("edit_file: expect_first_line guards a wrong line number",
          "nothing was written" in str(exc) and "gamma" in str(exc), str(exc)[:160])
check("edit_file: wrong line number left the file alone", open(p7).read() == "alpha\nbeta\ngamma\n")
W.edit_file("e.txt", start_line=3, end_line=3, expect_first_line="gamma", new_string="G")
check("edit_file: expect_first_line accepts the right line", open(p7).read() == "alpha\nbeta\nG\n")

# 5g. 行尾空白不同也能匹配（唯一命中时）
p8 = write("w.js", "function f() {\n  const a = 1;   \n  return a;\n}\n")
W.edit_file("w.js", old_string="  const a = 1;\n  return a;", new_string="  const a = 2;\n  return a;")
check("edit_file: trailing whitespace difference tolerated",
      "const a = 2;" in open(p8).read(), open(p8).read())
try:
    # old_string 行尾带空格、文件里没有 → 关掉容错就应该匹配不上
    W.edit_file("w.js", old_string="  return a;  ", new_string="  return a + 1;", normalize_ws=False)
    check("edit_file: normalize_ws=false keeps it exact", False, "no error")
except agent.ToolError as exc:
    check("edit_file: normalize_ws=false keeps it exact", "not found" in str(exc), str(exc)[:100])

# 5h. diagnostics 查得到 JS 重复对象键（node --check 不报）
write("dup.js", "const c = {\n  hazeCol: 1,\n  hazeCol: 2,\n};\n")
out = W.diagnostics(["dup.js"], checks=["duplicate_definitions"])
check("diagnostics: duplicate object key reported",
      "duplicate object key hazeCol" in out and "line 2" in out, out)

# 5h2. 三元里的分支名不算重复键（误报比漏报更糟：模型会去改对的代码）
write("tern.js", "const c = {\n  v1: ok ? x : y,\n  v2: ok2 ? x : z,\n};\n")
out = W.diagnostics(["tern.js"], checks=["duplicate_definitions"])
check("diagnostics: ternary branches are not duplicate keys", "duplicate object key" not in out, out)
write("same.js", "const d = { a: 1, a: 2 };\n")
out = W.diagnostics(["same.js"], checks=["duplicate_definitions"])
check("diagnostics: same-line duplicate key reported", "duplicate object key a" in out, out)

# 5i. GLSL 片段着色器：read_symbol / symbol 编辑可用（shader 就是这类文件）
write("shader.frag", "uniform vec2 uRes;\n\nfloat hash(vec2 p) {\n  return 0.5;\n}\n\nvoid main() {\n}\n")
out = W.read_symbol("shader.frag", ["hash"], signatures_only=True)
check("read_symbol: glsl function found", "=== hash" in out, out)
W.edit_file("shader.frag", symbol="hash", new_string="float hash(vec2 p) {\n  return 0.25;\n}\n")
check("edit_file: glsl symbol edit", "0.25" in open(os.path.join(W.root, "shader.frag")).read())

# 5j. 参数解构的 JS 函数：符号范围必须包含函数体（以前只到签名那两行）
write("ridge.js", """function makeRidge({
  z, height = 168, width = 3400,
  seed = 0.4, freq = 0.55, depth = 420,
}) {
  const g = new THREE.Group();
  for (let i = 0; i < 10; i++) {
    g.add(new THREE.Mesh());
  }
  return g;
}

const after = 1;
""")
out = W.read_symbol("ridge.js", ["makeRidge"], signatures_only=True)
check("read_symbol: destructured params keep the whole body", "=== makeRidge [1-10] ===" in out, out)
W.edit_file("ridge.js", symbol="makeRidge", new_string="function makeRidge(opts) {\n  return new THREE.Group();\n}\n")
ridge_after = open(os.path.join(W.root, "ridge.js")).read()
check("edit_file: js symbol with destructured params replaces the whole function",
      "return new THREE.Group();" in ridge_after and "g.add(new THREE.Mesh())" not in ridge_after
      and "const after = 1;" in ridge_after, ridge_after)

# 5k. 单文件 HTML：内联 <script> 里的 JS 也能按符号定位 / 替换
write("page.html", """<!doctype html>
<html><body>
<script type="module">
function buildRidge({ z, height = 10 }) {
  const g = new THREE.Group();
  g.add(new THREE.Mesh());
  return g;
}
const x = buildRidge({ z: 1 });
</script>
</body></html>
""")
out = W.read_symbol("page.html", ["buildRidge"], signatures_only=True)
check("read_symbol: html inline script symbol found", "=== buildRidge [4-8] ===" in out, out)
W.edit_file("page.html", symbol="buildRidge", new_string="function buildRidge(o) {\n  return o;\n}\n")
page_after = open(os.path.join(W.root, "page.html")).read()
check("edit_file: html symbol edit replaces the whole function",
      "return o;" in page_after and "new THREE.Mesh()" not in page_after
      and "<script" in page_after and "</script>" in page_after, page_after)

# 5k2. 外链 / 非 JS 的 script 不当 JS 索引（免得改错模板文案）
write("ext.html", "<html><body>\n<script src=\"app.js\"></script>\n"
      "<script type=\"text/template\">\nfunction ghost() {}\n</script>\n</body></html>\n")
out = W.read_symbol("ext.html", ["ghost"], signatures_only=True)
check("read_symbol: external and template scripts are skipped", "not found" in out, out)

# 5l. TS 内联类型字面量参数（带分号）不能把声明截断在签名那一行
write("typed.ts", "function f(opts: { a: number; b: string }) {\n  const x = 1;\n  return x;\n}\n\n"
      "const g = (o: { k: number; v: number }) => {\n  return o.k;\n};\n")
out = W.read_symbol("typed.ts", ["f", "g"], signatures_only=True)
check("read_symbol: ts inline type literal params keep the body",
      "=== f [1-4] ===" in out and "=== g [6-8] ===" in out, out)

# 6. version 是横切的 fail-fast：old_string 模式也得认（描述一直是这么承诺的）
write("ver.py", "alpha\nbeta\ngamma\n")
ver = W.read_file("ver.py", with_version=True).split("\n")[0].split(": ")[1]
try:
    check("edit_file: old_string + version 不再报 conflicting arguments",
          "edited ver.py" in W.edit_file("ver.py", "beta", "BETA", version=ver))
except agent.ToolError as exc:
    check("edit_file: old_string + version 不再报 conflicting arguments", False, str(exc))
try:
    W.edit_file("ver.py", "BETA", "beta", version=ver)
    check("edit_file: old_string + 过期 version 报 stale", False, "no error")
except agent.ToolError as exc:
    check("edit_file: old_string + 过期 version 报 stale",
          "stale version" in str(exc) and "current is" in str(exc), str(exc))
ver2 = W.read_file("ver.py", with_version=True).split("\n")[0].split(": ")[1]
try:
    check("multi_edit: old_string + version 校验通过",
          "edited ver.py" in W.multi_edit("ver.py", [{"old_string": "BETA", "new_string": "beta3", "version": ver2}]))
except agent.ToolError as exc:
    check("multi_edit: old_string + version 校验通过", False, str(exc))
try:
    W.multi_edit("ver.py", [{"old_string": "beta3", "new_string": "x", "version": ver2}])
    check("multi_edit: old_string + 过期 version 报 stale", False, "no error")
except agent.ToolError as exc:
    check("multi_edit: old_string + 过期 version 报 stale", "stale version" in str(exc), str(exc))

# 7. 多处匹配时的回显：给匹配到的那一行，不要把整篇文本打出来
write("dup.py", "alpha\n重复 token 一次\ngamma\n重复 token 一次\nomega\n")
try:
    W.edit_file("dup.py", "重复 token 一次", "X")
    check("edit: 重复匹配报错", False, "no error")
except agent.ToolError as exc:
    msg = str(exc)
    check("edit: 重复匹配回显的是那一行",
          "line 2: '重复 token 一次'" in msg and "line 4: '重复 token 一次'" in msg, msg)
    check("edit: 重复匹配不再回显整篇文件", "omega" not in msg and "alpha" not in msg, msg)

# 8. diagnostics：默认带 duplicate_definitions；embedded_js 对 .py 不再报噪音
write("diag.py", "def dup():\n    return 1\n\n\ndef dup():\n    return 2\n")
out = W.diagnostics(["diag.py"])
check("diagnostics: 默认就报重复定义", "possible duplicate dup" in out, out)
write("plain.py", "def only():\n    return 1\n")
out = W.diagnostics(["plain.py"], checks=["embedded_js"])
check("diagnostics: .py 上要 embedded_js 不再报噪音", "no inline scripts found" not in out, out)
write("page2.html", "<html><body>hi</body></html>")
out = W.diagnostics(["page2.html"], checks=["embedded_js"])
check("diagnostics: html 无脚本仍给提示", "no inline scripts found" in out, out)

print()
if failures:
    print("FAILURES:", ", ".join(failures))
    raise SystemExit(1)
print("all tool ergonomics checks passed")
