#!/usr/bin/env python3
"""多会话工作区隔离的测试。

背景：root（以及由它派生的 shell、技能、记忆标注目录）曾经是进程级的。
Web 端同时跑多个会话时，最后切换的那个会赢——在 A 里提问，读到的却是 B
的目录。这些测试盯的是隔离本身：

- 绑定工作区后，工具解析相对路径用的是绑定目录
- 两个工作区交替绑定，各看各的，不会互相污染
- shell 状态（可变对象）不共享，一个会话切 shell 不影响另一个
- 会话的目录一旦定下就不能改（改回去就是新的串台口子）
- 记忆条目里标注的工作区跟着当前会话走

Run: python3 tests/test_session_workspace.py
"""
import importlib.util
import os
import sys
import tempfile

_tmp_home = tempfile.mkdtemp(prefix="session-workspace-test-")
os.environ["HOME"] = _tmp_home

_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
spec = importlib.util.spec_from_file_location(
    "ba", os.path.join(_root, "benben-agent.py")
)
ba = importlib.util.module_from_spec(spec)
sys.modules["ba"] = ba
spec.loader.exec_module(ba)

failures = []  # type: list


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else f" {detail}"))
    if not cond:
        failures.append(name)


def make_workspace(root):
    ws = ba.Workspace(root)
    ws._root_default = os.path.realpath(root)
    return ws


def make_session(uuid="deadbeef"):
    return ba.WebSession(
        uuid,
        {"role": "system", "content": "x"},
        conn_resolver=lambda name: None,
        client_factory=lambda conn: None,
        timeout_applier=lambda client: None,
    )


def test_unbound_falls_back_to_default():
    """没有会话绑定时读到的还是进程默认目录。"""
    tmp = tempfile.mkdtemp(prefix="ws-")
    ws = make_workspace(tmp)
    check("unbound root is default", ws.root == os.path.realpath(tmp), ws.root)


def test_bound_scope_wins():
    """绑定了会话工作区，读到的就是会话的目录。"""
    default = tempfile.mkdtemp(prefix="ws-default-")
    other = tempfile.mkdtemp(prefix="ws-other-")
    ws = make_workspace(default)
    scope = ba.SessionWorkspace(other)

    token = ba._current_workspace.set(scope)
    try:
        bound = ws.root
    finally:
        ba._current_workspace.reset(token)

    check("bound root is session root", bound == os.path.realpath(other), bound)
    check("unbound returns to default", ws.root == os.path.realpath(default), ws.root)


def test_two_scopes_alternate():
    """两个工作区来回切换，谁都不会看到对方的目录。"""
    a = tempfile.mkdtemp(prefix="ws-a-")
    b = tempfile.mkdtemp(prefix="ws-b-")
    ws = make_workspace(a)
    sa, sb = ba.SessionWorkspace(a), ba.SessionWorkspace(b)

    seen = {}
    for label, scope in (("a1", sa), ("b1", sb), ("a2", sa), ("b2", sb)):
        token = ba._current_workspace.set(scope)
        try:
            seen[label] = ws.root
        finally:
            ba._current_workspace.reset(token)

    check("a1 sees a", seen["a1"] == os.path.realpath(a), seen["a1"])
    check("b1 sees b", seen["b1"] == os.path.realpath(b), seen["b1"])
    check("a2 still sees a", seen["a2"] == os.path.realpath(a), seen["a2"])
    check("b2 still sees b", seen["b2"] == os.path.realpath(b), seen["b2"])


def test_tool_reads_relative_path_in_bound_scope():
    """read_file 的相对路径基准跟着会话走，不是进程默认。"""
    a = tempfile.mkdtemp(prefix="ws-a-")
    b = tempfile.mkdtemp(prefix="ws-b-")
    with open(os.path.join(a, "marker.txt"), "w", encoding="utf-8") as handle:
        handle.write("AAA")
    with open(os.path.join(b, "marker.txt"), "w", encoding="utf-8") as handle:
        handle.write("BBB")

    ws = make_workspace(a)
    scope = ba.SessionWorkspace(b)
    token = ba._current_workspace.set(scope)
    try:
        bound_text = ws.read_file("marker.txt")
    finally:
        ba._current_workspace.reset(token)
    plain_text = ws.read_file("marker.txt")

    check("bound read hits session root", "BBB" in bound_text, bound_text[:80])
    check("default read hits default root", "AAA" in plain_text, plain_text[:80])


def test_shell_state_not_shared():
    """ShellState 是可变的，复制出来才不会被另一个会话切掉。"""
    ws = make_workspace(tempfile.mkdtemp(prefix="ws-"))
    first = ba.clone_shell_state(ws.shell_state)
    second = ba.clone_shell_state(ws.shell_state)

    check("distinct objects", first is not second)
    check("distinct available list", first.available is not second.available)
    check(
        "same current shell",
        first.current.path == second.current.path,
        f"{first.current.path} vs {second.current.path}",
    )


def test_session_binding_is_immutable():
    """会话的目录定下之后不能再改。"""
    a = tempfile.mkdtemp(prefix="ws-a-")
    b = tempfile.mkdtemp(prefix="ws-b-")
    session = make_session()

    session.bind_workspace(a)
    check("bound to a", session.workspace_root() == os.path.realpath(a))

    blocked = False
    try:
        session.bind_workspace(b)
    except ba.SessionError:
        blocked = True
    check("rebinding to b rejected", blocked)
    check("still bound to a", session.workspace_root() == os.path.realpath(a))

    # 同一个目录再绑一次是幂等的（ensure_loaded 与 /api/new 都可能走到）。
    session.bind_workspace(a)
    check("rebinding same root is fine", session.workspace_root() == os.path.realpath(a))


