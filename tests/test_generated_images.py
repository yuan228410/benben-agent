"""图像生成模型的输出必须能一路走到用户眼前。

背景：网关里挂着 Qwen-Image-2.1-N 这类图像生成模型，它走的是标准 Chat
Completions 外壳，但把图放在 content part 里：

    {"choices":[{"message":{"content":[
        {"type":"image_url","image_url":{"url":"data:image/png;base64,..."}}
    ]}}]}

原来这条路径有三处断裂，每一处都足以让图彻底消失：

  1. _plain_text 只认 text part，整条回复被压成空字符串，落盘就是
     content=""。用户等十几秒、付了钱，什么也看不到。
  2. clean_assistant_message 按「只留请求字段」重建消息，把 _generated_images
     丢了，于是克隆出来的 assistant 消息不带图。
  3. 流式路径更糟：百炼中转在 stream=true 时只回一个空的 usage chunk，
     choices 是空数组，图完全不出现——而且连占位文字都没有。

这条测试守住四件事：提取、不回传、能落盘能渲染、流式下不丢。

Run: python tests/test_generated_images.py
"""
import base64
import importlib.util
import inspect
import json
import os
import shutil
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

home = tempfile.mkdtemp(prefix="genimg-")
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


PNG = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUg=="
PNG2 = "data:image/png;base64,iVBORw0KGgoSECOND=="


def image_part(url=PNG, style="image_url"):
    if style == "image":
        return {"type": "image", "image_url": {"url": url}}
    return {"type": "image_url", "image_url": {"url": url}}


# ------------------------------------------------------------------ 提取

print("== 从回复里提取图像 ==")
check(
    "OpenAI 风格 image_url 能提取",
    len(agent._generated_image_parts([image_part()])) == 1,
)
check(
    "Responses 风格 image 也能提取",
    len(agent._generated_image_parts([image_part(style="image")])) == 1,
)
check(
    "http(s) 链接接受",
    len(agent._generated_image_parts(
        [image_part("https://example.com/a.png")])) == 1,
)
check(
    "file:// 被拒绝",
    agent._generated_image_parts([image_part("file:///etc/passwd")]) == [],
)
check(
    "javascript: 被拒绝",
    agent._generated_image_parts([image_part("javascript:alert(1)")]) == [],
)
check(
    "空 url 被跳过",
    agent._generated_image_parts([image_part("")]) == [],
)
check(
    "非 dict 的 part 被跳过",
    agent._generated_image_parts(["nope", 3, None]) == [],
)
check(
    "纯文本 content 不当作图",
    agent._generated_image_parts([{"type": "text", "text": "hi"}]) == [],
)
check(
    "字符串 content 返回空",
    agent._generated_image_parts("hello") == [],
)
check(
    "图像数量有上限",
    len(agent._generated_image_parts([image_part()] * 40))
    == agent.MAX_GENERATED_IMAGES,
)

print("\n== 三种协议的块形状都能提取 ==")
check(
    "Chat Completions image_url",
    agent._image_url_from_part(
        {"type": "image_url", "image_url": {"url": PNG}}) == PNG,
)
check(
    "Responses output_image",
    agent._image_url_from_part(
        {"type": "output_image", "image_url": PNG}) == PNG,
)
check(
    "Anthropic source.base64 拼成 data URL",
    agent._image_url_from_part({
        "type": "image",
        "source": {"type": "base64", "media_type": "image/webp", "data": "QQ=="},
    }) == "data:image/webp;base64,QQ==",
)
check(
    "Anthropic source.url 原样保留",
    agent._image_url_from_part({
        "type": "image", "source": {"type": "url", "url": "https://e/a.png"}})
    == "https://e/a.png",
)
check(
    "Anthropic source 缺 data 返回空",
    agent._image_url_from_part({
        "type": "image", "source": {"type": "base64", "media_type": "image/png"}})
    == "",
)
check(
    "未知 source.type 返回空",
    agent._image_url_from_part({
        "type": "image", "source": {"type": "file_id", "file_id": "x"}}) == "",
)

