#!/usr/bin/env python3
"""真模型验证：让 agent 用 generate_image 编辑一张已有的图。

跑法（需要真实凭据）：BENBEN_LIVE_LLM=1 python3 tests/manual_image_edit_llm.py
没设环境变量时直接跳过。

判定不靠"模型说了什么"，而是看输出图的像素：输入是左红右蓝，
编辑要求"保持左右配色，中间加白点"。如果模型真的用了输入图，
输出的左右两半仍应是红/蓝；如果它忽略了输入图，两半会是别的颜色。
"""
import base64
import json
import os
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zlib

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
AGENT = os.path.join(ROOT, "benben-agent.py")

failures = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else f" {detail}"))
    if not cond:
        failures.append(name)


def make_half_png(path, width=512):
    """左半红、右半蓝的 PNG，用来判断模型有没有看输入图。"""
    height = width
    raw = b"".join(
        b"\x00"
        + b"".join(
            bytes((220, 30, 40)) if x < width // 2 else bytes((30, 60, 220))
            for x in range(width)
        )
        for _ in range(height)
    )

    def chunk(tag, data):
        body = struct.pack(">I", len(data)) + tag + data
        return body + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    png = (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw, 9))
        + chunk(b"IEND", b"")
    )
    with open(path, "wb") as handle:
        handle.write(png)


def halves(path):
    """Average colour of the left and right half, for judging the result."""
    raw = open(path, "rb").read()
    pos = 8
    width = height = None
    idat = b""
    colour_type = None
    while pos < len(raw):
        length = struct.unpack(">I", raw[pos:pos + 4])[0]
        tag = raw[pos + 4:pos + 8]
        data = raw[pos + 8:pos + 8 + length]
        if tag == b"IHDR":
            width, height, _depth, colour_type = struct.unpack(">IIBB", data[:10])
        elif tag == b"IDAT":
            idat += data
        elif tag == b"IEND":
            break
        pos += 12 + length
    channels = 3 if colour_type == 2 else 4
    decoded = zlib.decompress(idat)
    stride = width * channels

    def avg(start, end):
        rs = gs = bs = n = 0
        previous = bytearray(stride)
        offset = 0
        for y in range(height):
            filter_type = decoded[offset]
            offset += 1
            line = bytearray(decoded[offset:offset + stride])
            offset += stride
            if filter_type == 1:
                for i in range(channels, stride):
                    line[i] = (line[i] + line[i - channels]) & 255
            elif filter_type == 2:
                for i in range(stride):
                    line[i] = (line[i] + previous[i]) & 255
            elif filter_type == 3:
                for i in range(stride):
                    a = line[i - channels] if i >= channels else 0
                    line[i] = (line[i] + ((a + previous[i]) >> 1)) & 255
            elif filter_type == 4:
                for i in range(stride):
                    a = line[i - channels] if i >= channels else 0
                    b = previous[i]
                    c = previous[i - channels] if i >= channels else 0
                    p = a + b - c
                    pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                    pr = a if (pa <= pb and pa <= pc) else (b if pb <= pc else c)
                    line[i] = (line[i] + pr) & 255
            if y % 16 == 0:
                for x in range(start, min(end, width), 8):
                    o = x * channels
                    rs += line[o]
                    gs += line[o + 1]
                    bs += line[o + 2]
                    n += 1
            previous = line
        return (rs // n, gs // n, bs // n) if n else (0, 0, 0)

    return {"size": (width, height), "left": avg(0, width // 2), "right": avg(width // 2, width)}


def reddish(rgb):
    r, g, b = rgb
    return r > 140 and g < 110 and b < 110


def bluish(rgb):
    r, g, b = rgb
    return b > 140 and r < 110


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def call(base, path, payload=None, timeout=600):
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        base + path, data=data,
        headers={"Content-Type": "application/json"},
        method="POST" if data is not None else "GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        return {"_http_error": exc.code, "_body": exc.read().decode("utf-8", "replace")[:800]}
    try:
        return json.loads(body)
    except json.JSONDecodeError:
        return {"_raw": body}


def main():
    if not os.environ.get("BENBEN_LIVE_LLM"):
        print("skip: 需要真实模型；设 BENBEN_LIVE_LLM=1 才跑")
        return 0
    real_config = os.path.expanduser("~/.benben-agent/config.json")
    if not os.path.exists(real_config):
        print("skip: no real config")
        return 0

    home = tempfile.mkdtemp(prefix="imgedit-home-")
    os.makedirs(os.path.join(home, ".benben-agent"), exist_ok=True)
    shutil.copy(real_config, os.path.join(home, ".benben-agent", "config.json"))
    workspace = tempfile.mkdtemp(prefix="imgedit-ws-")
    source = os.path.join(workspace, "half.png")
    make_half_png(source)

    port = free_port()
    base = f"http://127.0.0.1:{port}"
    proc = subprocess.Popen(
        [sys.executable, AGENT, "--web", "--port", str(port), "--host", "127.0.0.1",
         "--cwd", workspace, "--no-confirm"],
        cwd=ROOT, env=dict(os.environ, HOME=home),
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
    )
    try:
        deadline = time.time() + 40
        while time.time() < deadline:
            try:
                urllib.request.urlopen(base + "/api/health", timeout=2)
                break
            except Exception:
                time.sleep(0.3)
        else:
            print("server did not start")
            print(proc.stdout.read().decode("utf-8", "replace")[-2000:])
            return 1

        session = call(base, "/api/new", {"workspace": workspace})["session"]
        reply = call(base, "/api/chat", {
            "session": session,
            "message": (
                f"用 generate_image 编辑 {source}："
                "保持左右两半的红蓝配色完全不变，只在正中间加一个白色圆点。"
                "把图片路径作为 images 参数传进去。"
            ),
        }, timeout=600)
        text = json.dumps(reply, ensure_ascii=False)[:600]
        check("turn succeeded", reply.get("ok") is True, text)
        check("model actually called generate_image", "generate_image" in json.dumps(reply, ensure_ascii=False), text)

        # 找出这一轮生成的图（服务端落盘到 IMAGES_DIR）
        images_dir = os.path.join(home, ".benben-agent", "images")
        produced = []
        for root_dir, _dirs, files in os.walk(images_dir):
            for name in files:
                if name.endswith((".png", ".jpg", ".jpeg", ".webp")):
                    produced.append(os.path.join(root_dir, name))
        check("an image was produced", bool(produced), images_dir)
        if produced:
            newest = max(produced, key=os.path.getmtime)
            result = halves(newest)
            print("   输入 :", {"left": (220, 30, 40), "right": (30, 60, 220)})
            print("   输出 :", result)
            check(
                "编辑保留了输入的左半红色",
                reddish(result["left"]),
                result["left"],
            )
            check(
                "编辑保留了输入的右半蓝色",
                bluish(result["right"]),
                result["right"],
            )
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
        for path in (home, workspace):
            shutil.rmtree(path, ignore_errors=True)

    print()
    if failures:
        print("FAILED:", ", ".join(failures))
        return 1
    print("image edit with a real model passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