def test_memory_workspace_follows_scope():
    """记忆条目里标注的工作区跟着当前会话走。"""
    a = tempfile.mkdtemp(prefix="ws-a-")
    b = tempfile.mkdtemp(prefix="ws-b-")
    memory = ba.MemoryService.__new__(ba.MemoryService)
    memory._workspace_default = os.path.realpath(a)

    scope = ba.SessionWorkspace(b)
    token = ba._current_workspace.set(scope)
    try:
        inside = memory.workspace
    finally:
        ba._current_workspace.reset(token)

    check("inside scope sees session root", inside == os.path.realpath(b), inside)
    check("outside sees default", memory.workspace == os.path.realpath(a), memory.workspace)


def test_system_prompt_describes_the_session_root():
    """系统提示里写的工作目录是本会话的，不是进程默认。"""
    a = tempfile.mkdtemp(prefix="ws-a-")
    b = tempfile.mkdtemp(prefix="ws-b-")
    session = make_session("feedface")
    session.bind_workspace(b)

    prompt = ba.build_system_prompt(
        session.workspace.root,
        session.workspace.skills,
        session.workspace.shell_state,
        "interactive",
    )
    check("prompt names session root", os.path.realpath(b) in prompt, prompt[:200])
    check("prompt omits default root", os.path.realpath(a) not in prompt)


def test_background_jobs_are_per_conversation():
    """一个会话看不到、也停不掉另一个会话的后台任务。"""
    manager = ba.BackgroundJobManager()
    job = manager.start(
        [sys.executable, "-c", "import time; time.sleep(30)"],
        tempfile.mkdtemp(prefix="job-"),
        "sleep 30",
        "python3",
        owner="conv-a",
    )
    try:
        check("owner is recorded", job.owner == "conv-a", job.owner)

        own = manager.summary("conv-a")
        check("owner sees its job", job.id in own, own)

        other = manager.summary("conv-b")
        check("other conversation sees nothing", job.id not in other, other)

        blocked = False
        try:
            manager.get(job.id, "conv-b")
        except ba.ToolError as exc:
            # 报错只会回显调用方自己传进来的那个 id，"known" 里不能有
            # 别人的任务——否则等于告诉它另一个会话在跑什么。
            blocked = "known: none" in str(exc)
        check("other conversation cannot reach the job", blocked)

        stopped = False
        try:
            manager.stop(job.id, "conv-b")
        except ba.ToolError:
            stopped = True
        check("other conversation cannot stop the job", stopped)
        check("job still running", job.running())

        manager.stop(job.id, "conv-a")
        check("owner can stop the job", not job.running())
    finally:
        manager.stop_all()


def test_session_identity_survives_uuid_change():
    """归属用的标识不能跟着 uuid 变：首轮落盘会换掉 uuid。"""
    session = make_session("placeholder1")
    before = session.identity
    session.uuid = "0a1b2c3d"
    check("identity is stable across uuid change", session.identity == before)
    check(
        "identity is not the uuid",
        before != "placeholder1" and before != "0a1b2c3d",
        before,
    )


def test_session_picks_up_skills_from_its_own_directory():
    """会话在哪个目录，就看那个目录的技能。"""
    default = tempfile.mkdtemp(prefix="ws-default-")
    other = tempfile.mkdtemp(prefix="ws-other-")

    def add_skill(root, name):
        folder = os.path.join(root, ".agents", "skills", name)
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, "SKILL.md"), "w", encoding="utf-8") as handle:
            handle.write(
                "---\nname: {0}\ndescription: {0} skill\n---\n\nbody\n".format(name)
            )

    add_skill(default, "default-only")
    add_skill(other, "other-only")

    ws = make_workspace(default)
    ws.skills_enabled = True
    ws._skills_default = ba.discover_skills(default)

    session = make_session("skilltest")
    session._default_workspace = ws
    session.bind_workspace(other)

    names = set(session.workspace.skills)
    check("session sees its own directory's skill", "other-only" in names, names)
    check(
        "session does not inherit the default directory's skill",
        "default-only" not in names,
        names,
    )


def test_missing_directory_is_reported():
    """会话的目录被删掉时要能看出来，别让工具静静失败。"""
    folder = tempfile.mkdtemp(prefix="gone-")
    session = make_session("gonetest")
    session.bind_workspace(folder)

    check("directory present -> not missing", session.workspace_missing() is False)
    os.rmdir(folder)
    check("directory removed -> missing", session.workspace_missing() is True)
    # 路径仍记着：用户可能把项目挪回来，会话不该丢掉它属于哪。
    check(
        "recorded root survives the directory being gone",
        session.workspace_root() == os.path.realpath(folder),
        session.workspace_root(),
    )
    # 还没绑定目录的会话不算缺失。
    check("unbound session is not missing", make_session("fresh").workspace_missing() is False)


def main():
    for name, func in sorted(globals().items()):
        if name.startswith("test_") and callable(func):
            print(f"\n-- {name}")
            func()
    print()
    if failures:
        print("FAILED:", ", ".join(failures))
        return 1
    print("all session-workspace checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