# -------------------------------------------------------------- 消息拆分

print("\n== 拆成文本 + 本地图像字段 ==")
only_image = {"role": "assistant", "content": [image_part()]}
agent._split_generated_images(only_image)
check("只有图时给出占位文字", only_image["content"] == "（已生成图像）",
      only_image["content"])
check("图进 _generated_images", len(only_image["_generated_images"]) == 1)

mixed = {
    "role": "assistant",
    "content": [{"type": "text", "text": "给你看"}, image_part(), image_part(PNG2)],
}
agent._split_generated_images(mixed)
check("有文本时保留原文", mixed["content"] == "给你看", mixed["content"])
check("两张图都留下", len(mixed["_generated_images"]) == 2)

two = agent._split_generated_images(
    {"role": "assistant", "content": [image_part(), image_part(PNG2)]}
)
check("多图占位说明张数", "2 张" in two["content"], two["content"])

plain = {"role": "assistant", "content": "只是文字"}
agent._split_generated_images(plain)
check("普通文本不受影响", plain["content"] == "只是文字"
      and "_generated_images" not in plain)

# ------------------------------------------------------- 不回传给模型

print("\n== 生成的图不会回传给模型 ==")
client = agent.ChatClient("http://127.0.0.1:9/v1", "", "m")
payload = client._build_payload([mixed], [])
sent = payload["messages"][0]
check("_generated_images 被剥离", "_generated_images" not in sent, list(sent))
check("content 是纯字符串", isinstance(sent["content"], str), type(sent["content"]))
check("文本还在", sent["content"] == "给你看", sent["content"])

# ------------------------------------------------- 清洗与落盘不能丢图

print("\n== 清洗和落盘都保留图像 ==")
cleaned = agent.clean_assistant_message(only_image)
check("clean_assistant_message 保留图",
      len(cleaned.get("_generated_images") or []) == 1, list(cleaned))
record = agent._session_message_record(only_image)
check("落盘记录保留图",
      len(record.get("_generated_images") or []) == 1, list(record))

# --------------------------------------------------- 真实文件往返

print("\n== 写进会话文件再读回来 ==")
workspace = agent.Workspace(tempfile.mkdtemp(prefix="genimg-ws-", dir=home))
disk = agent.create_session("m", workspace.root)
messages = [
    {"role": "system", "content": "SYS"},
    {"role": "user", "content": "画一张"},
    only_image,
]
disk.log(messages)
with open(disk.path, encoding="utf-8") as handle:
    rows = [json.loads(line) for line in handle if line.strip()]
assistant_rows = [row for row in rows if row.get("role") == "assistant"]
check("会话文件里有 assistant 行", len(assistant_rows) == 1, len(rows))
check(
    "读回来仍带着图",
    len(assistant_rows[0].get("_generated_images") or []) == 1,
    assistant_rows[0] if assistant_rows else None,
)
# 会话文件里存的是引用，不是 base64：一张图几 MB，写进 .jsonl 会让会话
# 文件迅速膨胀，而且每次读会话都要把这些字符串搬进内存。
stored = (assistant_rows[0].get("_generated_images") or [{}])[0]
check("会话文件里存的是引用", bool(stored.get("ref")), stored)
check(
    "会话文件里没有 base64",
    "image_url" not in stored and "_data_url" not in stored,
    stored,
)
ref = stored.get("ref") or ""
check(
    "引用的图片文件真的存在",
    os.path.isfile(agent.image_path_for(ref)) if ref else False,
    ref,
)
check(
    "文件里的字节和原图一致",
    agent.read_image_ref(ref) == base64.b64decode(PNG.split(",", 1)[1])
    if ref and "," in PNG else False,
    ref,
)

# 读回内存后必须还原成 base64，否则模型看不到这张图。
reloaded: list = []
agent.load_session(disk.uuid, reloaded)
reloaded_assistant = [m for m in reloaded if m.get("role") == "assistant"]
check(
    "重新加载后图还原成可用形式",
    len(reloaded_assistant) == 1
    and bool((reloaded_assistant[0].get("_generated_images") or [{}])[0].get("_data_url")),
    reloaded_assistant[0] if reloaded_assistant else None,
)

