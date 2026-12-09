"""子 agent：图片识别与图片生成。

设计约定（用户明确要求的）：**配置即能力，不做猜测**。

  - config.json 里有 image_tools.vision  -> 模型能看到 describe_image
  - 有 image_tools.image_gen             -> 模型能看到 generate_image
  - 没有那个键                          -> 那个工具根本不出现在工具列表里

不探测模型能力、不看模型名、不猜"这个模型大概能不能看图"。猜错的代价是
双向的：要么给一个必然失败的工具，要么用户配了却永远用不上。

这条测试守住：
  1. 配置规范化：未知种类、缺字段一律丢弃而不是带病运行；
  2. 工具暴露：四种组合（都不配/只配一个/都配）下工具列表的差异；
  3. 只读与定时任务的裁剪；
  4. Web 端的确切行为：GET 返回、POST 生效、立刻影响工具列表、错误校验；
  5. 子 agent 客户端：连接名错了要报清楚的错，超时按种类给默认值。

Run: python tests/test_image_tools.py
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

ROOT = Path(__file__).resolve().parents[1]

home = tempfile.mkdtemp(prefix="image-tools-")
os.environ["HOME"] = home
os.environ["USERPROFILE"] = home
os.environ["BENBEN_CONFIG"] = os.path.join(home, "config.json")
os.environ["BENBEN_HOME"] = home

spec = importlib.util.spec_from_file_location("agent", str(ROOT / "benben-agent.py"))
agent = importlib.util.module_from_spec(spec)
spec.loader.exec_module(agent)

failures = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else f"  {detail}"))
    if not cond:
        failures.append(name)


def tool_names(workspace):
    return {schema["function"]["name"] for schema in agent._build_tool_schemas(workspace)}


def make_workspace(allow_shell=False):
    workspace = agent.Workspace(tempfile.mkdtemp(prefix="sa-ws-", dir=home))
    workspace.allow_shell = allow_shell
    return workspace


# ------------------------------------------------------------ 配置规范化

print("== 配置规范化 ==")
check("None 变成空表", agent._normalize_image_tools(None) == {})
check("非 dict 变成空表", agent._normalize_image_tools(["x"]) == {})
check(
    "合法条目保留",
    agent._normalize_image_tools(
        {"vision": {"connection": "c", "model": "m"}}
    ) == {"vision": {"connection": "c", "model": "m"}},
)
check(
    "未知种类被丢弃",
    agent._normalize_image_tools({"bogus": {"connection": "c", "model": "m"}}) == {},
)
check(
    "缺 connection 被丢弃",
    agent._normalize_image_tools({"vision": {"model": "m"}}) == {},
)
check(
    "缺 model 被丢弃",
    agent._normalize_image_tools({"vision": {"connection": "c"}}) == {},
)
check(
    "空白字段被丢弃",
    agent._normalize_image_tools({"vision": {"connection": "  ", "model": "m"}}) == {},
)
check(
    "两端空白被去掉",
    agent._normalize_image_tools(
        {"vision": {"connection": " c ", "model": " m "}}
    )["vision"] == {"connection": "c", "model": "m"},
)
check(
    "超时被保留",
    agent._normalize_image_tools(
        {"image_gen": {"connection": "c", "model": "m", "timeout_seconds": 60}}
    )["image_gen"]["timeout_seconds"] == 60.0,
)
check(
    "非法超时被忽略",
    "timeout_seconds" not in agent._normalize_image_tools(
        {"image_gen": {"connection": "c", "model": "m", "timeout_seconds": -5}}
    )["image_gen"],
)
check(
    "种类名大小写归一",
    "vision" in agent._normalize_image_tools(
        {"VISION": {"connection": "c", "model": "m"}}
    ),
)

# -------------------------------------------------------- 能力判定：键即能力

print("\n== 键存在即能力 ==")
check("空配置没有 vision", agent.image_tool_settings({}, "vision") is None)
check(
    "配了才有",
    agent.image_tool_settings(
        {"image_tools": {"vision": {"connection": "c", "model": "m"}}}, "vision"
    )
    is not None,
)
check(
    "配了 vision 不等于配了 image_gen",
    agent.image_tool_settings(
        {"image_tools": {"vision": {"connection": "c", "model": "m"}}}, "image_gen"
    )
    is None,
)

# ---------------------------------------------------------------- 工具暴露

print("\n== 工具列表随配置变化 ==")
workspace = make_workspace()

workspace.image_tools = {}
names = tool_names(workspace)
check("都不配：没有 describe_image", "describe_image" not in names)
check("都不配：没有 generate_image", "generate_image" not in names)

workspace.image_tools = {"vision": {"connection": "c", "model": "m"}}
workspace.invalidate_tool_schemas()
names = tool_names(workspace)
check("只配 vision：有 describe_image", "describe_image" in names)
check("只配 vision：没有 generate_image", "generate_image" not in names)

workspace.image_tools = {"image_gen": {"connection": "c", "model": "m"}}
workspace.invalidate_tool_schemas()
names = tool_names(workspace)
check("只配 image_gen：有 generate_image", "generate_image" in names)
check("只配 image_gen：没有 describe_image", "describe_image" not in names)

workspace.image_tools = {
    "vision": {"connection": "c", "model": "v"},
    "image_gen": {"connection": "c", "model": "g"},
}
workspace.invalidate_tool_schemas()
names = tool_names(workspace)
check("都配：两个都有",
      "describe_image" in names and "generate_image" in names)

print("\n== 只读与定时任务的裁剪 ==")
workspace.read_only = True
workspace.invalidate_tool_schemas()
names = tool_names(workspace)
check("只读：保留 describe_image（看图是只读）", "describe_image" in names)
check("只读：去掉 generate_image（会落盘）", "generate_image" not in names)

workspace.read_only = False
workspace.scheduled_run = True
workspace.invalidate_tool_schemas()
names = tool_names(workspace)
check("定时任务：没有 describe_image", "describe_image" not in names)
check("定时任务：没有 generate_image", "generate_image" not in names)
workspace.scheduled_run = False
workspace.invalidate_tool_schemas()

# ------------------------------------------------- 工具签名跟着配置走

print("\n== 工具列表缓存会失效 ==")
workspace.image_tools = {}
workspace.invalidate_tool_schemas()
before = tool_names(workspace)
workspace.image_tools = {"vision": {"connection": "c", "model": "v"}}
workspace.invalidate_tool_schemas()
after = tool_names(workspace)
check("改配置后列表真的变了", "describe_image" not in before and "describe_image" in after)
sig_a = workspace.tool_schema_signature()
workspace.image_tools = {"vision": {"connection": "c", "model": "v"},
                       "image_gen": {"connection": "c", "model": "g"}}
sig_b = workspace.tool_schema_signature()
check("签名包含子 agent 种类", sig_a != sig_b)

# ------------------------------------------------------- 客户端构建与报错

print("\n== 子 agent 客户端 ==")
config = {
    "connections": {
        "good": {
            "provider": "custom",
            "base_url": "http://127.0.0.1:9/v1",
            "api_key": "k",
            "api_format": "openai-chat-completions",
            "model": "main-model",
        }
    },
    "image_tools": {"vision": {"connection": "good", "model": "vision-model"}},
}
client = agent.build_image_tool_client(config, "vision")
check("用子 agent 的模型名", client.model == "vision-model", client.model)
check("沿用连接的 base_url", client.base_url.rstrip("/") == "http://127.0.0.1:9/v1",
      client.base_url)
check("视觉默认超时", client.timeout == agent.IMAGE_TOOL_VISION_TIMEOUT, client.timeout)

image_config = {
    "connections": config["connections"],
    "image_tools": {"image_gen": {"connection": "good", "model": "img"}},
}
image_client = agent.build_image_tool_client(image_config, "image_gen")
check("出图默认超时更长",
      image_client.timeout == agent.IMAGE_TOOL_GEN_TIMEOUT, image_client.timeout)

custom_timeout = {
    "connections": config["connections"],
    "image_tools": {"image_gen": {"connection": "good", "model": "img",
                                "timeout_seconds": 42}},
}
check(
    "配了超时就用它",
    agent.build_image_tool_client(custom_timeout, "image_gen").timeout == 42.0,
)


def expect_error(config_arg, kind):
    try:
        agent.build_image_tool_client(config_arg, kind)
    except agent.ImageToolError as exc:
        return str(exc)
    return ""


check("没配就报错", "not configured" in expect_error({}, "vision"))
check(
    "连接名不存在时报错并列出已知连接",
    "unknown connection" in expect_error(
        {"connections": {}, "image_tools": {"vision": {"connection": "nope", "model": "m"}}},
        "vision",
    ),
)

# ------------------------------------------------------------------ Web 端

print("\n== Web 端配置接口 ==")
server_proc = None
try:
    config_path = os.path.join(home, "web-config.json")
    with open(config_path, "w", encoding="utf-8") as handle:
        json.dump({
            "version": 3,
            "active": "main",
            "connections": {
                "main": {
                    "provider": "custom",
                    "base_url": "http://127.0.0.1:9/v1",
                    "api_key": "k",
                    "api_format": "openai-chat-completions",
                    "model": "main-model",
                }
            },
            "defaults": {},
            "image_tools": {},
        }, handle)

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
            "--no-shell",
            "--config",
            config_path,
        ],
        stdout=log_handle,
        stderr=log_handle,
        env=dict(os.environ),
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
                with urllib.request.urlopen(request, timeout=30) as resp:
                    return resp.status, json.loads(resp.read().decode() or "{}")
            except urllib.error.HTTPError as exc:
                return exc.code, json.loads(exc.read().decode() or "{}")

        status, body = call("GET", "/api/settings")
        check("GET 返回 image_tools 字段", "image_tools" in body, list(body))
        check("GET 初始为空", body.get("image_tools") == {}, body.get("image_tools"))
        check("GET 列出可用连接", "main" in (body.get("connections") or {}),
              body.get("connections"))
        check("GET 列出种类", body.get("image_tool_kinds") == ["vision", "image_gen"],
              body.get("image_tool_kinds"))

        status, body = call(
            "POST", "/api/settings",
            {"image_tools": {"vision": {"connection": "main", "model": "v-model"}}},
        )
        check("POST 配 vision 成功", status == 200, body)
        check(
            "回包里 vision 已生效",
            (body.get("image_tools") or {}).get("vision", {}).get("model") == "v-model",
            body.get("image_tools"),
        )
        check("回包 applied 说明改了哪些", body.get("applied") == ["vision"],
              body.get("applied"))

        with open(config_path, encoding="utf-8") as handle:
            saved = json.load(handle)
        check("写进了配置文件",
              saved.get("image_tools", {}).get("vision", {}).get("model") == "v-model",
              saved.get("image_tools"))

        status, body = call(
            "POST", "/api/settings",
            {"image_tools": {
                "vision": {"connection": "main", "model": "v-model"},
                "image_gen": {"connection": "main", "model": "g-model"},
            }},
        )
        check("两个都配", status == 200 and len(body.get("image_tools") or {}) == 2, body)

        status, body = call("POST", "/api/settings", {"image_tools": {}})
        check("传空对象 = 全部关掉", status == 200 and body.get("image_tools") == {}, body)

        status, body = call(
            "POST", "/api/settings",
            {"image_tools": {"vision": {"connection": "nope", "model": "v"}}},
        )
        check("未知连接被拒绝", status == 400, body)
        check("错误信息点出连接名", "nope" in str(body.get("error")), body.get("error"))

        status, body = call(
            "POST", "/api/settings",
            {"image_tools": {"weird": {"connection": "main", "model": "v"}}},
        )
        check("未知种类被拒绝", status == 400, body)

        status, body = call(
            "POST", "/api/settings",
            {"image_tools": {"vision": {"connection": "main"}}},
        )
        check("缺 model 被拒绝", status == 400, body)

        status, body = call("POST", "/api/settings", {"image_tools": "nope"})
        check("类型不对被拒绝", status == 400, body)

        status, body = call("GET", "/api/settings")
        check(
            "被拒绝的请求没有改动配置",
            body.get("image_tools") == {},
            body.get("image_tools"),
        )

        # ---- 模型下拉与能力检查 ----
        # 界面要能：按连接拉模型列表、判断某个模型是否具备所需能力、
        # 未配置能力时给出可操作的引导。
        status, body = call("GET", "/api/model/info?connection=main&model=unknown-xyz")
        check("指定连接查模型能力返回 200", status == 200, body)
        check("指定连接时回带连接名", body.get("connection") == "main", body.get("connection"))
        check(
            "没配能力的模型 needs_model_info 为真",
            body.get("needs_model_info") is True,
            body.get("needs_model_info"),
        )
        check(
            "没配能力时 input_image 是未知而不是假的 false",
            body.get("input_image") is None,
            body.get("input_image"),
        )

        status, body = call("GET", "/api/model/info?connection=nope&model=x")
        check("未知连接返回 404", status == 404, body)
        check("错误信息点出连接名", "nope" in str(body.get("error")), body.get("error"))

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
