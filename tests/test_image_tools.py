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

# 后面几节还要建临时目录，临时 home 已经被上面清掉了，重新建一个。
os.makedirs(home, exist_ok=True)


# ------------------------------------------------------------ 输入图（编辑 / 图生图 / 多参考）
#
# generate_image 以前只能文生图：schema 只有 prompt，底层只发纯文本。支持
# 输入图的模型（如 MiniMax-H3-Image-N）因此用不上编辑能力。这些检查盯两件事：
# 图片路径能被正确读成 data URL，以及传图时请求真的带上了 image_url 部分。

print("\n== 输入图：路径解析 ==")


def _tiny_png(width=8, height=8, rgb=(200, 30, 40)):
    import struct
    import zlib
    raw = b"".join(b"\x00" + bytes(rgb) * width for _ in range(height))

    def chunk(tag, data):
        body = struct.pack(">I", len(data)) + tag + data
        return body + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw, 9))
        + chunk(b"IEND", b"")
    )


img_ws = tempfile.mkdtemp(prefix="img-ws-")
png_path = os.path.join(img_ws, "pic.png")
with open(png_path, "wb") as handle:
    handle.write(_tiny_png())
txt_path = os.path.join(img_ws, "note.txt")
with open(txt_path, "w", encoding="utf-8") as handle:
    handle.write("not an image")

check(
    "相对路径按给定基准解析",
    agent.image_path_to_data_url("pic.png", img_ws).startswith("data:image/png;base64,"),
)
check(
    "绝对路径直接使用",
    agent.image_path_to_data_url(png_path).startswith("data:image/png;base64,"),
)
for bad_name, bad_arg, label in [
    ("空路径", "", "image path must not be empty"),
    ("文件不存在", "missing.png", "image not found"),
    ("不是图片", "note.txt", "not a supported image file"),
]:
    try:
        agent.image_path_to_data_url(bad_arg, img_ws)
        check(f"{bad_name}要报错", False, "没有抛出 ImageError")
    except agent.ImageError as exc:
        check(f"{bad_name}要报错", label in str(exc), str(exc))

print("\n== 输入图：schema ==")
gen_schema = agent.IMAGE_TOOL_SCHEMAS[agent.IMAGE_TOOL_IMAGE_GEN]["function"]
gen_props = gen_schema["parameters"]["properties"]
check("schema 暴露 images 参数", "images" in gen_props, list(gen_props))
check("images 是字符串数组", gen_props["images"].get("type") == "array", gen_props["images"])
check(
    "images 不是必填（纯文生图仍可用）",
    gen_schema["parameters"]["required"] == ["prompt"],
    gen_schema["parameters"]["required"],
)
check(
    "描述里说明有些模型会忽略输入图",
    "ignores the pictures" in gen_schema["description"],
    gen_schema["description"][:120],
)

print("\n== 输入图：请求真的带上了图 ==")

captured: list = []


class _CaptureClient:
    """替身客户端：记下发出去的 messages，回一张假图。"""

    model = "fake-image-model"
    base_url = "http://127.0.0.1:9/v1"

    # 必须是一张真 PNG：generate_image 会把它落盘并回传路径，格式不对
    # 的话 store_image 会拒绝，ref 拿不到，路径也就无从产生。
    _ONE_PIXEL_PNG = (
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGA"
        "hKmMIQAAAABJRU5ErkJggg=="
    )

    def __init__(self, *args, **kwargs):
        pass

    def chat(self, messages, tools=None, cancel_event=None, **kwargs):
        captured.append(messages)
        return {
            "_generated_images": [
                {"type": "image_url",
                 "image_url": {"url": "data:image/png;base64," + self._ONE_PIXEL_PNG}}
            ],
            "content": "",
        }


