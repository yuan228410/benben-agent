# 工作区默认模型。
#
# 需求：工作区可以设默认模型；没设就跟全局。工作区新建会话默认用工作区
# 模型（弹窗里可以改）；右键菜单改工作区模型只对之后的新会话生效，老会话不变。
#
# Run: python3 tests/test_workspace_model.py

import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
AGENT = os.path.join(ROOT, "benben-agent.py")

failures = 0


def check(name, cond, detail=""):
    global failures
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else f" {detail}"))
    if not cond:
        failures += 1


home = tempfile.mkdtemp(prefix="benben-ws-model-")
config_path = os.path.join(home, "config.json")
log_path = os.path.join(home, "web.log")
log_handle = open(log_path, "w+", encoding="utf-8")
env = dict(os.environ, HOME=home, BENBEN_CONFIG=config_path)
web = subprocess.Popen(
    [
        sys.executable, str(AGENT), "--web", "--web-token", "--port", "0",
        "--config", config_path,
        "--base-url", "http://127.0.0.1:9/v1",
        "--api-key", "cli-key",
        "-m", "global-model",
    ],
    stdout=log_handle, stderr=log_handle, text=True, env=env,
)
url = None
for _ in range(100):
    log_handle.flush()
    with open(log_path, encoding="utf-8") as reader:
        text = reader.read()
    match = re.search(r"http://\S+\?token=[\w-]+", text)
    if match:
        url = match.group(0)
        break
    if web.poll() is not None:
        break
    time.sleep(0.1)
check("web started", url is not None, open(log_path, encoding="utf-8").read()[-400:])