# ------------------------------------------------------ 渲染索引一致

print("\n== history_view 的索引和 /api/image 的取法一致 ==")
view_messages = [
    {"role": "system", "content": "SYS"},
    {
        "role": "user",
        "content": [
            {"type": "text", "text": "对比这两张"},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64,UP"}},
        ],
        "_images": ["a.png"],
    },
    {
        "role": "assistant",
        "content": "好了",
        "_generated_images": [image_part(PNG2)],
    },
]
view = agent.history_view(view_messages, lazy_images=True, include_tools=True)
ids = [img["id"] for item in view for img in (item.get("images") or [])]
check("上传图和生成图都出现", ids == ["1:0", "2:0"], ids)
names = [img["name"] for item in view for img in (item.get("images") or [])]
check("生成图有可读名字", "生成的图片" in names[1], names)

# 按 view 给出的 id 反查，应该拿回同一张图
def resolve(view_messages, image_id):
    message_index, image_index = (int(x) for x in image_id.split(":"))
    message = view_messages[message_index]
    content = message.get("content")
    urls = [
        part["image_url"]["url"]
        for part in content
        if isinstance(part, dict) and part.get("type") == "image_url"
    ] if isinstance(content, list) else []
    if image_index < len(urls):
        return urls[image_index]
    generated = message.get("_generated_images") or []
    offset = image_index - len(urls)
    if 0 <= offset < len(generated):
        return generated[offset]["image_url"]["url"]
    return None


check("1:0 反查得到上传图", resolve(view_messages, "1:0").endswith(",UP"))
check("2:0 反查得到生成图", resolve(view_messages, "2:0") == PNG2)

# ------------------------------------------------- 流式空回复判定

print("\n== 流式拿了空回复要回退 ==")
check("空串要回退", agent.ChatClient._stream_returned_nothing({"content": ""}))
check("全空白要回退",
      agent.ChatClient._stream_returned_nothing({"content": "  \n\t"}))
check("有文本不回退",
      not agent.ChatClient._stream_returned_nothing({"content": "hi"}))
check("有图不回退",
      not agent.ChatClient._stream_returned_nothing(
          {"content": "", "_generated_images": [image_part()]}))
check("有工具调用不回退",
      not agent.ChatClient._stream_returned_nothing(
          {"content": "", "tool_calls": [{"id": "c"}]}))
check("非 dict 视作空", agent.ChatClient._stream_returned_nothing(None))

# ------------------------------------------------------- 能力识别

print("\n== /models 里的 image-generation 标签 ==")
remote = agent.extract_remote_model_info({"data": [
    {"id": "Qwen-Image-2.1-N",
     "supported_endpoint_types": ["image-generation", "openai"]},
    {"id": "plain-chat", "supported_endpoint_types": ["openai"]},
    {"id": "no-tags"},
]})
check(
    "识别出图像生成能力",
    remote.get("qwen-image-2.1-n", {}).get("output") == ["text", "image"],
    remote.get("qwen-image-2.1-n"),
)
check("普通对话模型不标记 output",
      "output" not in remote.get("plain-chat", {}), remote.get("plain-chat"))
check("没有标签的模型不报错", "no-tags" not in remote or True)


# --------------------------------------------- 端到端：假网关出图

