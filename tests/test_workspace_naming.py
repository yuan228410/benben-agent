"""工作区命名：添加工作区时可以顺手给个显示名。

两个来源的检查：

  1. 模型层 _register_workspace / _rename_workspace 的行为；
  2. Web 端 /api/workspace/register 的 400 分支。

重点守一件事：注册和命名必须是**一次**表写入。之前是先登记再改名，
重名失败时接口回 400、弹窗留在原地，可工作区已经以默认名加进侧栏了——
用户看不出发生过什么，刷新后才多出一个他没要的组。

Run: python tests/test_workspace_naming.py
"""
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import patch
from types import SimpleNamespace
import ntpath

ROOT = Path(__file__).resolve().parents[1]

home = tempfile.mkdtemp(prefix="ws-naming-")
os.environ["HOME"] = home
os.environ["USERPROFILE"] = home
os.environ["BENBEN_CONFIG"] = os.path.join(home, "config.json")
os.environ["BENBEN_HOME"] = home

spec = importlib.util.spec_from_file_location("agent", str(ROOT / "benben-agent.py"))
agent = importlib.util.module_from_spec(spec)
spec.loader.exec_module(agent)

failures = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else f" {detail}"))
    if not cond:
        failures.append(name)


def table():
    return agent._load_workspaces()


# 不依赖宿主系统或真实磁盘，覆盖新旧两种 Windows 盘符接口和父路径。
drives = ['C:\\', 'D:\\', 'Z:\\']
win = SimpleNamespace(name='nt', path=ntpath, listdrives=lambda: drives)
with patch.object(agent, 'os', win):
    check('Windows 盘符列表', [d['path'] for d in agent._workspace_drives()['dirs']] == drives)
    del win.listdrives
    kernel = SimpleNamespace(GetLogicalDrives=lambda: (1<<2) | (1<<3) | (1<<25))
    with patch.dict(sys.modules, ctypes=SimpleNamespace(windll=SimpleNamespace(kernel32=kernel))):
        check('旧版 Python 盘符位图', [d['path'] for d in agent._workspace_drives()['dirs']] == drives)
    with patch.object(ntpath, 'isdir', return_value=True), patch.object(win, 'scandir', create=True) as scan:
        scan.return_value.__enter__.return_value = []
        disk = agent._browse_directories('D:')
        child_dir = agent._browse_directories('D:\\项目')
        check('盘根返回此电脑', disk['path']==drives[1] and disk['parent_drives'])
        check('子目录返回盘根', child_dir['parent']==drives[1] and not child_dir['parent_drives'])


def make_dir(name):
    path = os.path.join(home, "dirs", name)
    os.makedirs(path, exist_ok=True)
    return path


# ---------------------------------------------------------------- 默认名

print("== 默认名由路径推导 ==")
check(
    "普通路径取最后一段",
    agent._workspace_display_default("/home/me/proj") == "proj",
)
check(
    "尾部斜杠不影响",
    agent._workspace_display_default("/home/me/proj/") == "proj",
)
check(
    "中文目录名原样保留",
    agent._workspace_display_default("/home/me/项目") == "项目",
)
check(
    "空路径有兜底文案",
    agent._workspace_display_default("") == "未指定工作区",
)

# ---------------------------------------------------------------- 不传名字

print("\n== 不传名字：沿用目录名 ==")
plain = make_dir("plain")
result = agent._register_workspace(plain)
check("名字默认取目录名", result["name"] == "plain", result)
check("目录名同样取目录名", result["dir"] == "plain", result)

# ---------------------------------------------------------------- 默认名重名

print("\n== 不同目录末级同名：默认名自动区分，不再加不进去 ==")
zza = make_dir(os.path.join("a", "yzx"))
zzb = make_dir(os.path.join("b", "yzx"))
zzc = make_dir(os.path.join("b", "c", "yzx"))
check("第一个拿到目录名", agent._register_workspace(zza)["name"] == "yzx")
second = agent._register_workspace(zzb)
check("第二个不再报错，带上了上级目录", second["name"] == "yzx（b）", second)
check("目录名仍然靠哈希去重", second["dir"] != "yzx", second)
third = agent._register_workspace(zzc)
check("第三个拿更近的上级目录名", third["name"] == "yzx（c）", third)
check(
    "三个名字互不相同",
    len({agent._register_workspace(p)["name"] for p in (zza, zzb, zzc)}) == 3,
    [table()[agent._workspace_key(p)]["name"] for p in (zza, zzb, zzc)],
)
# 同名且父目录也同名：继续往上带一级
xxa = make_dir(os.path.join("x", "dup", "same"))
yya = make_dir(os.path.join("y", "dup", "same"))
zza = make_dir(os.path.join("z", "dup", "same"))
check("先到先得", agent._register_workspace(xxa)["name"] == "same")
check("父目录名不同时带一级就够", agent._register_workspace(yya)["name"] == "same（dup）", table())
check(
    "父目录名也撞了就往更上层带",
    agent._register_workspace(zza)["name"] == "same（z/dup）",
    table(),
)
# 已经有工作区时再登记不传名字：不改名
check("重复登记不改已取的名字", agent._register_workspace(zzb)["name"] == "yzx（b）", table())

