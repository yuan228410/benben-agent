"""检查文档与代码是否一致。

这类不一致反复出现过：README 说 read_file 上限 1000 行而代码是 3000；
工具表写着 35 个工具，去掉后台任务后实际是 31 个；tests/README.md 只列了
38 个测试文件而实际有 51 个。都是改了代码忘改文档。

这里把几个能机械校验的点固定下来：任何一边改了而另一边没跟上，测试就会失败。
"""
from pathlib import Path
import importlib.util
import json
import re
import shutil
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
AGENT = ROOT / "benben-agent.py"
README = ROOT / "README.md"
TESTS_README = ROOT / "tests" / "README.md"
failures = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else f" {detail}"))
    if not cond:
        failures.append(name)


spec = importlib.util.spec_from_file_location("agent_doc_mod", AGENT)
mod = importlib.util.module_from_spec(spec)
sys.argv = ["benben-agent.py"]
spec.loader.exec_module(mod)

readme = README.read_text(encoding="utf-8")

# ---------- 1. 工具表与 tool_schemas 一致 ----------
# 全功能开启：把各子系统的开关都打开，取出全部工具名
ws = mod.Workspace(tempfile.mkdtemp(prefix="doc-check-"))
ws.allow_shell = True
ws.allow_gui = True
ws.skills_enabled = True
ws.allow_skill_scripts = True
ws.skills = {
    "demo": {
        "name": "demo",
        "description": "demo",
        "has_resources": True,
        "has_scripts": True,
    }
}
ws.skill_manager = object()
ws.memory = object()
ws.scheduler = object()
ws.plan_mode = False  # docs enumerate the full execution tool set
ws.ssh_enabled = True
ws.ssh = mod.SshManager({"demo": {
    "host": "example.com", "user": "demo", "port": 22,
    "identity_file": "", "known_hosts": "", "strict_host_key_checking": "yes",
    "proxy_jump": "", "remote_dir": "", "remote_shell": "posix",
    "read_only": False, "timeout": 60, "password_env": "", "password": "",
}})
# GUI tools depend on the host display and helper binaries. Pin the full
# capability set so the documented tool count is deterministic in CI.
mod.gui_capabilities = lambda: {
    "backend": True, "capture": True, "input": True, "windows": True,
    "clipboard": True, "scroll": True, "drag": True, "window_capture": True,
    "region_capture": True, "window_actions": True, "multi_monitor": True,
    "accessibility": True, "ocr": True,
}
ws.bot_store = object()
ws.create_bot_enabled = True
ws.manage_task_profile_enabled = True
# list_shells 只在有不止一种 shell 语法时暴露（Windows 的 pwsh/cmd/git-bash）。
# 全功能场景下固定成两种 kind，跟宿主平台无关，这样总数是确定的。
_posix_shell = mod.ShellInfo('/bin/sh', 'sh', 'posix')
ws.shell_state = mod.ShellState(_posix_shell, [_posix_shell, mod.ShellInfo('pwsh', 'pwsh', 'powershell')])
ws.image_tools = dict(mod.IMAGE_TOOL_SCHEMAS)
all_tools = set()
for planning, plan, goal in (
    (False, None, None),
    (True, {"status": "submitted"}, None),
    (False, {"status": "failed", "approval": {}, "steps": [{"id": "s1"}]}, None),
    (False, None, {"status": "active"}),
):
    ws.plan_mode, ws.plan_result, ws.goal_result = planning, plan, goal
    all_tools.update(schema["function"]["name"] for schema in mod.tool_schemas(ws))

# README 的工具表：以 "| `tool_name` |" 开头的行，且该行剩余部分像描述
tool_table = set()
in_tool_section = False
for line in readme.splitlines():
    if line.startswith("## 内置工具"):
        in_tool_section = True
        continue
    if in_tool_section and line.startswith("## "):
        break
    if not in_tool_section:
        continue
    match = re.match(r"^\|\s*`([a-z][a-z0-9_]*)`\s*\|", line)
    if match:
        tool_table.add(match.group(1))

check("README tool table is non-empty", len(tool_table) > 20, len(tool_table))
missing_in_readme = sorted(all_tools - tool_table)
extra_in_readme = sorted(tool_table - all_tools)
check("every tool is documented", not missing_in_readme, missing_in_readme)
check("no documented tool was removed", not extra_in_readme, extra_in_readme)

# ---------- 2. README 声明的工具总数 ----------
stated = re.search(r"全部功能开启时共 (\d+) 个工具", readme)
check("README states a tool count", stated is not None)
if stated:
    claimed = int(stated.group(1))
    check("stated tool count matches code", claimed == len(all_tools),
          f"README {claimed} vs code {len(all_tools)}")

# ---------- 3. read_file 行数上限 ----------
for value in (str(mod.MAX_FILE_LINES),):
    check(f"README mentions MAX_FILE_LINES={value}",
          value in readme, f"{value} not found in README")
# 旧的错误值不应再出现
check("README no longer claims 1000 lines",
      "单次最多 1000 行" not in readme and "硬上限 1000" not in readme)

