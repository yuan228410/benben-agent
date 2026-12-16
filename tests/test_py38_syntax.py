"""Python 3.8 兼容性与编译期警告的回归。

首行 docstring 承诺"Python 3.8+，仅标准库"，这个文件守三件事：

1. 源码里有 363 处 `X | None` 和 787 处 `list[str]` 注解，它们能在 3.8 上
   成立全靠 `from __future__ import annotations`。一旦它被删掉、挪到别的位置
   或不再是首个语句，3.8 会在导入时就 TypeError。
2. `typing.NamedTuple` 的字段注解**不受** future import 保护（3.8 的
   `_type_check` 会真正处理它们，只把字符串包成 ForwardRef）。用 3.8 的
   feature_version 解析整份源码，任何 3.9+ 语法会当场失败。
3. 3.12 起普通字符串里的 `\\|` 这类无效转义会报 SyntaxWarning，未来会变成
   SyntaxError。提示词和 `_translate_bre_pattern` 的 docstring 恰好需要写这种
   字面量（教模型 grep 的 BRE 转义），所以编译时必须干净。

`sre_parse` 在 3.11 被废弃、改用 `re._parser`，但 3.8-3.10 只有旧名字，
所以源码里是 try/except 双路径。这里也一并验证垫片和两个函数的实际行为。
"""
import ast
import importlib.util
import sys
import warnings
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "benben-agent.py"
SOURCE = SCRIPT.read_text(encoding="utf-8")

failures = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else f" {detail}"))
    if not cond:
        failures.append(name)


# ---------------------------------------------------------------- 语法层面

try:
    ast.parse(SOURCE, feature_version=(3, 8))
    parsed_38 = True
    parse_detail = ""
except SyntaxError as exc:
    parsed_38 = False
    parse_detail = f"line {exc.lineno}: {exc.msg}"
check("源码能按 Python 3.8 语法解析", parsed_38, parse_detail)

tree = ast.parse(SOURCE)
first_stmt = None
for node in tree.body:
    is_docstring = (
        isinstance(node, ast.Expr)
        and isinstance(node.value, ast.Constant)
        and isinstance(node.value.value, str)
    )
    if is_docstring:
        continue
    first_stmt = node
    break

check(
    "__future__.annotations 是首个真实语句",
    isinstance(first_stmt, ast.ImportFrom)
    and first_stmt.module == "__future__"
    and any(alias.name == "annotations" for alias in first_stmt.names),
    f"首个语句是 {type(first_stmt).__name__} at line {getattr(first_stmt, 'lineno', '?')}",
)

# 3.10+ 的结构化模式匹配，3.8 解析器不认识；这里显式点名，失败时报错更清楚。
newer_syntax = {
    "match 语句 (3.10+)": "Match",
    "except* (3.11+)": "TryStar",
    "type 别名 (3.12+)": "TypeAlias",
}
node_names = {type(node).__name__ for node in ast.walk(tree)}
for label, node_name in newer_syntax.items():
    check(f"未使用 {label}", node_name not in node_names)

# ---------------------------------------------------------------- 编译警告

with warnings.catch_warnings(record=True) as caught:
    warnings.simplefilter("always")
    compile(SOURCE, str(SCRIPT), "exec")

syntax_warnings = [
    f"line {item.lineno}: {item.message}"
    for item in caught
    if issubclass(item.category, SyntaxWarning)
]
check("编译源码不产生 SyntaxWarning", not syntax_warnings, syntax_warnings)

# ---------------------------------------------------------------- 运行时行为

spec = importlib.util.spec_from_file_location("agent_py38", SCRIPT)
agent = importlib.util.module_from_spec(spec)
sys.argv = ["benben-agent.py"]
spec.loader.exec_module(agent)

parser_module = agent._sre_parse
check(
    "正则解析垫片提供 parse/LITERAL",
    hasattr(parser_module, "parse") and hasattr(parser_module, "LITERAL"),
    getattr(parser_module, "__name__", repr(parser_module)),
)

# 提示词里的 BRE 说明必须仍是字面反斜杠+竖线：改成 `\\|` 是为了源码不报警告，
# 模型看到的文本不能变。
backslash_pipe = "\\|"
_search_schema = next(
    item for item in agent.TOOL_SCHEMAS
    if item["function"]["name"] == "search"
)
check(
    "search 描述仍写明 grep 的 a\\|b 写法",
    f"a{backslash_pipe}b" in _search_schema["function"]["description"],
    "search 工具描述里找不到 a\\|b",
)
check(
    "docstring 仍写明 def main\\|def foo",
    f"def main{backslash_pipe}def foo" in (agent._translate_bre_pattern.__doc__ or ""),
)

check(
    "BRE 竖线被翻成 Python 的或运算",
    agent._translate_bre_pattern(f"def main{backslash_pipe}def foo") == "def main|def foo",
    agent._translate_bre_pattern(f"def main{backslash_pipe}def foo"),
)
check(
    "已是 Python 语法的模式保持原样",
    agent._translate_bre_pattern("a|b") == "a|b",
)
# 两个反斜杠表示"转义过的反斜杠"，后面那个竖线是普通字符，不能动。
doubled = "a\\\\|b"
check(
    "转义过的反斜杠不被改写",
    agent._translate_bre_pattern(doubled) == doubled,
    agent._translate_bre_pattern(doubled),
)

check(
    "_required_literal 对纯字面量返回原文",
    agent._required_literal("def main") == "def main",
    agent._required_literal("def main"),
)
check(
    "_required_literal 对过短字面量返回 None",
    agent._required_literal("a.b") is None,
    agent._required_literal("a.b"),
)
check(
    "_required_literal 对非法正则返回 None",
    agent._required_literal("([") is None,
    agent._required_literal("(["),
)

print()
if failures:
    print("FAILURES:", ", ".join(failures))
    raise SystemExit(1)
print("all Python 3.8 compatibility checks passed")
