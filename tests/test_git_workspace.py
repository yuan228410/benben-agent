"""工作区 Git 管理：状态解析、路由动作、worktree、破坏性操作与克隆。

全部用真实 git 在临时目录里跑，HOME 指向临时目录，绝不碰用户真实的
`~/.benben-agent`。覆盖三块：

  1. 只读：仓库识别（普通目录 / 仓库根 / 子目录 / worktree 四种形态）、
     `git status` 解析、3 秒缓存与失效；
  2. 读写：init / commit / push / branches / checkout / worktree 增删 /
     stage / discard / 分支删除 / clone，以及参数校验对注入的拒绝；
  3. 路由层：运行中会话 409、破坏性动作缺 confirm 400、`/api/new` 带
     worktree 时的成功与各条失败路径。

Run: python3 tests/test_git_workspace.py
"""
import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]

home = tempfile.mkdtemp(prefix="git-workspace-")
os.environ["HOME"] = home
os.environ["USERPROFILE"] = home
os.environ["BENBEN_CONFIG"] = os.path.join(home, "config.json")
os.environ["BENBEN_HOME"] = home

spec = importlib.util.spec_from_file_location("agent", str(ROOT / "benben-agent.py"))
agent = importlib.util.module_from_spec(spec)
sys.argv = ["benben-agent.py"]
spec.loader.exec_module(agent)

failures = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else f" {detail}"))
    if not cond:
        failures.append(name)


def raises(name, fn, contains=""):
    """fn 必须抛 GitError，且消息里要有 contains。"""
    try:
        fn()
    except agent.GitError as exc:
        text = str(exc)
        check(name, contains in text, f"message={text[:120]}")
        return
    except Exception as exc:  # noqa: BLE001 - 想看到到底抛了什么
        check(name, False, f"unexpected {type(exc).__name__}: {exc}")
        return
    check(name, False, "no error raised")


if not agent._git_bin():
    print("SKIP: 未安装 git")
    sys.exit(0)

base = Path(home)

# ---- 1. 仓库识别与状态解析 ---------------------------------------------
print("== 仓库识别 ==")
plain = base / "plain"
plain.mkdir()
info = agent._git_repo_info(str(plain))
check("plain dir is not a repo", info["is_git"] is False and info["available"], info)

repo = base / "app"
repo.mkdir()
agent._git_init(str(repo))
agent._git_cache_clear()
info = agent._git_repo_info(str(repo))
check("init makes it a repo", info["is_git"] and not info["worktree"], info)
check("repo root reported", os.path.realpath(info["repo_root"]) == os.path.realpath(str(repo)), info)

sub = repo / "sub"
sub.mkdir()
agent._git_cache_clear()
info = agent._git_repo_info(str(sub))
check("subdir belongs to the repo", info["is_git"] and not info["worktree"], info)
check("subdir reports the repo root",
      os.path.realpath(info["repo_root"]) == os.path.realpath(str(repo)), info)

print("== status 解析 ==")
(repo / "a.txt").write_text("one\n")
agent._git_cache_clear()
status = agent._git_status(str(repo))
check("untracked counted", status["untracked"] == 1 and status["files"][0]["path"] == "a.txt", status)
check("branch name known", bool(status["branch"]), status)
check("unborn repo flagged", status["unborn"] is True, status)

agent._git_stage(str(repo), None)
agent._git_cache_clear()
status = agent._git_status(str(repo))
check("staged counted", status["staged"] == 1 and status["untracked"] == 0, status)

# 提交身份写进仓库配置，免得依赖全局配置（CI/新机器上没有）。
agent._git_run(str(repo), ["config", "user.email", "t@example.com"])
agent._git_run(str(repo), ["config", "user.name", "tester"])
commit = agent._git_commit(str(repo), "first")
check("commit returns a hash", bool(commit["commit"]), commit)
agent._git_cache_clear()
status = agent._git_status(str(repo))
check("clean after commit", status["files"] == [] and status["unborn"] is False, status)

(repo / "a.txt").write_text("two\n")
(repo / "b.txt").write_text("new\n")
agent._git_stage(str(repo), ["b.txt"])
agent._git_cache_clear()
status = agent._git_status(str(repo))
check("staged and unstaged counted separately",
      status["staged"] == 1 and status["unstaged"] == 1, status)
check("one file reported twice with both columns",
      any(f["path"] == "a.txt" and f["unstaged"] and not f["staged"] for f in status["files"]), status)

print("== 中文 / 带空格文件名与 detached ==")
# 以前 core.quotepath 默认开：中文名会被转成八进制转义（"\344\270\255..."），
# 和磁盘上的路径对不上；带空格的还会被包一层双引号。解析侧现在两种都还原。
cnrepo = base / "cn"
cnrepo.mkdir()
agent._git_init(str(cnrepo))
agent._git_run(str(cnrepo), ["config", "user.email", "t@example.com"])
agent._git_run(str(cnrepo), ["config", "user.name", "tester"])
(cnrepo / "中文文件.txt").write_text("cn\n")
(cnrepo / "带 空格.txt").write_text("sp\n")
agent._git_stage(str(cnrepo), None)
agent._git_commit(str(cnrepo), "init")
(cnrepo / "中文文件.txt").write_text("changed\n")
(cnrepo / "带 空格.txt").write_text("changed\n")
agent._git_cache_clear()
cn_status = agent._git_status(str(cnrepo))
cn_paths = {f["path"] for f in cn_status["files"]}
check("chinese filename kept as-is", "中文文件.txt" in cn_paths, cn_paths)
check("space filename unquoted", "带 空格.txt" in cn_paths, cn_paths)
check("branch name parsed", bool(cn_status["branch"]) and " " not in cn_status["branch"], cn_status["branch"])
agent._git_run(str(cnrepo), ["checkout", "--quiet", "--detach", "HEAD"])
agent._git_cache_clear()
detached_status = agent._git_status(str(cnrepo))
check("detached detected", detached_status["detached"] is True, detached_status)
check("detached branch is the short sha", len(detached_status["branch"]) >= 7, detached_status["branch"])