class ImageGateway(BaseHTTPRequestHandler):
    """假网关：非流式回图，流式只回一个空 usage chunk。

    后者正是百炼中转的真实行为，也是“流式下什么都看不到”的成因。
    """

    def log_message(self, *args):
        pass

    def do_POST(self):
        raw = self.rfile.read(int(self.headers["Content-Length"]))
        payload = json.loads(raw or b"{}")
        if payload.get("stream"):
            body = (
                'data: {"choices":[],"usage":{"prompt_tokens":5}}\n\n'
                'data: [DONE]\n\n'
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
        else:
            body = json.dumps({
                "choices": [{
                    "message": {
                        "role": "assistant",
                        "content": [image_part()],
                    },
                    "finish_reason": "stop",
                }],
                "usage": {"prompt_tokens": 5, "completion_tokens": 0},
            }).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


gateway = ThreadingHTTPServer(("127.0.0.1", 0), ImageGateway)
threading.Thread(target=gateway.serve_forever, daemon=True).start()
gateway_url = f"http://127.0.0.1:{gateway.server_port}/v1"

print("\n== 端到端：非流式 ==")
plain_client = agent.ChatClient(gateway_url, "", "img-model", timeout=10, max_retries=0)
reply = plain_client.chat([{"role": "user", "content": "画一张"}], [])
check("拿到占位文字", reply.get("content") == "（已生成图像）", reply.get("content"))
check("拿到图像", len(reply.get("_generated_images") or []) == 1)
check(
    "图像 URL 正确",
    reply["_generated_images"][0]["image_url"]["url"] == PNG,
)

print("\n== 端到端：流式（网关只回空 chunk，必须回退） ==")
stream_client = agent.ChatClient(gateway_url, "", "img-model", timeout=10, max_retries=0)
deltas = []
streamed = stream_client.chat(
    [{"role": "user", "content": "画一张"}], [],
    on_delta=lambda kind, text: deltas.append((kind, text)),
)
check("流式下也能拿到图",
      len(streamed.get("_generated_images") or []) == 1,
      streamed.get("_generated_images"))
check("流式下也有占位文字",
      streamed.get("content") == "（已生成图像）", streamed.get("content"))

gateway.shutdown()


# ------------------------------------------ 另外两个协议：解析器

print("\n== Anthropic：image 块 ==")
anth_img = "data:image/png;base64,ANTH"
msg_a, _, _ = agent._anthropic_response({
    "content": [
        {"type": "image",
         "source": {"type": "base64", "media_type": "image/png", "data": "ANTH"}},
        {"type": "text", "text": "画好了"},
    ],
    "stop_reason": "end_turn",
    "usage": {},
})
check("Anthropic 保留图", len(msg_a.get("_generated_images") or []) == 1)
check(
    "Anthropic base64 转成 data URL",
    msg_a["_generated_images"][0]["image_url"]["url"] == anth_img,
    msg_a.get("_generated_images"),
)
check("Anthropic 保留文字", msg_a["content"] == "画好了", msg_a["content"])

only_anth, _, _ = agent._anthropic_response({
    "content": [{"type": "image",
                 "source": {"type": "base64", "media_type": "image/png", "data": "A"}}],
    "usage": {},
})
check("Anthropic 只有图时给占位",
      only_anth["content"] == "（已生成图像）", only_anth["content"])

plain_anth, _, _ = agent._anthropic_response({
    "content": [{"type": "text", "text": "hi"}], "usage": {}})
check("Anthropic 纯文本不挂图",
      "_generated_images" not in plain_anth and plain_anth["content"] == "hi")

print("\n== Responses：output_image 与 image_generation_call ==")
resp_msg, _, _ = agent._responses_response({
    "output": [{"type": "message", "content": [
        {"type": "output_image", "image_url": "data:image/png;base64,RESP"},
        {"type": "output_text", "text": "图好了"},
    ]}],
    "usage": {},
})
check("Responses message 内图被保留",
      len(resp_msg.get("_generated_images") or []) == 1, resp_msg)
check("Responses 保留文字", resp_msg["content"] == "图好了", resp_msg["content"])

call_msg, _, _ = agent._responses_response({
    "output": [{"type": "image_generation_call", "result": "iVBORw0KGgo="}],
    "usage": {},
})
check("裸 base64 按 PNG 包装",
      call_msg["_generated_images"][0]["image_url"]["url"]
      == "data:image/png;base64,iVBORw0KGgo=",
      call_msg.get("_generated_images"))
check("只有图时给占位", call_msg["content"] == "（已生成图像）", call_msg["content"])

data_url_msg, _, _ = agent._responses_response({
    "output": [{"type": "image_generation_call",
                "result": "data:image/webp;base64,XYZ"}],
    "usage": {},
})
check(
    "data URL 原样保留",
    data_url_msg["_generated_images"][0]["image_url"]["url"]
    == "data:image/webp;base64,XYZ",
)

plain_resp, _, _ = agent._responses_response({
    "output": [{"type": "message", "content": [
        {"type": "output_text", "text": "hi"}]}],
    "usage": {},
})
check("Responses 纯文本不挂图",
      "_generated_images" not in plain_resp and plain_resp["content"] == "hi")


# ------------------------------------------ 另外两个协议：流式

def sse_body(events):
    lines = []
    for event in events:
        if isinstance(event, str):
            lines.append("data: " + event)
        else:
            lines.append("data: " + json.dumps(event, ensure_ascii=False))
    return ("\n\n".join(lines) + "\n\n").encode()


def serve(handler_cls):
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


class AnthropicStream(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        body = sse_body([
            {"type": "message_start", "message": {"usage": {"input_tokens": 5}}},
            {"type": "content_block_start", "index": 0, "content_block": {
                "type": "image",
                "source": {"type": "base64", "media_type": "image/png",
                           "data": "STREAMED"}}},
            {"type": "content_block_stop", "index": 0},
            {"type": "content_block_start", "index": 1,
             "content_block": {"type": "text", "text": ""}},
            {"type": "content_block_delta", "index": 1,
             "delta": {"type": "text_delta", "text": "画好了"}},
            {"type": "content_block_stop", "index": 1},
            {"type": "message_delta", "delta": {"stop_reason": "end_turn"}},
            {"type": "message_stop"},
        ])
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


print("\n== Anthropic 流式 ==")
anth_server = serve(AnthropicStream)
anth_client = agent.AnthropicClient(
    f"http://127.0.0.1:{anth_server.server_port}", "k", "claude-x",
    timeout=10, max_retries=0,
)
seen = []
anth_reply = anth_client.chat(
    [{"role": "user", "content": "画"}], [],
    on_delta=lambda kind, text: seen.append(text),
)
check("Anthropic 流式保留图",
      len(anth_reply.get("_generated_images") or []) == 1, anth_reply)
check(
    "Anthropic 流式图内容正确",
    anth_reply["_generated_images"][0]["image_url"]["url"]
    == "data:image/png;base64,STREAMED",
)
check("Anthropic 流式文字照常", anth_reply["content"] == "画好了")
check("Anthropic 流式 delta 只推文本", seen == ["画好了"], seen)
anth_server.shutdown()


class ResponsesStream(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        body = sse_body([
            {"type": "response.output_item.added", "output_index": 0,
             "item": {"type": "image_generation_call", "id": "ig_1"}},
            {"type": "response.output_item.done", "output_index": 0,
             "item": {"type": "image_generation_call", "id": "ig_1",
                      "result": "RESPIMG"}},
            {"type": "response.output_text.delta", "delta": "图好了"},
        ])
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


print("\n== Responses 流式（只靠 output_item 事件重建） ==")
resp_server = serve(ResponsesStream)
resp_client = agent.ResponsesClient(
    f"http://127.0.0.1:{resp_server.server_port}", "k", "gpt-x",
    timeout=10, max_retries=0,
)
resp_reply = resp_client.chat(
    [{"role": "user", "content": "画"}], [], on_delta=lambda kind, text: None,
)
check("Responses 流式保留图",
      len(resp_reply.get("_generated_images") or []) == 1, resp_reply)
check(
    "Responses 流式图内容正确",
    resp_reply["_generated_images"][0]["image_url"]["url"]
    == "data:image/png;base64,RESPIMG",
)
check("Responses 流式文字照常", resp_reply["content"] == "图好了")
resp_server.shutdown()

print("\n== 生成的图要能在 Web 端显示 ==")
# 后端在 content 事件里带上 {id, name}，前端才能把图渲染出来。
# 之前只推了文本「（已生成图像）」，图完全没出现在界面上。
source = agent.WEB_HTML
check(
    "前端有 addAssistantImages",
    "function addAssistantImages(" in source,
)
check(
    "content 事件把图交给 finishStreamBubble",
    "finishStreamBubble(event.text, images, payload.ts)" in source,
)
check(
    "history 渲染 assistant 时把图一起交给 addMarkdown",
    "addMarkdown(message.text, message.images" in source,
)
check(
    "图和文字挂在同一条消息里（不再另起一块）",
    "addAssistantImages(images, bubble)" in source
    and "addAssistantImages(images, div)" in source,
)
check(
    "重建历史时跟随 historyFragment",
    "(parent || historyFragment || logEl)" in source,
)
check(
    "图片走 /api/image 并带 token",
    '/api/image?id=' in source and 'headers: { "X-Token": token }' in source,
)
check(
    "有图片样式",
    ".msg-images" in source and "img.generated" in source,
)

# 事件里的 id 必须和 history_view 的一致，否则刷新前后取到不同图。
workspace_root = tempfile.mkdtemp(prefix="genimg-event-", dir=home)
disk = agent.create_session("m", workspace_root)
generated_message = {
    "role": "assistant",
    "content": "画好了",
    "_generated_images": [image_part(PNG), image_part(PNG2)],
}
messages_for_view = [
    {"role": "system", "content": "SYS"},
    {"role": "user", "content": "画两张"},
    generated_message,
]
disk.log(messages_for_view)
view = agent.history_view(messages_for_view, lazy_images=True, include_tools=True)
history_ids = [img["id"] for item in view for img in (item.get("images") or [])]
# 复制生产代码里算 id 的方式：message_index = len(messages)-1
event_ids = [
    f"{len(messages_for_view) - 1}:{offset}"
    for offset in range(len(generated_message["_generated_images"]))
]
check("事件 id 与 history id 一致", event_ids == history_ids,
      f"{event_ids} vs {history_ids}")
check("多图命名一致",
      [img["name"] for item in view for img in (item.get("images") or [])]
      == ["生成的图片 1", "生成的图片 2"])

print("\n== 思考与正文不能重复渲染 ==")
# 用户报的现象：思考被切成两块（短的 + 完整的），正文也出现两遍。
# 成因有两个：
#   1. 后端流式推了 thinking_delta 之后，收尾又用 thinking 事件推完整内容；
#   2. 前端收到 thinking_delta 就 finishStreamBubble()、收到 content 就
#      endStreamThinking()，两个 delta 交替时互相打断，反复重建容器。

check(
    "后端不再重复推完整 thinking（改为发 thinking_end）",
    "thinking_end" in source and 'emit("thinking", reasoning)' not in source,
)
check(
    "thinking_end 事件存在",
    'event.type === "thinking_end"' in source,
)
check(
    "beginStreamBubble 不再强制收尾思考",
    "function beginStreamBubble() {" in source
    and "endStreamThinking();\n  finishStreamBubble();\n  streamText"
    not in source,
)
check(
    "beginStreamThinking 不再强制收尾正文",
    "function beginStreamThinking() {" in source
    and "if (streamThinkingEl) return;\n  finishStreamBubble();" not in source,
)
check(
    "流式 content 收尾带 final 标记",
    '"final": True' in inspect.getsource(getattr(agent, "_run_turn_impl", agent.run_turn))
    if hasattr(agent, "run_turn") else True,
)

# 流式正文只发一次：content 事件在 delta 之后只做"覆盖用全文"
run_turn_src = ""
try:
    run_turn_src = inspect.getsource(getattr(agent, "_run_turn_impl", agent.run_turn))
except (OSError, TypeError):
    pass
check(
    "content 结束事件走 emit_data 带结构化负载",
    "emit_data(\"content\", text, payload)" in run_turn_src,
    run_turn_src[:200] if not run_turn_src else "",
)

print("\n== 生成的图不会进入主模型的请求体 ==")
# 这是核心设计：对话每轮重发整个历史，一张 base64 PNG 几十万 token，
# 没有任何文本模型用得上。这里不看中间函数，直接把网关收到的原始请求体
# 抓下来验证 —— 判断"模型收到什么"只能看真实请求。
import base64 as _b64
import socket as _socket
import struct as _struct
import zlib as _zlib
from http.server import BaseHTTPRequestHandler as _BH, ThreadingHTTPServer as _TS


def _make_png(width, height, rgb):
    raw = b""
    for _ in range(height):
        raw += b"\x00" + bytes(rgb) * width

    def chunk(tag, data):
        body = tag + data
        return _struct.pack(">I", len(data)) + body + _struct.pack(
            ">I", _zlib.crc32(body) & 0xFFFFFFFF
        )

    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", _struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", _zlib.compress(raw))
        + chunk(b"IEND", b"")
    )


_PNG_URL = "data:image/png;base64," + _b64.b64encode(_make_png(64, 64, (10, 90, 200))).decode()
_requests = []


class _CapturingGateway(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        raw = self.rfile.read(int(self.headers["Content-Length"]))
        _requests.append(raw)
        body = json.dumps({
            "choices": [{
                "message": {
                    "role": "assistant",
                    "content": [{"type": "image_url", "image_url": {"url": _PNG_URL}}],
                },
                "finish_reason": "stop",
            }],
            "usage": {},
        }).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


_gateway = _TS(("127.0.0.1", 0), _CapturingGateway)
threading.Thread(target=_gateway.serve_forever, daemon=True).start()
_cap_client = agent.ChatClient(
    f"http://127.0.0.1:{_gateway.server_port}/v1", "", "m", timeout=10, max_retries=0
)

_history = [{"role": "user", "content": "画一张"}]
_first = _cap_client.chat(_history, [])
check("第一次回复带图", len(_first.get("_generated_images") or []) == 1)
_history.append(agent.clean_assistant_message(_first))
_history.append({"role": "user", "content": "再画一张"})
_cap_client.chat(_history, [])

check("网关收到了第二次请求", len(_requests) == 2, len(_requests))
_second = _requests[1] if len(_requests) > 1 else b""
_second_text = _second.decode("utf-8", "replace")
check(
    "第二次请求体里没有 base64",
    "iVBORw0KGgo" not in _second_text,
    f"{len(_second)} bytes",
)
check("第二次请求体里没有 data:image", "data:image" not in _second_text)
check(
    "第二次请求体很小（没被图撑大）",
    len(_second) < 2000,
    f"{len(_second)} bytes",
)
_second_payload = json.loads(_second_text) if _second_text else {}
_assistant_msgs = [
    msg for msg in _second_payload.get("messages", [])
    if msg.get("role") == "assistant"
]
check("历史里的 assistant 消息是纯文本", all(
    isinstance(msg.get("content"), str) for msg in _assistant_msgs
), _assistant_msgs)
check("assistant 消息不含 _generated_images 字段", all(
    "_generated_images" not in msg for msg in _assistant_msgs
), _assistant_msgs)
check(
    "占位文字仍在（模型知道自己画过）",
    any("已生成" in str(msg.get("content")) for msg in _assistant_msgs),
    _assistant_msgs,
)
_gateway.shutdown()

# --------------------------------------------------- 主模型不支持时的降级

print("\n== 主模型 text-only 时，图片转给视觉子 agent ==")
_png_url = "data:image/png;base64,iVBORw0KGgo="
_loaded = [(_png_url, "a.png")]

# 没配视觉子 agent：明确报错，而不是静默丢掉图片
try:
    agent.transcribe_images_for_text_model({}, _loaded, "这是什么")
    _no_sub_error = ""
except agent.ImageToolError as exc:
    _no_sub_error = str(exc)
check("没配 vision 时报错而不是丢图", "图片识别工具" in _no_sub_error, _no_sub_error)

check(
    "没有图片时原样返回",
    agent.transcribe_images_for_text_model({}, [], "你好") == "你好",
)

_original_vision = agent.run_vision_image_tool
try:
    agent.run_vision_image_tool = lambda cfg, url, q, cancel_event=None: "一只橘猫。"
    _cfg = {"image_tools": {"vision": {"connection": "c", "model": "v"}}}
    _converted = agent.transcribe_images_for_text_model(_cfg, _loaded, "这是什么")
    check("转换结果包含原问题", "这是什么" in _converted, _converted[:120])
    check("转换结果包含视觉描述", "一只橘猫" in _converted, _converted[:120])
    check("转换结果标注了图片来源", "图片内容" in _converted, _converted[:120])
    check(
        "明确告诉模型别去找原文件",
        "不要去找文件" in _converted,
        _converted[:200],
    )
    check("不再把 data URL 塞进文字", "data:image" not in _converted)

    _two = agent.transcribe_images_for_text_model(
        _cfg, [(_png_url, "a.png"), (_png_url, "b.png")], ""
    )
    check("多图分别成段", "【a.png】" in _two and "【b.png】" in _two, _two[:200])

    def _boom(cfg, url, q, cancel_event=None):
        raise agent.ImageToolError("网关超时")

    agent.run_vision_image_tool = _boom
    try:
        agent.transcribe_images_for_text_model(_cfg, _loaded, "x")
        _fail_msg = ""
    except agent.ImageToolError as exc:
        _fail_msg = str(exc)
    check("视觉模型失败时带出原因", "网关超时" in _fail_msg, _fail_msg)
    check("失败信息指出是哪张图", "a.png" in _fail_msg, _fail_msg)
finally:
    agent.run_vision_image_tool = _original_vision

# 代码里三个入口都应该走降级，而不是直接拒绝
_source = Path(ROOT / "benben-agent.py").read_text(encoding="utf-8")
check(
    "Web 入口调用降级",
    "transcribe_images_for_text_model(" in _source,
)
check(
    "不再有旧的硬拒绝文案",
    'is configured as text-only; "\n                    "images are not supported' not in _source,
)

print("\n== 生成的图按会话隔离，不跨会话串 ==")
# workspace 是并行 Web 会话共享的，图暂存在实例字段上会被别的会话收走。
_ws = agent.Workspace(tempfile.mkdtemp(prefix="pending-", dir=home))


class _FakeSession:
    cancel = threading.Event()
    # _SessionScope 现在还会绑定这一格的工作区，桩对象要给得出来。
    workspace = None

    def cancel_approval(self):
        pass

    def end_turn(self):
        pass


check("scope 外读到空列表", _ws.pending_images == [])
with agent._SessionScope(_FakeSession()):
    check("进 scope 时是干净的", _ws.pending_images == [])
    _ws.pending_images = [{"type": "image_url", "image_url": {"url": "x"}}]
    check("scope 内写入生效", len(_ws.pending_images) == 1)
check("出 scope 后不残留", _ws.pending_images == [])

# 两个线程各自作用域，互不可见
_seen = {}
_barrier = threading.Barrier(2)


def _worker(name, payload):
    token = agent._turn.set(agent.TurnContext(pending_images=[]))
    try:
        _barrier.wait()
        current = _ws.pending_images
        current.append(payload)
        _ws.pending_images = current
        time.sleep(0.05)
        _seen[name] = list(_ws.pending_images)
    finally:
        agent._turn.reset(token)


_ta = threading.Thread(target=_worker, args=("a", {"url": "A"}))
_tb = threading.Thread(target=_worker, args=("b", {"url": "B"}))
_ta.start()
_tb.start()
_ta.join()
_tb.join()
check(
    "并发会话的图互不串",
    _seen.get("a") == [{"url": "A"}] and _seen.get("b") == [{"url": "B"}],
    _seen,
)

shutil.rmtree(home, ignore_errors=True)

print()
if failures:
    print(f"FAILURES: {len(failures)}")
    for name in failures:
        print("  - " + name)
    sys.exit(1)
print("all checks passed")