# ---------- 4. tests/README.md 覆盖所有测试文件 ----------
actual_tests = {p.stem for p in (ROOT / "tests").glob("test_*.py")}
tests_readme = TESTS_README.read_text(encoding="utf-8")
documented = set(re.findall(r"test_[a-z0-9_]+", tests_readme))
undocumented = sorted(actual_tests - documented)
stale = sorted(t for t in documented - actual_tests if t.startswith("test_"))
check("every test file is listed in tests/README.md", not undocumented, undocumented)
check("tests/README.md has no removed test files", not stale, stale)

# ---------- 5. README 里的 --flag 都真实存在 ----------
import subprocess

try:
    help_text = subprocess.run(
        [sys.executable, str(AGENT), "--help"],
        capture_output=True,
        text=True,
        timeout=30,
    ).stdout
except (OSError, subprocess.SubprocessError) as exc:  # noqa: BLE001
    help_text = ""
    print(f"     could not run --help: {exc!r}")

check("--help produced output", bool(help_text), len(help_text))
if help_text:
    help_flags = set(re.findall(r"(--[a-z][a-z0-9-]+)", help_text))
    readme_flags = set(re.findall(r"`(--[a-z][a-z0-9-]+)", readme))
    # 允许 README 里举的例子（如 wget --spider、自定义 --prompt）
    allowed = {"--prompt", "--tool", "--spider", "--image"}
    ghost_flags = sorted(readme_flags - help_flags - allowed)
    check("README CLI flags all exist", not ghost_flags, ghost_flags)

# ---------- 6. 已移除的功能不应留下名字 ----------
# 后台任务在 v0.31.x 整体移除，v0.33.0 按最小集重新加回来（只有
# start/read/stop，没有 follow 模式和 Web 任务卡片）。这里只检查那次
# 移除后不该复活的部分仍然缺席。
removed = ["job_status", "list_jobs", "job_follow"]
leftovers = [name for name in removed if name in readme]
check("removed background-job tools are gone from README", not leftovers, leftovers)
check("background jobs are documented again",
      "job_output" in readme and "job_cancel" in readme)

# ---------- 7. 模型上下文的查找顺序与覆盖语义 ----------
# 这段文档曾经写错过：只说 config.json 里的 model_info，漏掉 models.json
# 会先命中，读者会以为没写 model_info 就走 fallback。
spec = importlib.util.spec_from_file_location("agent_docs_mod", AGENT)
mod = importlib.util.module_from_spec(spec)
sys.argv = ["benben-agent.py"]
spec.loader.exec_module(mod)

# README 声明的查找步骤要按顺序出现（限定在「查找顺序」那一节内，
# 否则 "fallback" 会在文档别处先命中）
section_start = readme.find("查找顺序")
section_end = readme.find("当前兜底上下文为")
check("README has a model lookup section",
      section_start >= 0 and section_end > section_start,
      f"{section_start}..{section_end}")
section = readme[section_start:section_end] if section_start >= 0 else ""
steps = [
    "provider/model",
    "键名等于模型名",
    "前缀/模型名",
    "fallback",
    "model_info",
]
positions = [section.find(s) for s in steps]
check("README documents the model lookup order in order",
      all(p >= 0 for p in positions) and positions == sorted(positions),
      list(zip(steps, positions)))
check("README explains model_info is a per-field overlay",
      "逐字段覆盖" in readme, "missing 逐字段覆盖")
check("README warns models.json wins over an absent model_info",
      "没有 `model_info` 也不影响" in readme, "missing the models.json note")

# 文档里写的兜底数字必须等于代码里的
readme_fallback = re.search(r"兜底上下文为 \*\*(\d+) tokens\*\*", readme)
check("README states the fallback context", readme_fallback is not None)
if readme_fallback:
    stated = int(readme_fallback.group(1))
    info = mod.ModelRegistry(use_file=False).resolve("custom", "no-such-model")
    check("fallback context in README matches code",
          stated == info.context_window, f"{stated} != {info.context_window}")
    stated_out = re.search(r"最大输出 `(\d+)`", readme)
    if stated_out:
        check("fallback max output in README matches code",
              int(stated_out.group(1)) == info.max_output_tokens,
              f"{stated_out.group(1)} != {info.max_output_tokens}")