print("== 缓存与失效 ==")
agent._git_cache_clear()
calls = {"n": 0}
original_run = agent._git_run


def counted_run(*args, **kwargs):
    calls["n"] += 1
    return original_run(*args, **kwargs)


agent._git_run = counted_run
try:
    agent._git_status(str(repo))
    first = calls["n"]
    for _ in range(4):
        agent._git_status(str(repo))
    check("repeated reads hit the cache", first > 0 and calls["n"] == first,
          f"first={first} after={calls['n']}")
    agent._git_cache_clear(str(repo))
    agent._git_status(str(repo))
    check("cache invalidation re-reads", calls["n"] > first, calls["n"])
finally:
    agent._git_run = original_run

print("== 参数校验 ==")
for bad in ("--upload-pack=x", "", "a b", "-x", "a\nb", "x" * 200):
    raises(f"branch rejected: {bad[:20]!r}", lambda bad=bad: agent._git_validate_branch(str(repo), bad))
check("valid branch accepted",
      agent._git_validate_branch(str(repo), "feature/x-1") == "feature/x-1")
for bad in ("ext::sh -c id", "-oProxyCommand=x", "foo", "relative/path", ""):
    raises(f"url rejected: {bad[:24]!r}", lambda bad=bad: agent._git_validate_url(bad))
check("https url accepted", agent._git_validate_url("https://example.com/r.git"))
check("scp-like url accepted", agent._git_validate_url("git@example.com:g/r.git"))
check("absolute path accepted", agent._git_validate_url(str(base)))
raises("worktree inside repo rejected",
       lambda: agent._git_validate_worktree_path(str(repo / "wt"), str(repo)), "仓库目录里面")
raises("relative worktree path rejected",
       lambda: agent._git_validate_worktree_path("wt", str(repo)), "绝对路径")
raises("non-empty worktree target rejected",
       lambda: agent._git_validate_worktree_path(str(base), str(repo)), "不是空的")

# ---- 2. 远端、推送、分支 ------------------------------------------------
print("== 远端与推送 ==")
remote = base / "remote.git"
subprocess.run(["git", "init", "--bare", "-q", str(remote)], check=True)
agent._git_remote(str(repo), str(remote))
check("origin set", agent._git_remote(str(repo))["url"] == str(remote))
pushed = agent._git_push(str(repo))
check("first push sets upstream", pushed["branch"] and pushed["branch"] != "", pushed)
agent._git_cache_clear()
status = agent._git_status(str(repo))
check("upstream recorded after push", status["upstream"].startswith("origin/"), status)
check("nothing ahead right after push", status["ahead"] == 0, status)

check("checkout -b creates a branch",
      agent._git_checkout(str(repo), "feature/dev", create=True)["branch"] == "feature/dev")
(repo / "c.txt").write_text("c\n")
agent._git_stage(str(repo), None)
agent._git_commit(str(repo), "branch work")
main_branch = next(
    row["name"] for row in agent._git_branches(str(repo))["local"]
    if row["name"] not in ("feature/dev",)
)
agent._git_checkout(str(repo), main_branch)
listing = agent._git_branches(str(repo))
check("both branches listed",
      {"feature/dev", main_branch} <= {row["name"] for row in listing["local"]}, listing)
check("current branch flagged",
      [row["name"] for row in listing["local"] if row["current"]] == [main_branch], listing)

raises("unmerged branch needs -D", lambda: agent._git_branch_delete(str(repo), "feature/dev"))
raises("forced delete needs confirm",
       lambda: agent._git_branch_delete(str(repo), "feature/dev", force=True), "二次确认")
check("forced delete works with confirm",
      agent._git_branch_delete(str(repo), "feature/dev", force=True, confirm=True)["branch"] == "feature/dev")
raises("deleting the current branch refused",
       lambda: agent._git_branch_delete(str(repo), main_branch))

# ---- 3. worktree --------------------------------------------------------
print("== worktree ==")
wt = agent._git_worktree_add(str(repo), "wt/one")
check("worktree lands under WORKTREES_DIR",
      wt["path"].startswith(agent.WORKTREES_DIR + os.sep), wt["path"])
check("worktree default path is two levels",
      Path(wt["path"]).parent.parent == Path(agent.WORKTREES_DIR), wt["path"])
check("worktree branch created", wt["created"] is True, wt)
wt_info = agent._git_repo_info(wt["path"])
check("worktree recognised as a linked worktree", wt_info["worktree"] is True, wt_info)
check("worktree on its own branch", wt_info["branch"] == "wt/one", wt_info)
check("worktree is not registered as its own workspace",
      agent._workspace_key(wt["path"]) not in {item["workspace"] for item in agent.workspace_listings()})
# worktree 里的会话归仓库主工作区那一组（侧栏一个仓库只有一个组）。
agent._register_workspace(str(repo))
row = {"workspace": wt["path"]}
agent._annotate_workspace_group(row, agent._workspace_names_snapshot())
check("worktree session groups under the repo workspace",
      agent._workspace_key(row["workspace_group"]) == agent._workspace_key(str(repo)), row)
check("worktree session carries its branch", row["worktree_branch"] == "wt/one", row)
# 主分支（普通仓库工作区）的会话也要带当前分支：侧栏行上同样有 ⎇ 标记。
main_row = {"workspace": str(repo)}
agent._annotate_workspace_group(main_row, agent._workspace_names_snapshot())
check("main-branch session carries its branch",
      main_row["workspace_branch"] == main_branch and not main_row["worktree_branch"], main_row)