_orig_build = agent.build_image_tool_client
_orig_loader = agent.Workspace._image_tool_config
agent.build_image_tool_client = lambda *a, **kw: _CaptureClient()
agent.Workspace._image_tool_config = lambda self: {
    "image_tools": {agent.IMAGE_TOOL_IMAGE_GEN: {"connection": "c", "model": "m"}},
    "connections": {"c": {}},
}
try:
    edit_ws = make_workspace()
    edit_ws.root = img_ws

    captured.clear()
    agent.run_image_gen_tool(
        {"image_tools": {}}, "把背景改成蓝色", image_urls=[agent.image_path_to_data_url(png_path)]
    )
    sent = captured[-1][0]["content"]
    check("传图时 content 是数组", isinstance(sent, list), type(sent).__name__)
    check(
        "数组里有文字和图片两部分",
        isinstance(sent, list)
        and [part["type"] for part in sent] == ["text", "image_url"],
        sent if not isinstance(sent, list) else [p.get("type") for p in sent],
    )
    check(
        "文字就是 prompt",
        isinstance(sent, list) and sent[0]["text"] == "把背景改成蓝色",
        sent,
    )

    captured.clear()
    agent.run_image_gen_tool({"image_tools": {}}, "画一只猫")
    plain = captured[-1][0]["content"]
    check("不传图时 content 仍是纯字符串", isinstance(plain, str) and plain == "画一只猫", plain)

    captured.clear()
    two = [
        agent.image_path_to_data_url(png_path),
        agent.image_path_to_data_url(png_path),
    ]
    agent.run_image_gen_tool({"image_tools": {}}, "把两张图合起来", image_urls=two)
    sent_two = captured[-1][0]["content"]
    check(
        "多张图按顺序全部送出",
        isinstance(sent_two, list)
        and sum(1 for p in sent_two if p.get("type") == "image_url") == 2,
        sent_two if not isinstance(sent_two, list) else len(sent_two),
    )

    print("\n== 工具层：参数校验 ==")
    for bad, label in [
        (123, "images must be a list of paths"),
        ({"a": 1}, "images must be a list of paths"),
        ([1, 2], "images must contain non-empty path strings"),
        (["  "], "images must contain non-empty path strings"),
    ]:
        try:
            edit_ws.generate_image("x", bad)
            check(f"{bad!r} 要报错", False, "没有抛出 ToolError")
        except agent.ToolError as exc:
            check(f"{bad!r} 要报错", label in str(exc), str(exc))

    try:
        edit_ws.generate_image("x", ["a.png"] * (agent.MAX_IMAGES + 1))
        check("超过 MAX_IMAGES 要报错", False, "没有抛出 ToolError")
    except agent.ToolError as exc:
        check("超过 MAX_IMAGES 要报错", "too many input images" in str(exc), str(exc))

    print("\n== 落盘：并发不撞名 ==")
    # 生成图的落盘 slot 曾经用毫秒时间戳：两个会话在同一毫秒各出一张图就会
    # 写到同一个文件，互相覆盖；共用一个 .part 临时文件时，先 os.replace 的
    # 那个还会把后一个的临时文件带走，直接抛 FileNotFoundError。
    import secrets
    import struct
    import threading
    import zlib
    import base64

    def _png_bytes(rgb=(180, 40, 60)):
        width = height = 4
        raw = b"".join(b"\x00" + bytes(rgb) * width for _ in range(height))

        def chunk(tag, data):
            body = struct.pack(">I", len(data)) + tag + data
            return body + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

        return (
            b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9))
            + chunk(b"IEND", b"")
        )

    concurrent_uuid = "feed1234"
    errors: list = []

    def _store_one():
        try:
            side = secrets.token_hex(4)
            agent.store_image(concurrent_uuid, _png_bytes(), slot=f"tool-{side}-0")
        except Exception as exc:  # noqa: BLE001
            errors.append(repr(exc))

    threads = [threading.Thread(target=_store_one) for _ in range(12)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    stored = os.listdir(agent.image_dir_for(concurrent_uuid))
    check("并发落盘无异常", not errors, errors[:2])
    check("并发落盘一张不丢（无覆盖）", len(stored) == 12, f"got {len(stored)}")

    print("\n== 落盘：ref 形状仍能被读回 ==")
    # generate_image 把 image_url part 换成了 {"ref": ...}，下游必须认这种形状，
    # 否则图在界面上就没了。
    sample_bytes = _png_bytes()
    sample_ref = agent.store_image(concurrent_uuid, sample_bytes, slot="shape-check")
    entry = agent._image_ref_entry(sample_ref)
    view = agent.history_view([
        {"role": "assistant", "content": "（已生成图像）", "_generated_images": [entry]}
    ])
    check(
        "ref 形状能还原成 data URL",
        bool(view) and view[0]["images"] and view[0]["images"][0].startswith("data:image/png"),
        view[0] if view else None,
    )
    check(
        "ref 能换算成可读路径",
        os.path.isfile(agent.image_path_for(sample_ref)),
        sample_ref,
    )

    print("\n== 三个协议都接受同一份输入图 ==")
    # 输入图由 generate_image 拼成 OpenAI chat 形状的 image_url part。另外两个
    # 协议各有一套转换规则，任何一边不认这个形状，同一张图就会在某个协议下
    # 用不了。这里直接检查三家构造出来的请求体。
    three_proto_messages = [
        {"role": "user", "content": [
            {"type": "text", "text": "把背景改成蓝色"},
            {"type": "image_url", "image_url": {"url": agent.image_path_to_data_url(png_path)}},
        ]},
    ]

    chat_client = agent.ChatClient("http://127.0.0.1:9/v1", "k", "m")
    anthropic_client = agent.AnthropicClient("http://127.0.0.1:9", "k", "m")
    responses_client = agent.ResponsesClient("http://127.0.0.1:9/v1", "k", "m")

    # OpenAI chat：image_url part 原样发出去。
    chat_payload = chat_client._build_payload(three_proto_messages, [])
    chat_parts = chat_payload["messages"][0]["content"]
    check(
        "chat 协议带上了 image_url",
        any(p.get("type") == "image_url" for p in chat_parts),
        chat_parts,
    )

    # Anthropic：image_url 变成 image/source block。
    anthropic_payload = anthropic_client._build_payload(three_proto_messages, [])
    anthropic_blocks = anthropic_payload["messages"][0]["content"]
    check(
        "anthropic 协议变成 image block",
        any(b.get("type") == "image" for b in anthropic_blocks),
        anthropic_blocks,
    )
    check(
        "anthropic 用的是 base64 source",
        any(
            b.get("type") == "image"
            and b.get("source", {}).get("type") == "base64"
            and b.get("source", {}).get("media_type") == "image/png"
            for b in anthropic_blocks
        ),
        anthropic_blocks,
    )

    # Responses：image_url 变成 input_image。
    responses_payload = responses_client._build_payload(three_proto_messages, [])
    responses_items = responses_payload["input"]
    flat = json.dumps(responses_items, ensure_ascii=False)
    check("responses 协议变成 input_image", "input_image" in flat, flat[:300])
    check("responses 协议保留了 data URL", "data:image/png;base64," in flat, flat[:300])

    # bmp 是放开的：读图阶段不拦，统一交给协议层。Anthropic 和 Responses 的
    # 白名单里没有它，会明确报"不支持 bmp"；OpenAI chat 原样转发，由服务端决定。
    bmp_path = os.path.join(img_ws, "pic.bmp")
    with open(bmp_path, "wb") as handle:
        handle.write(b"BM" + b"\x00" * 60)
    check(
        "输入图放行 bmp",
        agent.image_path_to_data_url(bmp_path).startswith("data:image/bmp;base64,"),
    )
    # 放开不等于静默失败：两个有白名单的协议仍会拒绝，并且错误里带格式名。
    bmp_message = {
        "role": "user",
        "content": [
            {"type": "text", "text": "改图"},
            {"type": "image_url",
             "image_url": {"url": agent.image_path_to_data_url(bmp_path)}},
        ],
    }
    for label, convert in (
        ("Anthropic", agent._to_anthropic_messages),
        ("Responses", agent._to_responses_input),
    ):
        try:
            convert([dict(bmp_message)])
            check(f"{label} 对 bmp 会明确报错", False, "没有抛出 ImageError")
        except agent.ImageError as exc:
            check(f"{label} 对 bmp 会明确报错", "image/bmp" in str(exc), str(exc))

    print("\n== 三个协议：真实 HTTP 往返 ==")
    # 上面只看了构造出来的请求体。这里各起一个假服务器，确认图片真的被发到
    # 网络上、并且三个协议的响应都能正常解析（不会因为多了图就崩）。
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    wire_seen: dict = {}

    def make_handler(name, reply):
        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length", 0))
                body = self.rfile.read(length)
                wire_seen[name] = json.loads(body or b"{}")
                payload = json.dumps(reply).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

        return _Handler

    servers = []
    try:
        chat_reply = {
            "choices": [{"message": {"role": "assistant", "content": "画好了"}}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1},
        }
        anthropic_reply = {
            "id": "msg_1",
            "type": "message",
            "role": "assistant",
            "content": [{"type": "text", "text": "画好了"}],
            "model": "m",
            "stop_reason": "end_turn",
            "usage": {"input_tokens": 1, "output_tokens": 1},
        }
        responses_reply = {
            "id": "resp_1",
            "object": "response",
            "status": "completed",
            "output": [
                {"type": "message", "role": "assistant", "content": [
                    {"type": "output_text", "text": "画好了"}
                ]},
            ],
            "usage": {"input_tokens": 1, "output_tokens": 1, "total_tokens": 2},
        }

        for name, reply in (
            ("chat", chat_reply),
            ("anthropic", anthropic_reply),
            ("responses", responses_reply),
        ):
            server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(name, reply))
            threading.Thread(target=server.serve_forever, daemon=True).start()
            servers.append((name, server))

        ports = {name: server.server_port for name, server in servers}

        live_messages = [
            {"role": "user", "content": [
                {"type": "text", "text": "把背景改成蓝色"},
                {"type": "image_url",
                 "image_url": {"url": agent.image_path_to_data_url(png_path)}},
            ]},
        ]

        live_chat = agent.ChatClient(
            f"http://127.0.0.1:{ports['chat']}/v1", "k", "m", timeout=5
        )
        live_anthropic = agent.AnthropicClient(
            f"http://127.0.0.1:{ports['anthropic']}", "k", "m", timeout=5
        )
        live_responses = agent.ResponsesClient(
            f"http://127.0.0.1:{ports['responses']}/v1", "k", "m", timeout=5
        )

        for label, client in (
            ("chat", live_chat),
            ("anthropic", live_anthropic),
            ("responses", live_responses),
        ):
            try:
                reply = client.chat(list(live_messages), [])
                got = str(reply.get("content") or "")
                check(f"{label} 往返成功", "画好了" in got, got[:120])
            except Exception as exc:  # noqa: BLE001
                check(f"{label} 往返成功", False, f"{type(exc).__name__}: {exc}")

        # 图必须真的出现在发出去的请求里。
        chat_wire = json.dumps(wire_seen.get("chat", {}), ensure_ascii=False)
        check(
            "chat 网络上带图",
            "image_url" in chat_wire and "data:image/png" in chat_wire,
            chat_wire[:200],
        )
        anthropic_wire = json.dumps(wire_seen.get("anthropic", {}), ensure_ascii=False)
        check(
            "anthropic 网络上带 image block",
            '"type": "image"' in anthropic_wire or '"type":"image"' in anthropic_wire,
            anthropic_wire[:200],
        )
        check(
            "anthropic 网络上带 base64 数据",
            "base64" in anthropic_wire and "image/png" in anthropic_wire,
            anthropic_wire[:200],
        )
        responses_wire = json.dumps(wire_seen.get("responses", {}), ensure_ascii=False)
        check(
            "responses 网络上带 input_image",
            "input_image" in responses_wire and "data:image/png" in responses_wire,
            responses_wire[:200],
        )
    finally:
        for _name, server in servers:
            server.shutdown()
            server.server_close()

    print("\n== 生成图路径回传（模型要能引用自己刚画的图）==")
    # workspace.session_uuid 是 CLI 和定时任务用的字段，Web 会话从不设置它。
    # 早先这里直接读它，于是 Web 下永远拿不到路径，模型没法在下一轮改自己
    # 刚生成的图。落盘必须从当前会话取 uuid。
    class _Sess:
        uuid = "abcd1234"
        session_uuid = "abcd1234"

    def _capture_paths():
        out = edit_ws.generate_image("画点什么")
        return out

    # Web：有当前会话，没有 workspace.session_uuid
    edit_ws.session_uuid = ""
    token = agent._turn.set(agent.TurnContext(session=_Sess()))
    try:
        web_out = _capture_paths()
    finally:
        agent._turn.reset(token)
    check(
        "Web 会话能拿到生成图的路径",
        "文件：" in web_out and "abcd1234" in web_out,
        web_out,
    )
    check(
        "路径指向真实存在的文件",
        any(
            os.path.isfile(part)
            for line in web_out.splitlines()
            if line.startswith("文件：")
            for part in line[len("文件："):].split("、")
        ),
        web_out,
    )

    # CLI：没有当前会话，靠 workspace.session_uuid
    # 注意 uuid 会被 image_dir_for 过滤成纯十六进制字符，所以用一个合法的 hex id。
    edit_ws.session_uuid = "c11d01ab"
    cli_out = _capture_paths()
    check(
        "CLI 会话能拿到生成图的路径",
        "文件：" in cli_out and "c11d01ab" in cli_out,
        cli_out,
    )

    # 两者都没有时不编造路径，但图仍然留在 pending 里（回合结束照常落盘）
    edit_ws.session_uuid = ""
    edit_ws.pending_images = []
    bare_out = _capture_paths()
    check("没有会话时不编造路径", "文件：" not in bare_out, bare_out)
    check(
        "没有会话时图仍在 pending 里",
        len(edit_ws.pending_images) == 1,
        len(edit_ws.pending_images),
    )

finally:
    agent.build_image_tool_client = _orig_build
    agent.Workspace._image_tool_config = _orig_loader

print()
if failures:
    print(f"FAILURES: {len(failures)}")
    for name in failures:
        print("  - " + name)
    sys.exit(1)
print("all checks passed")