# ---------------------------------------------------------------- 传名字

print("\n== 传名字：显示名被采用 ==")
named = make_dir("named")
result = agent._register_workspace(named, "我的项目")
check("显示名是用户填的", result["name"] == "我的项目", result)
check(
    "目录名仍是路径推导，不跟显示名走",
    result["dir"] == "named",
    result,
)
check(
    "表里存的是用户填的名字",
    table()[agent._workspace_key(named)]["name"] == "我的项目",
    table().get(agent._workspace_key(named)),
)

print("\n== 名字两端空白被去掉 ==")
spaced = make_dir("spaced")
result = agent._register_workspace(spaced, "  留白  ")
check("strip 之后入库", result["name"] == "留白", result)

print("\n== 空名字等同不传 ==")
blank = make_dir("blank")
result = agent._register_workspace(blank, "   ")
check("回落默认名", result["name"] == "blank", result)

# ---------------------------------------------------------------- 非法名字

print("\n== 非法名字必须在写入前被拒绝 ==")


def expect_error(workspace, name):
    try:
        agent._register_workspace(workspace, name)
    except agent.SessionError as exc:
        return str(exc)
    return ""


rejected = make_dir("rejected")
message = expect_error(rejected, "x" * 81)
check("超过 80 字符被拒绝", "too long" in message, message)
check(
    "被拒绝时没有偷偷登记工作区",
    agent._workspace_key(rejected) not in table(),
    list(table()),
)

dupe = make_dir("dupe")
message = expect_error(dupe, "我的项目")
check("重名被拒绝", "already named" in message, message)
check("报错里说清是谁占了这个名字", "named" in message and "我的项目" in message, message)
check("报错给出出路：换名或留空", "pick another name" in message and "disambiguated" in message, message)
check(
    "重名失败同样不留下半成品工作区",
    agent._workspace_key(dupe) not in table(),
    list(table()),
)

print("\n== 同一个工作区再次登记可以带名字 ==")
again = agent._register_workspace(named, "改过的名字")
check("改名生效", again["name"] == "改过的名字", again)
check("目录名不因为改名而变", again["dir"] == "named", again)
check(
    "表里只有一条记录",
    len([k for k in table() if k == agent._workspace_key(named)]) == 1,
    list(table()),
)

print("\n== 重名判定跳过自己 ==")
message = expect_error(named, "改过的名字")
check("自己用自己现在的名字不算重名", message == "", message)

print("\n== 大小写不同视为不同名字 ==")
case_dir = make_dir("case")
result = agent._register_workspace(case_dir, "MyProj")
check("大小写不同可共存", result["name"] == "MyProj", result)

# ---------------------------------------------------------------- 重命名校验复用

print("\n== _rename_workspace 与非法的名字 ==")
target = make_dir("rename-target")
agent._register_workspace(target)
for bad, label in (("", "空名字"), ("  ", "全空白"), ("y" * 81, "超长")):
    try:
        agent._rename_workspace(target, bad)
        message = ""
    except agent.SessionError as exc:
        message = str(exc)
    check(f"重命名拒绝{label}", bool(message), label)

check(
    "被拒绝的重命名没有改动原名字",
    table()[agent._workspace_key(target)]["name"] == "rename-target",
    table().get(agent._workspace_key(target)),
)

# ---------------------------------------------------------------- Web 接口

print("\n== /api/workspace/register 走 Web 层 ==")