check("main-branch session is not flagged detached",
      main_row["workspace_detached"] is False, main_row)
# 不是 git 仓库的工作区不带分支标记（没开 git 管理就不画标签）。
plain = base / "plain"
plain.mkdir(parents=True, exist_ok=True)
plain_row = {"workspace": str(plain)}
agent._annotate_workspace_group(plain_row, agent._workspace_names_snapshot())
check("non-git workspace carries no branch",
      plain_row["workspace_branch"] == "" and plain_row["worktree_branch"] == "", plain_row)

trees = agent._git_worktree_list(str(repo))["worktrees"]
row = next((t for t in trees if os.path.realpath(t["path"]) == os.path.realpath(wt["path"])), None)
check("worktree listed and marked managed", row and row["managed"] and not row["main"], trees)
raises("same branch twice refused",
       lambda: agent._git_worktree_add(str(repo), "wt/one"), "已经检出")

second = agent._git_worktree_add(str(repo), "wt/two")
check("second worktree gets its own directory", second["path"] != wt["path"], second["path"])
check("same repo shares one slot",
      Path(second["path"]).parent == Path(wt["path"]).parent,
      (wt["path"], second["path"]))
other = base / "x" / "app"
other.mkdir(parents=True)
agent._git_init(str(other))
check("same-named repos get different slots",
      agent._worktree_slot(str(repo)) != agent._worktree_slot(str(other)))

(Path(wt["path"]) / "dirty.txt").write_text("x\n")
raises("dirty worktree refused without force",
       lambda: agent._git_worktree_remove(str(repo), wt["path"]))
raises("forced worktree removal needs confirm",
       lambda: agent._git_worktree_remove(str(repo), wt["path"], force=True), "二次确认")
removed = agent._git_worktree_remove(str(repo), wt["path"], force=True, confirm=True)
check("forced removal works", not os.path.isdir(wt["path"]), removed)
check("removed worktree left the workspace table",
      agent._workspace_key(wt["path"]) not in {item["workspace"] for item in agent.workspace_listings()})
check("empty slot kept while sibling worktree exists",
      os.path.isdir(os.path.dirname(second["path"])), second["path"])
agent._git_worktree_remove(str(repo), second["path"], force=True, confirm=True)
check("empty slot directory cleaned up",
      not os.path.isdir(os.path.dirname(second["path"])), second["path"])

# 新建分支的起点：从指定分支拉出来（不是当前 HEAD）。
agent._git_run(str(repo), ["branch", "base-line"])
base_head = agent._git_run(str(repo), ["rev-parse", "--short", "base-line"], read_only=True)[1].strip()
(Path(repo) / "on-main.txt").write_text("main only\n")
agent._git_stage(str(repo), None)
agent._git_commit(str(repo), "main moves on")
from_base = agent._git_worktree_add(str(repo), "wt/from-base", start="base-line")
from_head = agent._git_worktree_add(str(repo), "wt/from-head")
check("worktree branch starts at the chosen start",
      agent._git_run(str(repo), ["rev-parse", "--short", from_base["branch"]], read_only=True)[1].strip() == base_head,
      (from_base, base_head))
check("worktree branch without start uses HEAD",
      agent._git_run(str(repo), ["rev-parse", "--short", from_head["branch"]], read_only=True)[1].strip()
      != base_head, from_head)
check("branch started from base has no later commit",
      not (Path(from_base["path"]) / "on-main.txt").exists(), from_base["path"])
raises("start with an existing branch is refused",
       lambda: agent._git_worktree_add(str(repo), "base-line", start="base-line"),
       "不需要指定起点")
raises("unknown start is refused",
       lambda: agent._git_worktree_add(str(repo), "wt/nope", start="no-such-branch"), "找不到")
raises("option-looking start is refused",
       lambda: agent._git_worktree_add(str(repo), "wt/nope2", start="--orphan"), "起点不合法")

# 分支正被某个 worktree 检出时：git 既不让删（-D 也不行）也不让切过去。
# 分支列表带上 worktree 字段，界面才能提前给出「先移除 worktree」这条路，
# 而不是让人点「强制删除」再吃同一个错。
listing = agent._git_branches(str(repo))
wt_row = next(row for row in listing["local"] if row["name"] == from_base["branch"])
check("branch list flags the worktree holding it",
      wt_row["worktree"] == from_base["path"], wt_row)
check("free branch carries no worktree",
      next(row for row in listing["local"] if row["name"] == "base-line")["worktree"] == "",
      listing["local"])
raises("deleting a worktree branch explains why",
       lambda: agent._git_branch_delete(str(repo), from_base["branch"], force=True, confirm=True),
       "正在 worktree 里被检出")
raises("checking out a worktree branch explains why",
       lambda: agent._git_checkout(str(repo), from_base["branch"]), "正在 worktree 里被检出")
agent._git_worktree_remove(str(repo), from_base["path"], force=True, confirm=True)
check("branch deletes once its worktree is gone",
      agent._git_branch_delete(str(repo), from_base["branch"], force=True, confirm=True)["branch"]
      == from_base["branch"], from_base)
check("branch list clears the worktree flag afterwards",
      next(row for row in agent._git_branches(str(repo))["local"]
           if row["name"] == "base-line")["worktree"] == "", agent._git_branches(str(repo))["local"])

# ---- 4. stage / discard -------------------------------------------------
print("== stage 与丢弃 ==")
(repo / "loose.txt").write_text("loose\n")
agent._git_stage(str(repo), None)
agent._git_cache_clear()
check("stage all", agent._git_status(str(repo))["staged"] >= 1, agent._git_status(str(repo)))
agent._git_stage(str(repo), None, unstage=True)
agent._git_cache_clear()
check("unstage leaves untracked alone", agent._git_status(str(repo))["untracked"] == 1,
      agent._git_status(str(repo)))