# 覆盖语义：model_info 只改给出的字段，其余沿用 models.json
with tempfile.TemporaryDirectory() as tmp:
    models_path = Path(tmp) / "models.json"
    models_path.write_text(json.dumps({
        "version": 1,
        "fallback": {"name": "fallback", "context_window": 111111,
                     "max_output_tokens": 8192},
        "models": {"custom/known-model": {"name": "Known",
                                          "context_window": 222222,
                                          "max_output_tokens": 4096}},
    }), encoding="utf-8")
    registry = mod.ModelRegistry(str(models_path))
    mixed = registry.resolve("custom", "known-model", "", {"max_output_tokens": 999})
    check("model_info overrides only the fields it sets",
          mixed.context_window == 222222 and mixed.max_output_tokens == 999,
          f"ctx={mixed.context_window} out={mixed.max_output_tokens}")

    # models.json 命中时，不传 model_info 也应取到该条目而不是 fallback
    plain = registry.resolve("custom", "known-model", "", None)
    check("models.json entry is used without any model_info",
          plain.context_window == 222222, plain.context_window)

    # 后缀匹配
    suffix = registry.resolve("other", "known-model", "", None)
    check("model name suffix match works",
          suffix.context_window == 222222, suffix.context_window)

    # 都没命中才用 fallback
    miss = registry.resolve("custom", "missing", "", None)
    check("fallback is used only when nothing matches",
          miss.context_window == 111111, miss.context_window)
    shutil.rmtree(tmp, ignore_errors=True)

# ---------- 8. 压缩文档的数值与代码一致 ----------
compact_checks = [
    ("窗口的 1/5，最多 8000 token", mod.COMPACT_OUTPUT_RESERVE == 8000),
    ("85% → 70% → 50% → 35%", mod.COMPACT_SHRINK_STEPS == (0.85, 0.7, 0.5, 0.35)),
    ("默认保留最近 2 个用户回合", mod.COMPACT_DEFAULT_KEEP == 2),
]
for label, ok in compact_checks:
    check(f"compaction README matches code: {label}", ok and label in readme)

# ---------- 9. tests/README.md 承诺的 SKIP 点名必须真的会输出 ----------
# 缺 node/Chrome 的测试自己打一行 "SKIP: ..." 然后 SystemExit(0)，runner 只看
# 退出码的话会报成通过。README 承诺“runner 会点名”，那就得真的点名。
runner_spec = importlib.util.spec_from_file_location(
    "run_all_probe", ROOT / "tests" / "run_all.py"
)
runner = importlib.util.module_from_spec(runner_spec)
runner_spec.loader.exec_module(runner)
check("runner detects a declared SKIP line",
      bool(runner.SKIP_LINE.search("SKIP: 未安装 Chrome")) if hasattr(runner, "SKIP_LINE") else False)
check("runner ignores SKIP inside other identifiers",
      runner.SKIP_LINE.search("SKIP_EXTENSIONS stays filtered") is None)
runner_source = (ROOT / "tests" / "run_all.py").read_text(encoding="utf-8")
check("runner records skipped files",
      "SKIPPED (declared by test output)" in runner_source)
check("tests/README.md promises the SKIP report",
      "runner" in tests_readme and "SKIP" in tests_readme)
check("tests/README.md states the real per-test timeout",
      f"{runner.PER_TEST_TIMEOUT} 秒" in tests_readme,
      f"code says {runner.PER_TEST_TIMEOUT}s")
check("tests/README.md uses the runner's constant name",
      "PER_TEST_TIMEOUT" in tests_readme)
check("runner runs tests in parallel by default",
      hasattr(runner, "jobs") and hasattr(runner, "SERIAL_TESTS")
      and "ThreadPoolExecutor" in runner_source)
# 提交顺序要按实测耗时降序：按文件名排时最慢的那个排在第 134/144 位，
# 等于白等它 30 多秒（144 个文件 85s -> 63s）。
check("runner submits the slowest test files first",
      hasattr(runner, "_submit_order")
      and [p.name for p in runner._submit_order(
          [Path("test_a.py"), Path("test_b.py"), Path("test_c.py")],
          {"test_b.py": 30.0, "test_c.py": 5.0})][0] == "test_b.py")
check("unknown timings fall back to alphabetical order",
      hasattr(runner, "_submit_order")
      and [p.name for p in runner._submit_order(
          [Path("test_a.py"), Path("test_b.py")], {})] == ["test_a.py", "test_b.py"])
check("a broken timing cache is ignored, not fatal",
      hasattr(runner, "_load_time_cache"))
check("tests/README.md explains the slowest-first order",
      "实测耗时降序" in tests_readme)

# ---------- 10. config 默认值表里要有 web 行，且数值与代码对得上 ----------
# web（host/port/token）以前只在「网页入口」那节写，参数表里查不到，想改配置
# 的人找不着。加一行之后钉住：行在、默认端口跟代码一致、token 三态写全。
web_row = next(
    (line for line in readme.splitlines() if line.startswith("| `web` |")), ""
)
check("config table documents the web key", bool(web_row))
check("config table states the default web port",
      str(mod.WEB_PORT) in web_row, web_row[:160])
check("config table explains all three token forms",
      "true" in web_row and "false" in web_row and "固定 token" in web_row,
      web_row[:160])
check("config table marks web settings as next-start",
      "下次启动生效" in web_row, web_row[:160])
# CLI 参数表也要写明可以带固定值
check("cli table documents --web-token[=TOKEN]",
      "--web-token[=TOKEN]" in readme)

print()
if failures:
    print("FAILURES: %s" % ", ".join(failures))
    raise SystemExit(1)
print("all doc consistency checks passed")