if url:
    token = url.rsplit("token=", 1)[1]
    base = url.split("?", 1)[0].rstrip("/")

    def api(path, body=None, method=None):
        data = None if body is None else json.dumps(body).encode()
        headers = {"X-Token": token}
        if data is not None:
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(
            base + path, data=data, headers=headers,
            method=method or ("POST" if data else "GET"),
        )
        with urllib.request.urlopen(request, timeout=30) as response:
            payload = response.read()
        return json.loads(payload) if payload else {}

    def post_status(path, body):
        """POST 并返回状态码；4xx 也要能拿到。"""
        request = urllib.request.Request(
            base + path, data=json.dumps(body).encode(), method="POST",
            headers={"X-Token": token, "Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                return response.status
        except urllib.error.HTTPError as exc:
            return exc.code

    def runtime_of(session):
        row = api(f"/api/runtime?session={session}")
        return {"connection": row.get("connection"), "model": row.get("model")}

    # 连接表原本是空的（CLI 参数模式）。建两条：main 当全局默认，second 给工作区钉。
    # 注意 save 会把新建的连接设成 active，所以建完要显式 use 回 main。
    for name, model in (("main", "global-model"), ("second", "second-model")):
        api("/api/connections/save", {
            "name": name, "model": model,
            "base_url": "http://127.0.0.1:9/v1", "api_key": "k-" + name,
            "provider": "custom", "api_format": "openai-chat-completions",
        })
    api("/api/connections/use", {"name": "main"})
    global_runtime = runtime_of(api("/api/new", {})["session"])
    check("the global default is main/global-model",
          global_runtime == {"connection": "main", "model": "global-model"}, global_runtime)

    ws_a = os.path.join(home, "ws-a")
    ws_b = os.path.join(home, "ws-b")
    os.makedirs(ws_a, exist_ok=True)
    os.makedirs(ws_b, exist_ok=True)
    api("/api/workspace/register", {"workspace": ws_a})
    api("/api/workspace/register", {"workspace": ws_b})

    def listing_row(path):
        return next(r for r in api("/api/workspaces")["workspaces"] if r["workspace"] == path)

    # ---------- 1. 没设：列表里不带 model 键，新会话跟全局 ----------
    row_a = listing_row(ws_a)
    check("unset workspace has no model key", "model" not in row_a, row_a)

    early = api("/api/new", {"workspace": ws_a})
    check("unset workspace: new session has no workspace_model", "workspace_model" not in early, early)
    check("unset workspace: session follows the global default",
          runtime_of(early["session"]) == global_runtime, runtime_of(early["session"]))

    # ---------- 2. 设：写入 + 列表带出 + 新会话继承 ----------
    pinned = api("/api/workspace/model", {
        "workspace": ws_b, "connection": "second", "model": "second-model",
    })
    check("set returns the pinned pair",
          pinned.get("model") == {"connection": "second", "model": "second-model"}, pinned)

    row_b = listing_row(ws_b)
    check("listing carries the workspace model",
          row_b.get("model") == {"connection": "second", "model": "second-model"}, row_b)

    inherited = api("/api/new", {"workspace": ws_b})
    check("new session reports the inherited model",
          inherited.get("model_applied") is True
          and inherited.get("workspace_model") == {"connection": "second", "model": "second-model"},
          inherited)
    check("new session actually runs on the workspace model",
          runtime_of(inherited["session"]) == {"connection": "second", "model": "second-model"},
          runtime_of(inherited["session"]))

    # 老会话（设之前建的）不受影响：仍跟全局。
    check("session created before the pin still follows the global default",
          runtime_of(early["session"]) == global_runtime, runtime_of(early["session"]))

    # ---------- 3. 改：只对新会话生效 ----------
    api("/api/workspace/model", {"workspace": ws_b, "connection": "", "model": "global-model"})
    check("changing the workspace model leaves the earlier session alone",
          runtime_of(inherited["session"]) == {"connection": "second", "model": "second-model"},
          runtime_of(inherited["session"]))
    later = api("/api/new", {"workspace": ws_b})
    # connection 留空 = 跟全局默认连接（main），模型用工作区的。
    check("a session created after the change uses the new workspace model",
          runtime_of(later["session"]) == {"connection": "main", "model": "global-model"},
          runtime_of(later["session"]))

    # ---------- 4. 清除：回到跟全局 ----------
    cleared = api("/api/workspace/model", {"workspace": ws_b, "model": None})
    check("clear returns model=null", cleared.get("model") is None, cleared)
    row_b = listing_row(ws_b)
    check("cleared workspace has no model key again", "model" not in row_b, row_b)
    after_clear = api("/api/new", {"workspace": ws_b})
    check("after clearing, new sessions do not pin a model",
          "workspace_model" not in after_clear, after_clear)

    # ---------- 5. 校验 ----------
    check("empty model is rejected",
          post_status("/api/workspace/model", {"workspace": ws_b, "model": ""}) == 400)
    check("unknown connection is rejected",
          post_status("/api/workspace/model", {"workspace": ws_b, "connection": "nope", "model": "m"}) == 400)
    check("empty workspace is rejected",
          post_status("/api/workspace/model", {"workspace": "", "model": "m"}) == 400)
    check("non-string model is rejected",
          post_status("/api/workspace/model", {"workspace": ws_b, "model": 5}) == 400)
    row_b = listing_row(ws_b)
    check("rejected requests did not touch the table", "model" not in row_b, row_b)

    # ---------- 6. 给一个没登记过的工作区钉模型：顺手登记 ----------
    ws_c = os.path.join(home, "ws-c")
    os.makedirs(ws_c, exist_ok=True)
    api("/api/workspace/model", {"workspace": ws_c, "model": "global-model"})
    row_c = listing_row(ws_c)
    check("pinning an unregistered workspace registers it with the model",
          row_c.get("model") == {"connection": "", "model": "global-model"}, row_c)

    # ---------- 7. 钉的连接被删：建会话不挡，退回全局 ----------
    # inherited 会话还在用 second，删连接会被拒；先把它切回默认。
    api("/api/model", {"session": inherited["session"], "model": "global-model", "connection": ""})
    api("/api/workspace/model", {"workspace": ws_a, "connection": "second", "model": "second-model"})
    api("/api/connections/delete", {"name": "second"})
    stale = api("/api/new", {"workspace": ws_a})
    check("a stale pinned model does not block session creation",
          bool(stale.get("session")) and stale.get("model_applied") is False, stale)
    check("the session falls back to the global default",
          runtime_of(stale["session"]) == global_runtime, runtime_of(stale["session"]))

    # ---------- 8. worktree 里新建会话：继承主仓库工作区的模型 ----------
    repo = os.path.join(home, "repo")
    os.makedirs(repo, exist_ok=True)
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "--allow-empty", "-m", "init"], cwd=repo, check=True)
    api("/api/workspace/register", {"workspace": repo})
    api("/api/workspace/model", {"workspace": repo, "connection": "main", "model": "wt-model"})
    made = api("/api/new", {"workspace": repo, "worktree": {"branch": "wt/one"}})
    check("the new session lives in the worktree",
          made.get("workspace", "").endswith("wt/one") or "wt" in made.get("workspace", ""), made.get("workspace"))
    check("a worktree session reports the inherited model",
          made.get("model_applied") is True and made.get("workspace_model", {}).get("model") == "wt-model", made)
    runtime = api(f"/api/runtime?session={made['session']}")
    check("the worktree session runs on the repo's workspace model",
          runtime["model"] == "wt-model", runtime.get("model"))

    # ---------- 9. 落盘结构：新字段和老字段并存 ----------
    # 落盘在 ~/.benben-agent/workspaces.json（glob ** 不进点开头目录，直接拼）。
    ws_file = os.path.join(home, ".benben-agent", "workspaces.json")
    check("workspaces.json exists", os.path.exists(ws_file), ws_file)
    if os.path.exists(ws_file):
        table = json.load(open(ws_file, encoding="utf-8"))["workspaces"]
        key = next(k for k in table if os.path.realpath(k) == os.path.realpath(ws_c))
        check("the table stores {connection, model} under the workspace",
              table[key].get("model") == {"connection": "", "model": "global-model"}, table[key])
        check("name/dir survive alongside model (pinned is optional, written only on pin)",
              all(name in table[key] for name in ("name", "dir")) and table[key].get("pinned", False) is False,
              table[key])

    web.terminate()
    try:
        web.wait(timeout=10)
    except subprocess.TimeoutExpired:
        web.kill()

print()
if failures:
    print(f"FAILURES: {failures}")
    raise SystemExit(1)
print("all workspace-model checks passed")