raises("discard needs a target",
       lambda: agent._git_discard(str(repo)), "没有选择")
raises("discard needs confirm",
       lambda: agent._git_discard(str(repo), clean=True), "二次确认")
raises("cleaning untracked needs its own confirm",
       lambda: agent._git_discard(str(repo), clean=True, confirm=True), "单独确认")
result = agent._git_discard(str(repo), staged=True, tracked=True, clean=True,
                            confirm=True, confirm_clean=True)
check("discard reports what it did", set(result["discarded"]) == {"staged", "tracked", "untracked"}, result)
agent._git_cache_clear()
status = agent._git_status(str(repo))
check("working tree clean after discard",
      not status["files"], status["files"])
check("untracked file really gone", not (repo / "loose.txt").exists())

raises("stage rejects absolute paths",
       lambda: agent._git_stage(str(repo), ["/etc/passwd"]), "不合法")
raises("stage rejects parent paths",
       lambda: agent._git_stage(str(repo), ["../x"]), "不合法")

# ---- 5. push --force ----------------------------------------------------
print("== 强制推送 ==")
agent._git_checkout(str(repo), "force/branch", create=True)
(repo / "f.txt").write_text("1\n")
agent._git_stage(str(repo), None)
agent._git_commit(str(repo), "force work")
agent._git_push(str(repo))
(repo / "f.txt").write_text("2\n")
agent._git_stage(str(repo), None)
agent._git_commit(str(repo), "rewrite")
raises("force push needs confirm",
       lambda: agent._git_push(str(repo), force=True), "二次确认")
check("force-with-lease succeeds with confirm",
      agent._git_push(str(repo), force=True, confirm=True)["force"] is True)

# ---- 6. clone -----------------------------------------------------------
print("== 克隆 ==")
target = base / "cloned"
cloned = agent._git_clone(str(repo), str(remote), str(target))
check("clone into a missing dir works", os.path.isdir(os.path.join(str(target), ".git")), cloned)
check("cloned dir registered as a workspace",
      agent._workspace_key(str(target)) in {item["workspace"] for item in agent.workspace_listings()})
raises("clone into a non-empty dir refused",
       lambda: agent._git_clone(str(repo), str(remote), str(target)), "不是空的")
raises("clone rejects helper urls",
       lambda: agent._git_clone(str(repo), "ext::sh -c id", str(base / "bad")), "transport")
empty_dir = base / "empty-target"
empty_dir.mkdir()
check("clone into an empty dir works",
      os.path.isdir(str(empty_dir / ".git")) if agent._git_clone(str(repo), str(remote), str(empty_dir)) else False)

# ---- 7. 路由层 ---------------------------------------------------------
print("== 路由层 ==")


class FakeSession:
    def __init__(self, uuid):
        self.uuid = uuid
        self._root = ""
        self.busy = False

    def bind_workspace(self, root):
        self._root = root
        return root

    def workspace_root(self):
        return self._root

    def set_plan(self, *args):
        pass

    def set_bot(self, bot):
        self._bot = bot

    def replace_system_message(self, message):
        pass

    def snapshot(self):
        return {"active": self.busy}


class FakeRegistry:
    def __init__(self):
        self.items = {}

    def create(self, uuid):
        session = FakeSession(uuid)
        self.items[uuid] = session
        return session

    def ensure(self, uuid):
        return self.items.get(uuid)

    def all(self):
        return list(self.items.values())


registry = FakeRegistry()
results = []
workspace_for_app = agent.Workspace(str(repo), confirm=False)
app = SimpleNamespace(
    workspace=workspace_for_app,
    registry=registry,
    bot_store=SimpleNamespace(get=lambda name: {"id": name} if name == "default" else None),
    build_system_message=lambda session: {"role": "system", "content": "sys " + session.workspace_root()},
)


class Handler:
    app = app

    def _json(self, status, payload):
        results.append((status, payload))

    def _error(self, status, payload):
        results.append((status, payload))


handler = Handler()


def git_api(action, **body):
    request = SimpleNamespace(app=app, body=body, parsed=SimpleNamespace(path="/api/git/" + action))
    agent.route_post_api_git(handler, request)
    return results[-1]


def api_new(**body):
    request = SimpleNamespace(app=app, body=body, parsed=SimpleNamespace(query=""))
    agent.route_post_api_new(handler, request)
    return results[-1]


status_code, payload = git_api("status", workspace=str(plain))
check("status on a non-repo answers 200 with is_git false",
      status_code == 200 and payload["is_git"] is False, payload)
status_code, payload = git_api("status", workspace=str(repo))
check("status on a repo answers 200", status_code == 200 and payload["is_git"] is True, payload)
check("status carries the worktree slot",
      payload["worktree_slot"] == agent._worktree_slot(str(repo)), payload.get("worktree_slot"))
status_code, payload = git_api("status", workspace="")
check("missing workspace rejected", status_code == 400, payload)
status_code, payload = git_api("bogus", workspace=str(repo))
check("unknown action is 404", status_code == 404, payload)
status_code, payload = git_api("status", workspace=str(repo))
check("read action needs no busy check", status_code == 200)

busy = registry.create("busybee")
busy.bind_workspace(str(repo))
busy.busy = True
status_code, payload = git_api("commit", workspace=str(repo), message="x")
check("write action refused while a session is running", status_code == 409, payload)
status_code, payload = git_api("worktree_add", workspace=str(repo), branch="busy/branch")
check("worktree add also refused while running", status_code == 409, payload)
status_code, payload = git_api("status", workspace=str(repo))
check("reads still allowed while a session is running", status_code == 200)
busy.busy = False

