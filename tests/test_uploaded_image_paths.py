"""上传的图片要告诉模型它存在哪儿。

回归的 bug：前端上传图片，模型说找不到图片，实际文件就在磁盘上。

原因不在路径解析，而在于模型压根不知道路径。图片是以内联 base64 发出去的
（image_url part），base64 里没有路径；等模型想用 describe_image 再看一遍
时，它只能自己编一个，于是报 "not a file: uploads/images/xxx.png"。

模型自己生成的图从来没这问题——generate_image 会把绝对路径交回模型。
上传的图缺了这一步。现在补上：

- 上传的图片在进模型之前就落盘，路径写进同一条消息的文本里；
- describe_image 能直接吃会话图片引用（"<会话 id>/<文件名>"）；
- 工具描述不再说"你不能看图"，免得模型明明看得见却去调工具；
- transcript 落盘时复用已经写好的文件，不写第二遍。

Run: python tests/test_uploaded_image_paths.py
"""
import base64
import importlib.util
import json
import os
import sys
import tempfile
from pathlib import Path

home = tempfile.mkdtemp(prefix="uploaded-image-")
os.environ["HOME"] = home
os.environ["USERPROFILE"] = home
os.environ["BENBEN_CONFIG"] = os.path.join(home, "config.json")

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("agent", str(ROOT / "benben-agent.py"))
agent = importlib.util.module_from_spec(spec)
sys.argv = ["benben-agent.py"]
spec.loader.exec_module(agent)

failures = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else f" {detail}"))
    if not cond:
        failures.append(name)


PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)
DATA_URL = "data:image/png;base64," + base64.b64encode(PNG).decode("ascii")
UUID = "aabbccdd"


def images_dir() -> str:
    return os.path.join(home, ".benben-agent", "images", UUID)


# ---------- 1. 上传即落盘，消息带上路径 ----------
stored = agent.store_uploaded_images(UUID, [(DATA_URL, "IMG_9373.JPG")])
url, name, path, ref = stored[0]
check("the picture is written to disk", bool(path) and os.path.isfile(path), path)
check("the reference names the session", ref.startswith(UUID + "/"), ref)

message = agent.build_user_message("分析下", [(url, name)], [path], [ref])
text = message["content"][0]["text"]
check("the message tells the model the path",
      agent.IMAGE_PATH_MARKER in text, text[-160:])
check("the path in the message is the real one", path in text)
check("the picture stays inline so the model sees it",
      message["content"][1]["type"] == "image_url")
check("the message remembers what was already written",
      message.get("_uploaded_images") == [ref])


# ---------- 2. 落盘时不写第二遍 ----------
before = len(os.listdir(images_dir()))
record = agent._session_message_record(message, session_uuid=UUID, message_index=3)
after = len(os.listdir(images_dir()))
check("the transcript stores a reference", record["content"][1].get("type") == "image_ref",
      record["content"][1])
check("it reuses the file written earlier", record["content"][1]["ref"] == ref)
check("no second copy of the picture", before == after, f"{before} -> {after}")


# ---------- 3. 同一条消息反复落盘不会重复追加 ----------
for _ in range(3):
    agent._session_message_record(message, session_uuid=UUID, message_index=3)
check("the path note is added once",
      message["content"][0]["text"].count(agent.IMAGE_PATH_MARKER) == 1,
      message["content"][0]["text"].count(agent.IMAGE_PATH_MARKER))
check("still one file on disk", len(os.listdir(images_dir())) == after)


# ---------- 4. describe_image 能吃会话引用 ----------
check("the reference reads back as a data URL",
      agent.image_data_url(ref).startswith("data:image/png;base64,"))
check("the reference resolves to the file", os.path.isfile(agent.image_path_for(ref)))

schema = agent.IMAGE_TOOL_SCHEMAS[agent.IMAGE_TOOL_VISION]["function"]
description = schema["description"]
check("the tool no longer claims the model is blind",
      "you cannot see images yourself" not in description, description[:120])
check("the tool says to look at an attached picture directly",
      "look at it directly" in description)
check("the path parameter mentions uploaded pictures",
      "uploaded" in schema["parameters"]["properties"]["path"]["description"])


# ---------- 5. CLI 用用户给的原路径 ----------
work = tempfile.mkdtemp(prefix="cli-image-")
local = os.path.join(work, "shot.png")
with open(local, "wb") as handle:
    handle.write(PNG)
resolved = agent._local_image_paths([local])
check("the cli path is made absolute", resolved == [os.path.abspath(local)], resolved)
cli_message = agent.build_user_message("看下", [(DATA_URL, "shot.png")], resolved)
check("the cli message names the file",
      agent.IMAGE_PATH_MARKER in cli_message["content"][0]["text"])
check("the cli message names the user's own path", local in cli_message["content"][0]["text"])


# ---------- 6. 加载历史会话后路径仍在 ----------
reloaded = agent._reattach_images(json.loads(json.dumps(message)))
check("the path note survives a reload",
      agent.IMAGE_PATH_MARKER in reloaded["content"][0]["text"])
check("the picture is inline again after a reload",
      reloaded["content"][1].get("type") == "image_url")


# ---------- 7. 没有图片时不加任何东西 ----------
plain = agent.build_user_message("你好")
check("a plain message carries no marker",
      agent.IMAGE_PATH_MARKER not in plain["content"])
check("a plain message records no uploaded images",
      "_uploaded_images" not in plain)

print()
if failures:
    print("FAILURES:", ", ".join(failures))
    sys.exit(1)
print("all uploaded image path checks passed")