server_proc = None
try:
    env = dict(os.environ)
    log_path = os.path.join(home, "web.log")
    log_handle = open(log_path, "w", encoding="utf-8")
    server_proc = subprocess.Popen(
        [
            sys.executable,
            str(ROOT / "benben-agent.py"),
            "--web",
            "--web-token",
            "--port",
            "0",
            "--host",
            "127.0.0.1",
            "--no-config",
        ],
        stdout=log_handle,
        stderr=log_handle,
        env=env,
    )

    url = None
    for _ in range(200):
        log_handle.flush()
        with open(log_path, encoding="utf-8") as reader:
            text = reader.read()
        match = re.search(r"http://\S+\?token=[\w-]+", text)
        if match:
            url = match.group(0)
            break
        time.sleep(0.1)

    check("web server started", url is not None, text[-300:] if not url else "")

    if url:
        base = url.split("?", 1)[0].rstrip("/")
        token = url.split("?token=", 1)[1]

        def call(method, path, payload=None):
            data = json.dumps(payload).encode() if payload is not None else None
            headers = {"X-Token": token}
            if data:
                headers["Content-Type"] = "application/json"
            request = urllib.request.Request(
                base + path, data=data, headers=headers, method=method
            )
            try:
                with urllib.request.urlopen(request, timeout=15) as resp:
                    return resp.status, json.loads(resp.read().decode() or "{}")
            except urllib.error.HTTPError as exc:
                return exc.code, json.loads(exc.read().decode() or "{}")

        web_a = make_dir("web-a")
        child = os.path.join(web_a, '中文 子目录')
        mkdir = '/api/workspace/mkdir'
        browse = '/api/workspace/browse'
        for invalid in ('', '.', '..', '../escape', 'a/b', 'a\\b', '\0', None):
            status, body = call('POST', mkdir, dict(path=web_a, name=invalid))
            check('拒绝非法目录名 ' + repr(invalid), status == 400, body)
        status, body = call('POST', mkdir, dict(path=web_a, name='中文 子目录'))
        check('创建子目录', status == 200 and body.get('path') == child and os.path.isdir(child), body)
        status, body = call('POST', mkdir, dict(path=web_a, name='中文 子目录'))
        check('防止重名', status == 409, body)
        status, body = call('POST', browse, dict(path=web_a))
        check('列出新建文件夹', status == 200 and any(d['path']==child for d in body['dirs']), body)
        status, body = call('POST', browse, dict(path=child))
        check('进入子目录及返回上级', status == 200 and body['parent']==web_a and body['path']==child, body)
        status, body = call('POST', browse, dict(path='.'))
        check('相对路径转绝对路径', status == 200 and os.path.isabs(body['path']), body)
        check('不会自动登记', agent._workspace_key(child) not in table())
        status, body = call(
            "POST", "/api/workspace/register", {"workspace": web_a, "name": "网页加的"}
        )
        check("带名字注册返回 200", status == 200, body)
        check("回包 name 是用户填的", body.get("name") == "网页加的", body)
        check("回包 dir 由路径推导", body.get("dir") == "web-a", body)

        web_b = make_dir("web-b")
        status, body = call(
            "POST", "/api/workspace/register", {"workspace": web_b, "name": "网页加的"}
        )
        check("重名返回 400", status == 400, body)
        check(
            "400 之后 web-b 没有进表",
            agent._workspace_key(web_b) not in table(),
            list(table()),
        )
        # 不带名字（对话框里没改过默认名时就是这么发的）：同名目录自动区分，不报错。
        web_c = make_dir("网页加的")      # 目录名正好和 web_a 的显示名一样
        status, body = call("POST", "/api/workspace/register", {"workspace": web_c})
        check("不传 name 时自动区分", status == 200, body)
        check(
            "区分后的名字带上了上级目录",
            body.get("name") == "网页加的（dirs）",
            body,
        )

        # 原始场景：两个末级同名的目录，都不带名字（对话框没改默认名时就这样发）
        same_a = make_dir(os.path.join("pair-a", "yzx"))
        same_b = make_dir(os.path.join("pair-b", "yzx"))
        status, body = call("POST", "/api/workspace/register", {"workspace": same_a})
        # 模型层测试已经占了一个 yzx，所以这里第一个也带上了上级目录。
        check(
            "同名目录第一个也能加上",
            status == 200 and body.get("name") == "yzx（pair-a）",
            body,
        )
        status, body = call("POST", "/api/workspace/register", {"workspace": same_b})
        check(
            "同名目录第二个自动区分",
            status == 200 and body.get("name") == "yzx（pair-b）",
            body,
        )
        status, listing = call("GET", "/api/workspaces")
        listed = {row["workspace"]: row["name"] for row in listing.get("workspaces", [])}
        check(
            "列表里两个都在且名字不同",
            listed.get(agent._workspace_key(same_a)) == "yzx（pair-a）"
            and listed.get(agent._workspace_key(same_b)) == "yzx（pair-b）",
            listed,
        )

        status, body = call(
            "POST", "/api/workspace/register", {"workspace": web_a, "name": 123}
        )
        check("name 不是字符串返回 400", status == 400, body)

        status, body = call(
            "POST", "/api/workspace/register", {"workspace": web_a, "name": "x" * 81}
        )
        check("超长名字返回 400", status == 400, body)

        status, body = call("POST", "/api/workspace/register", {"workspace": web_a})
        check("不传 name 仍然成功", status == 200, body)
        check("不传 name 保留已有名字", body.get("name") == "网页加的", body)

        status, body = call("GET", "/api/workspaces")
        names = {row["workspace"]: row["name"] for row in body.get("workspaces", [])}
        check(
            "列表里名字正确",
            names.get(agent._workspace_key(web_a)) == "网页加的",
            names,
        )
        check(
            "被拒绝的那个不在列表里",
            agent._workspace_key(web_b) not in names,
            names,
        )
finally:
    if server_proc is not None:
        server_proc.terminate()
        try:
            server_proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            server_proc.kill()
    shutil.rmtree(home, ignore_errors=True)

print()
if failures:
    print(f"FAILURES: {len(failures)}")
    for name in failures:
        print("  - " + name)
    sys.exit(1)
print("all checks passed")