status_code, payload = git_api("discard", workspace=str(repo), clean=True)
check("discard without confirm is 400", status_code == 400 and "二次确认" in payload, payload)
status_code, payload = git_api("push", workspace=str(repo), force=True)
check("force push without confirm is 400", status_code == 400 and "二次确认" in payload, payload)
status_code, payload = git_api("branch_delete", workspace=str(repo), branch="nope", force=True)
check("branch delete without confirm is 400", status_code == 400 and "二次确认" in payload, payload)
removable = agent._git_worktree_add(str(repo), "wt/api")["path"]
status_code, payload = git_api("worktree_remove", workspace=str(repo), path=removable, force=True)
check("worktree remove without confirm is 400", status_code == 400 and "二次确认" in payload, payload)
status_code, payload = git_api("checkout", workspace=str(repo), branch="--upload-pack=x")
check("bad branch through the API is 400", status_code == 400 and "分支名" in payload, payload)
status_code, payload = git_api("remote", workspace=str(repo), url="ext::sh -c id")
check("helper url through the API is 400", status_code == 400, payload)
status_code, payload = git_api("clone", workspace=str(repo), url=str(remote), target=str(target))
check("clone through the API refuses a non-empty dir", status_code == 400, payload)
status_code, payload = git_api("init", workspace=str(plain))
check("init through the API works", status_code == 200 and payload["is_git"] is True, payload)
check("init is idempotent-ish: second run is 400",
      git_api("init", workspace=str(plain))[0] == 400)

# ---- 8. /api/new 带 worktree -------------------------------------------
print("== 新建会话带 worktree ==")
new_repo = base / "newrepo"
new_repo.mkdir()
agent._git_init(str(new_repo))
agent._git_run(str(new_repo), ["config", "user.email", "t@example.com"])
agent._git_run(str(new_repo), ["config", "user.name", "tester"])
(new_repo / "a.txt").write_text("1\n")
agent._git_stage(str(new_repo), None)
agent._git_commit(str(new_repo), "init")

status_code, payload = api_new(workspace=str(new_repo), worktree={"branch": "wt/session"})
check("new session in a worktree succeeds", status_code == 200, payload)
session_root = payload.get("workspace") if status_code == 200 else ""
check("new session workspace is the worktree",
      session_root.startswith(agent.WORKTREES_DIR + os.sep), session_root)
check("worktree from /api/new is not a separate workspace",
      agent._workspace_key(session_root) not in {item["workspace"] for item in agent.workspace_listings()},
      agent._workspace_key(session_root))
sessions_before = len(registry.items)
not_a_repo = base / "not-a-repo"
not_a_repo.mkdir()
status_code, payload = api_new(workspace=str(not_a_repo), worktree={"branch": "x"})
check("worktree on a non-repo is 400", status_code == 400 and "git 仓库" in payload, payload)
check("no session left behind after a failed worktree",
      len(registry.items) == sessions_before, len(registry.items))
status_code, payload = api_new(workspace=str(new_repo), worktree={"branch": "wt/session"})
check("already checked out branch is 400", status_code == 400 and "已经检出" in payload, payload)
check("still no session left behind", len(registry.items) == sessions_before)
status_code, payload = api_new(workspace=str(new_repo), worktree="not-an-object")
check("worktree must be an object", status_code == 400, payload)
status_code, payload = api_new(workspace=str(new_repo))
check("plain /api/new still works", status_code == 200, payload)
# worktree 目录可以自己指定（新建会话弹窗里手填/浏览选的）；不给就是默认槽位。
custom_wt = str(base / "mywts" / "feat-x2")
status_code, payload = api_new(
    workspace=str(new_repo), worktree={"branch": "wt/custompath", "path": custom_wt})
check("custom worktree path honoured through /api/new",
      status_code == 200 and payload.get("workspace") == custom_wt, payload)
check("custom worktree path really created",
      os.path.isdir(custom_wt) and os.path.exists(os.path.join(custom_wt, "a.txt")))
check("default worktree path still under WORKTREES_DIR",
      agent._git_worktree_add(str(new_repo), "wt/defaultpath")["path"].startswith(
          agent.WORKTREES_DIR + os.sep))
raises("custom worktree path inside the repo is refused",
       lambda: agent._git_worktree_add(str(new_repo), "wt/inside", str(new_repo / "sub")),
       "仓库目录里面")
busy_dir = base / "busy-dir"
busy_dir.mkdir()
(busy_dir / "x.txt").write_text("x")
raises("custom worktree path in a non-empty dir is refused",
       lambda: agent._git_worktree_add(str(new_repo), "wt/busy", str(busy_dir)), "不是空的")
status_code, payload = api_new(
    workspace=str(new_repo), worktree={"branch": "wt/badpath", "path": str(busy_dir)})
check("bad custom path through /api/new is 400", status_code == 400, payload)
existing = agent._git_worktree_add(str(new_repo), "wt/existing")["path"]
status_code, payload = api_new(workspace=str(new_repo), worktree={"branch": "wt/existing", "path": existing})
check("already existing branch refused through /api/new", status_code == 400, payload)
# 复用已经存在的 worktree：新建会话时把 workspace 直接指到那个目录（前端选的
# 「复用已有」走这条路），服务端不建新目录、不检出分支。
agent._register_workspace(str(new_repo))
trees_before = [t["path"] for t in agent._git_worktree_list(str(new_repo))["worktrees"]]
status_code, payload = api_new(workspace=existing)
check("new session can reuse an existing worktree",
      status_code == 200 and payload.get("workspace") == existing, payload)
check("reusing a worktree creates no new directory",
      [t["path"] for t in agent._git_worktree_list(str(new_repo))["worktrees"]] == trees_before)
check("reusing a worktree registers no separate workspace",
      agent._workspace_key(existing) not in {item["workspace"] for item in agent.workspace_listings()},
      agent._workspace_key(existing))
