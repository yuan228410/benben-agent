"""跑全部 test_*.py。

默认并行：每个测试文件一个独立子进程、一份独立 HOME，web 测试都用
`--port 0`（没有固定端口），所以互不干扰。138 个文件串行要 5 分钟，8 路
并行 1 分钟内跑完。
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

# 单个测试文件的最长运行时间。标准库里没有任何测试需要真实网络，单独跑
# 都在 60s 内结束；串行批跑时前序测试留下的端口/子进程会让重的 web 测试
# 慢一些，240s 留足余量。超时视为失败并继续跑其它文件，避免一个挂死的
# 测试卡住整轮。
PER_TEST_TIMEOUT = 240

# 缺依赖的测试自己打印一行 "SKIP: ..." 并 SystemExit(0)。只认行首的 SKIP:，
# 免得把输出里提到 SKIP_EXTENSIONS 之类的正常内容当成跳过。
SKIP_LINE = re.compile(r"^SKIP:", re.MULTILINE)

# 并行度默认值。上限 8 是给单核/小机器的余地：再多进程只会互相抢 CPU，
# 有些测试里带亚秒级时序断言，抢得越狠越容易假红。
DEFAULT_JOBS = 8

# 上一次每个测试跑了多少秒。只用于排序（最慢的先提交），丢了不影响正确性：
# 放在系统临时目录而不是仓库里，它本来就是编译产物一样的本地状态。
# 带 uid：多个用户共用一台机器时不会互相覆盖。
_TIME_CACHE = os.path.join(
    tempfile.gettempdir(),
    "benben-test-times-%s.json" % (os.getuid() if hasattr(os, "getuid") else "win"),
)


def _load_time_cache() -> "dict[str, float]":
    try:
        with open(_TIME_CACHE, encoding="utf-8") as handle:
            raw = json.load(handle)
    except (OSError, ValueError):
        return {}
    if not isinstance(raw, dict):
        return {}
    return {
        name: float(value)
        for name, value in raw.items()
        if isinstance(name, str) and isinstance(value, (int, float))
    }


def _save_time_cache(seconds: "dict[str, float]") -> None:
    # 临时文件 + rename：两个 run_all 同时跑时，写囫囵总比写半个好。
    tmp = "%s.%d.tmp" % (_TIME_CACHE, os.getpid())
    try:
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(seconds, handle)
        os.replace(tmp, _TIME_CACHE)
    except OSError:
        try:
            os.unlink(tmp)
        except OSError:
            pass


def _submit_order(tests: list, times: "dict[str, float]") -> list:
    """最慢的先提交。

    按文件名排序提交时，最慢的 test_web_ui_browser.py 排在第 134/144 位，
    轮到它几乎已经是收尾，后面又得再等它 30 多秒。按上一次的实测耗时降序
    提交，144 个文件从 84s 降到 63s（理论下限 50s）。

    没有记录的一律排后面、按字母序——不拿文件大小之类的指标去猜：那只是
    巧合，猜错了排序反而更糟。所以第一次跑（缓存还没生成）仍是旧顺序，
    从第二次起生效。
    """
    return sorted(tests, key=lambda p: (-times.get(p.name, 0.0), p.name))

# 这几个文件断言亚秒级耗时（比如 test_parallel_tools 要求 4x150ms 的并行
# 任务在 0.45s 内完成），别的测试抢 CPU 时会偶发失败，固定串行执行。
SERIAL_TESTS = frozenset({
    "test_parallel_tools.py",
    "test_tool_ergonomics.py",
    "test_tool_fixes.py",
    "test_web_attach.py",
})

_PRINT_LOCK = threading.Lock()


def jobs() -> int:
    """并行度：BENBEN_TEST_JOBS 可覆盖，缺省 min(8, CPU 数)。"""
    raw = os.environ.get("BENBEN_TEST_JOBS", "").strip()
    if raw:
        try:
            return max(1, min(32, int(raw)))
        except ValueError:
            pass
    return max(1, min(DEFAULT_JOBS, os.cpu_count() or 4))


def _env_for(sandbox: str, stem: str) -> "dict[str, str]":
    """每个测试文件一份独立 HOME，避免并行时互相写同一份 config/sessions。"""
    home = os.path.join(sandbox, stem)
    os.makedirs(home, exist_ok=True)
    env = dict(
        os.environ,
        HOME=home,
        BENBEN_CONFIG=os.path.join(home, "config.json"),
        # 开发者 shell / CI secret 里的连接信息会污染断言（个别测试自己
        # pop 过这三个变量，收口到 runner 层统一处理）。
        OPENAI_API_KEY="",
        OPENAI_BASE_URL="",
        OPENAI_MODEL="",
        # 导入 3.6MB 的源文件别往仓库里写 2.7MB 的 __pycache__。
        PYTHONDONTWRITEBYTECODE="1",
    )
    env.pop("BENBEN_WEB_BODY_TIMEOUT", None)  # 别把本机调试用的短超时带进测试
    return env


def _run_one(test: Path, sandbox: str):
    """跑一个测试文件，返回 (name, status, seconds, output)。

    status 是 "ok" / "fail" / "timeout" / "skip"。
    """
    started = time.monotonic()
    try:
        result = subprocess.run(
            [sys.executable, str(test)],
            env=_env_for(sandbox, test.stem),
            timeout=PER_TEST_TIMEOUT,
            capture_output=True,
            text=True,
            errors="replace",
        )
    except subprocess.TimeoutExpired as exc:
        # capture 之后子进程的输出被吃掉；超时时把已产生的部分打出来，
        # 否则只知道“挂住了”却看不到挂在哪一步。
        partial = ""
        for stream, label in ((exc.stdout, "stdout"), (exc.stderr, "stderr")):
            text = (
                stream.decode("utf-8", "replace")
                if isinstance(stream, bytes)
                else (stream or "")
            )
            if text:
                partial += f"--- partial {label} ---\n{text}"
        return test.name, "timeout", time.monotonic() - started, partial

    output = result.stdout or ""
    if result.stderr:
        output += result.stderr
    if result.returncode:
        status = "fail"
    elif SKIP_LINE.search(result.stdout or "") or SKIP_LINE.search(result.stderr or ""):
        status = "skip"
    else:
        status = "ok"
    return test.name, status, time.monotonic() - started, output


def _report(name: str, status: str, seconds: float, output: str) -> None:
    """整块打印，避免并行时几个测试的输出互相交错。"""
    header = f"\n=== {name} === ({seconds:.1f}s)"
    if status == "timeout":
        header += f" TIMEOUT after {PER_TEST_TIMEOUT}s"
    body = output
    with _PRINT_LOCK:
        print(header, flush=True)
        if body:
            print(body, end="" if body.endswith("\n") else "\n", flush=True)


def main() -> int:
    tests = sorted(Path(__file__).parent.glob("test_*.py"))
    if not tests:
        print("no tests found")
        return 1
    # 每个测试一份独立 HOME。agent 把会话、任务日志、技能和备份放在
    # ~/.benben-agent 下，共享一份的话并行时会互相写到对方的 fixture 里。
    sandbox = tempfile.mkdtemp(prefix="benben-tests-")
    times = _load_time_cache()
    parallel = _submit_order([t for t in tests if t.name not in SERIAL_TESTS], times)
    serial = [t for t in tests if t.name in SERIAL_TESTS]
    started = time.monotonic()
    results = []
    workers = jobs()
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for name, status, seconds, output in pool.map(
            lambda t: _run_one(t, sandbox), parallel
        ):
            _report(name, status, seconds, output)
            results.append((name, status, seconds))
    # 时序敏感的那几个等并行池空了再串行跑。
    for test in serial:
        name, status, seconds, output = _run_one(test, sandbox)
        _report(name, status, seconds, output)
        results.append((name, status, seconds))
    total = time.monotonic() - started
    # 下次排序用：新耗时覆盖旧的，没跑到的名字留着（可能是临时改名）。
    _save_time_cache({**times, **{name: seconds for name, _s, seconds in results}})
    results.sort()

    failed = [name for name, status, _ in results if status in ("fail", "timeout")]
    skipped = [name for name, status, _ in results if status == "skip"]
    print()
    if skipped:
        print("SKIPPED (declared by test output):", ", ".join(skipped))
    if failed:
        print("FAILED:", ", ".join(failed))
        print(f"sandbox kept for inspection: {sandbox}")
        return 1
    slowest = sorted(results, key=lambda row: -row[2])[:5]
    print(
        "slowest: "
        + ", ".join(f"{name} {seconds:.1f}s" for name, _status, seconds in slowest)
    )
    shutil.rmtree(sandbox, ignore_errors=True)
    print(f"all {len(tests)} test files passed in {total:.0f}s (jobs={workers})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