reuse_row = {"workspace": existing}
agent._annotate_workspace_group(reuse_row, agent._workspace_names_snapshot())
check("session reusing a worktree groups under the repo workspace",
      agent._workspace_key(reuse_row["workspace_group"]) == agent._workspace_key(str(new_repo))
      and reuse_row["worktree_branch"] == "wt/existing", reuse_row)
status_code, payload = api_new(workspace=str(base / "no-such-worktree"))
check("reusing a missing worktree is 400", status_code == 400, payload)

# ---- 9. 工作区列表的 git 摘要 -----------------------------------------
print("== 工作区列表 git 摘要 ==")
agent._register_workspace(str(plain))
agent._git_cache_clear()
summary = {item["workspace"]: item["git"] for item in agent.workspace_listings()}
check("listing carries git info for every workspace",
      all("git" in item for item in agent.workspace_listings()))
check("initialised repo shows its branch",
      summary[agent._workspace_key(str(plain))]["is_git"] is True, summary)
check("worktree directory is not listed as its own workspace",
      agent._workspace_key(existing) not in summary,
      summary.get(agent._workspace_key(existing)))
check("worktree directory still recognised as a worktree",
      agent._git_repo_info(existing)["worktree"] is True,
      agent._git_repo_info(existing))

# ---- 9b. 侧栏排序：同一天里最近活动的在前 ---------------------------------
print("== 侧栏排序 ==")
sort_repo = base / "sortrepo"
sort_repo.mkdir()
agent._git_init(str(sort_repo))
agent._git_run(str(sort_repo), ["config", "user.email", "t@example.com"])
agent._git_run(str(sort_repo), ["config", "user.name", "tester"])
(sort_repo / "a.txt").write_text("1\n")
agent._git_stage(str(sort_repo), None)
agent._git_commit(str(sort_repo), "init")
agent._register_workspace(str(sort_repo))
sort_wt = agent._git_worktree_add(str(sort_repo), "sort/branch")["path"]
old_s = agent.create_session("m", str(sort_repo), "bbbb0001")
old_s.log([{"role": "meta"}, {"role": "user", "content": "旧会话"}])
mid_s = agent.create_session("m", str(sort_repo), "bbbb0003")
mid_s.log([{"role": "meta"}, {"role": "user", "content": "中间会话"}])
new_s = agent.create_session("m", sort_wt, "bbbb0002")
new_s.log([{"role": "meta"}, {"role": "user", "content": "worktree 新会话"}])
# 时间戳写死：新建的 worktree 会话最晚（可它所在目录的 sequence 只有 1）
os.utime(old_s.path, (1_700_000_000, 1_700_000_000))
os.utime(mid_s.path, (1_700_000_200, 1_700_000_200))
os.utime(new_s.path, (1_700_000_500, 1_700_000_500))
grouped_sorted = [r for r in agent.session_summaries()
                  if r["workspace_group"] == str(sort_repo)]
check("newest session sorts first even when its sequence is 1",
      [r["uuid"] for r in grouped_sorted[:3]] == ["bbbb0002", "bbbb0003", "bbbb0001"],
      [(r["uuid"], r["sequence"], round(r["mtime"])) for r in grouped_sorted])
check("worktree session is flagged with its branch",
      grouped_sorted[0]["worktree_branch"] == "sort/branch", grouped_sorted[0])

# ---- 10. 删除工作区时的 worktree 选择 ----------------------------------
print("== 删除工作区与 worktree ==")
del_repo = base / "delrepo"
del_repo.mkdir()
agent._git_init(str(del_repo))
agent._git_run(str(del_repo), ["config", "user.email", "t@example.com"])
agent._git_run(str(del_repo), ["config", "user.name", "tester"])
(del_repo / "a.txt").write_text("1\n")
agent._git_stage(str(del_repo), None)
agent._git_commit(str(del_repo), "init")
agent._register_workspace(str(del_repo))
wt_a = agent._git_worktree_add(str(del_repo), "del/a")["path"]
wt_b = agent._git_worktree_add(str(del_repo), "del/b")["path"]
agent.create_session("m", str(del_repo), "aaaa0001")
agent.create_session("m", wt_a, "aaaa0002")
agent.create_session("m", wt_b, "aaaa0003")


def _sessions_in(workspace):
    return [r for r in agent.session_summaries() if r["workspace_group"] == workspace
            or r["workspace"] == workspace]


check("all three sessions land in the repo group",
      len({r["workspace_group"] for r in _sessions_in(str(del_repo))}) == 1
      and len(_sessions_in(str(del_repo))) == 3,
      _sessions_in(str(del_repo)))
kept = agent._delete_workspace(str(del_repo), worktrees=[wt_b])
check("unselected worktree is kept",
      [row["path"] for row in kept["worktrees_kept"]] == [wt_a], kept.get("worktrees_kept"))
check("selected worktree is removed", kept["worktrees_removed"] == [wt_b],
      kept.get("worktrees_removed"))
check("kept worktree directory still exists", os.path.isdir(wt_a), wt_a)
check("removed worktree directory is gone", not os.path.isdir(wt_b), wt_b)
check("kept worktree session survives", agent.session_workspace("aaaa0002") == wt_a,
      agent.session_workspace("aaaa0002"))
check("removed worktree session is gone", agent.session_workspace("aaaa0003") is None,
      agent.session_workspace("aaaa0003"))
check("repo session is gone", agent.session_workspace("aaaa0001") is None,
      agent.session_workspace("aaaa0001"))
check("kept worktree becomes its own workspace",
      agent._workspace_key(wt_a) in agent._load_workspaces(),
      list(agent._load_workspaces()))

# 默认（不传 worktrees）= 全部一起删
del2 = base / "delrepo2"
del2.mkdir()
agent._git_init(str(del2))
agent._git_run(str(del2), ["config", "user.email", "t@example.com"])
agent._git_run(str(del2), ["config", "user.name", "tester"])
(del2 / "a.txt").write_text("1\n")
agent._git_stage(str(del2), None)
agent._git_commit(str(del2), "init")
agent._register_workspace(str(del2))
wt_c = agent._git_worktree_add(str(del2), "del/c")["path"]
agent.create_session("m", wt_c, "aaaa0004")
res = agent._delete_workspace(str(del2))
check("default deletes every worktree", res["worktrees_removed"] == [wt_c], res)
check("default removes their sessions", agent.session_workspace("aaaa0004") is None,
      agent.session_workspace("aaaa0004"))

# 有未提交改动的 worktree：git 拒绝，整个留下（会话也别删）
del3 = base / "delrepo3"
del3.mkdir()
agent._git_init(str(del3))
agent._git_run(str(del3), ["config", "user.email", "t@example.com"])
agent._git_run(str(del3), ["config", "user.name", "tester"])
(del3 / "a.txt").write_text("1\n")
agent._git_stage(str(del3), None)
agent._git_commit(str(del3), "init")
agent._register_workspace(str(del3))
wt_d = agent._git_worktree_add(str(del3), "del/d")["path"]
Path(wt_d, "dirty.txt").write_text("x")
agent.create_session("m", wt_d, "aaaa0005")
res = agent._delete_workspace(str(del3))
check("dirty worktree is kept and explained",
      [row["path"] for row in res["worktrees_kept"]] == [wt_d] and res["worktrees_removed"] == [],
      res)
check("dirty worktree directory stays", os.path.isdir(wt_d), wt_d)
check("dirty worktree session stays", agent.session_workspace("aaaa0005") == wt_d,
      agent.session_workspace("aaaa0005"))

# ---- 11. worktree 管理：列表带关联会话 + 批量删除 ------------------------
print("== worktree 管理 ==")
mg_repo = base / "mgrepo"
mg_repo.mkdir()
agent._git_init(str(mg_repo))
agent._git_run(str(mg_repo), ["config", "user.email", "t@example.com"])
agent._git_run(str(mg_repo), ["config", "user.name", "tester"])
(mg_repo / "a.txt").write_text("1\n")
agent._git_stage(str(mg_repo), None)
agent._git_commit(str(mg_repo), "init")
agent._register_workspace(str(mg_repo))
mg_wt1 = agent._git_worktree_add(str(mg_repo), "mg/one")["path"]
mg_wt2 = agent._git_worktree_add(str(mg_repo), "mg/two")["path"]
agent.create_session("m", str(mg_repo), "dddd0001")
agent.create_session("m", mg_wt1, "dddd0002")
agent.create_session("m", mg_wt2, "dddd0003")

status_code, payload = git_api("worktrees", workspace=str(mg_repo))
check("worktrees listing ok", status_code == 200 and payload["ok"] is True, payload)
by_path = {agent._workspace_key(row["path"]): row for row in payload["worktrees"]}
check("main worktree lists its sessions",
      [s["uuid"] for s in by_path[agent._workspace_key(str(mg_repo))]["sessions"]] == ["dddd0001"],
      by_path[agent._workspace_key(str(mg_repo))].get("sessions"))
check("linked worktree lists its sessions",
      [s["uuid"] for s in by_path[agent._workspace_key(mg_wt1)]["sessions"]] == ["dddd0002"],
      by_path[agent._workspace_key(mg_wt1)].get("sessions"))
check("session rows carry title in the listing",
      by_path[agent._workspace_key(mg_wt1)]["sessions"][0].get("title") is not None,
      by_path[agent._workspace_key(mg_wt1)]["sessions"])

# 参数校验
status_code, payload = git_api("worktree_purge", workspace=str(mg_repo), paths=[], confirm=True)
check("purge with no paths is 400", status_code == 400, payload)
status_code, payload = git_api("worktree_purge", workspace=str(mg_repo),
                               paths=[str(mg_repo)], confirm=True)
check("purge refuses the main worktree", status_code == 400 and "主仓库" in str(payload), payload)
status_code, payload = git_api("worktree_purge", workspace=str(mg_repo),
                               paths=["/tmp/not-a-worktree"], confirm=True)
check("purge refuses an unknown path", status_code == 400, payload)

# 勾了强制移除但没 confirm
status_code, payload = git_api("worktree_purge", workspace=str(mg_repo),
                               paths=[mg_wt1], force=True)
check("force purge without confirm is 400",
      status_code == 400 and "二次确认" in str(payload), payload)

# 会话在跑时整体拒绝
busy2 = registry.create("busywt01")
busy2.bind_workspace(mg_wt1)
busy2.busy = True
status_code, payload = git_api("worktree_purge", workspace=str(mg_repo),
                               paths=[mg_wt1], sessions=True, confirm=True)
check("purge refused while a session in that worktree is running",
      status_code == 409, payload)
busy2.busy = False

# 删 worktree 但保留会话
status_code, payload = git_api("worktree_purge", workspace=str(mg_repo),
                               paths=[mg_wt1], sessions=False, confirm=True)
check("purge without sessions removes the dir",
      status_code == 200 and payload["removed"] == [mg_wt1] and not os.path.isdir(mg_wt1), payload)
check("purge without sessions keeps the session",
      agent.session_workspace("dddd0002") == mg_wt1, agent.session_workspace("dddd0002"))

# 删 worktree 并连带删会话
status_code, payload = git_api("worktree_purge", workspace=str(mg_repo),
                               paths=[mg_wt2], sessions=True, confirm=True)
check("purge with sessions removes dir and session",
      status_code == 200 and payload["removed"] == [mg_wt2]
      and payload["removed_sessions"] == 1, payload)
check("purged session is gone", agent.session_workspace("dddd0003") is None,
      agent.session_workspace("dddd0003"))
check("repo session untouched", agent.session_workspace("dddd0001") == str(mg_repo),
      agent.session_workspace("dddd0001"))

# 有未提交改动且不强制：留在 kept 里，会话也不删
mg_wt3 = agent._git_worktree_add(str(mg_repo), "mg/three")["path"]
Path(mg_wt3, "dirty.txt").write_text("x")
agent.create_session("m", mg_wt3, "dddd0004")
status_code, payload = git_api("worktree_purge", workspace=str(mg_repo),
                               paths=[mg_wt3], sessions=True, confirm=True)
check("dirty worktree lands in kept",
      status_code == 200 and payload["removed"] == []
      and [row["path"] for row in payload["kept"]] == [mg_wt3], payload)
check("dirty worktree session survives",
      agent.session_workspace("dddd0004") == mg_wt3, agent.session_workspace("dddd0004"))
# 强制移除：目录和会话都走，但没 confirm 时不放行（上面验过）
status_code, payload = git_api("worktree_purge", workspace=str(mg_repo),
                               paths=[mg_wt3], sessions=True, force=True, confirm=True)
check("forced purge removes the dirty worktree",
      status_code == 200 and payload["removed"] == [mg_wt3]
      and payload["removed_sessions"] == 1, payload)
check("forced purge removes its session", agent.session_workspace("dddd0004") is None,
      agent.session_workspace("dddd0004"))

# ---- 12. 失效 worktree（目录没了但 git 登记还在）-------------------------
print("== 失效 worktree ==")
st_repo = base / "strepo"
st_repo.mkdir()
agent._git_init(str(st_repo))
agent._git_run(str(st_repo), ["config", "user.email", "t@example.com"])
agent._git_run(str(st_repo), ["config", "user.name", "tester"])
(st_repo / "a.txt").write_text("1\n")
agent._git_stage(str(st_repo), None)
agent._git_commit(str(st_repo), "init")
agent._register_workspace(str(st_repo))
st_wt = agent._git_worktree_add(str(st_repo), "st/gone")["path"]
# 模拟旧版本留下的工作区表条目 + 别人手动把目录删掉
agent._register_workspace(st_wt)
shutil.rmtree(st_wt)
rows = agent._git_worktree_list(str(st_repo))["worktrees"]
stale = next(r for r in rows if os.path.normcase(r["path"]) == os.path.normcase(st_wt))
check("stale worktree is marked missing and prunable",
      stale["exists"] is False and stale["prunable"] is True, stale)
check("stale worktree does not show as its own sidebar workspace",
      agent._workspace_key(st_wt) not in {i["workspace"] for i in agent.workspace_listings()},
      [i["workspace"] for i in agent.workspace_listings()])
status_code, payload = git_api("worktree_purge", workspace=str(st_repo),
                               paths=[st_wt], sessions=False, confirm=True)
check("stale worktree can be cleaned through the purge action",
      status_code == 200 and payload["removed"] == [st_wt] and payload["kept"] == [], payload)
check("stale worktree is gone from git afterwards",
      [r["branch"] for r in agent._git_worktree_list(str(st_repo))["worktrees"]] == ["master"],
      [r["branch"] for r in agent._git_worktree_list(str(st_repo))["worktrees"]])
check("stale worktree workspace entry is dropped too",
      agent._workspace_key(st_wt) not in agent._load_workspaces(),
      list(agent._load_workspaces()))

# ---- 13. 单文件 diff 预览 ----------------------------------------------
print("== diff 预览 ==")
df_repo = base / "dfrepo"
df_repo.mkdir()
agent._git_init(str(df_repo))
agent._git_run(str(df_repo), ["config", "user.email", "t@example.com"])
agent._git_run(str(df_repo), ["config", "user.name", "tester"])
(df_repo / "a.txt").write_text("one\ntwo\n")
agent._git_stage(str(df_repo), None)
agent._git_commit(str(df_repo), "init")
(df_repo / "a.txt").write_text("one\nTWO\n")
(df_repo / "new.txt").write_text("hello\nworld\n")

status_code, payload = git_api("diff", workspace=str(df_repo), path="a.txt")
check("diff of modified file", status_code == 200 and "-two" in payload["diff"]
      and "+TWO" in payload["diff"], payload)
check("diff is not truncated", payload["truncated"] is False, payload)
status_code, payload = git_api("diff", workspace=str(df_repo), path="new.txt")
check("diff of untracked file shows it as new",
      "+hello" in payload["diff"] and "new file" in payload["diff"]
      and payload["untracked"] is True, payload)
agent._git_stage(str(df_repo), ["a.txt"])
status_code, payload = git_api("diff", workspace=str(df_repo), path="a.txt", staged=True)
check("staged diff via --cached", "+TWO" in payload["diff"] and payload["staged"] is True, payload)
status_code, payload = git_api("diff", workspace=str(df_repo), path="a.txt")
check("unstaged diff empty once staged", payload["diff"].strip() == "", payload)
status_code, payload = git_api("diff", workspace=str(df_repo), path="../x")
check("diff refuses a path outside the repo", status_code == 400, payload)
status_code, payload = git_api("diff", workspace=str(df_repo))
check("diff without a path is 400", status_code == 400, payload)
# 大文件被截断并标出来
big = df_repo / "big.txt"
big.write_text("line\n" * 50000)
status_code, payload = git_api("diff", workspace=str(df_repo), path="big.txt")
check("huge untracked file is truncated and flagged",
      status_code == 200 and payload["truncated"] is True
      and len(payload["diff"]) <= agent.GIT_DIFF_LIMIT, len(payload.get("diff") or ""))
big.unlink()

print()
if failures:
    print("FAILURES:", ", ".join(failures))
    sys.exit(1)
print("all git workspace checks passed")
