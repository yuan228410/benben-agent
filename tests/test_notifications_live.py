"""完成通知的开关实时生效：改完不用重启，下一轮结束就按新设置走。

覆盖三件事（都是真的跑起 Web 服务 + 假模型 + 假 notify-send 的端到端）：

  1. 打开 enabled 并把 min_seconds 调到 0 → 一轮结束写 notifications.jsonl，
     desktop=false 时不调 notify-send；
  2. 只把 desktop 改成 true → 紧接着的一轮（同一个会话、同一台服务器）就调
     notify-send 了，`applied` 里有 notifications、`restart_required` 里没有；
  3. 关掉 enabled → 下一轮既不写日志也不弹桌面通知；再打开又立刻恢复。

Run: python3 tests/test_notifications_live.py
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
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

AGENT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "benben-agent.py")
failures = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else f"  {detail}"))
    if not cond:
        failures.append(name)


class ModelHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        body = json.dumps({
            "choices": [{"message": {"role": "assistant", "content": "ok"},
                         "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1},
        }).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


model = ThreadingHTTPServer(("127.0.0.1", 0), ModelHandler)
threading.Thread(target=model.serve_forever, daemon=True).start()
model_base = f"http://127.0.0.1:{model.server_port}/v1"

home = tempfile.mkdtemp(prefix="notify-live-")
workspace = os.path.join(home, "ws")
os.makedirs(workspace)
config_path = os.path.join(home, "config.json")
with open(config_path, "w", encoding="utf-8") as handle:
    json.dump({
        "version": 2, "active": "test",
        "connections": {"test": {
            "provider": "custom", "base_url": model_base,
            "api_format": "openai-chat-completions", "model": "m1",
            "api_key": "sk-test",
        }},
        "defaults": {"stream": False, "confirm": False},
    }, handle)

# 假的 notify-send：只把参数记到文件，不真弹窗（也别在 CI 上弹到人脸上）。
bin_dir = os.path.join(home, "bin")
os.makedirs(bin_dir)
notify_log = os.path.join(home, "notify-send.log")
# 假的提示音播放器：Linux 上声音是另起的子进程（canberra-gtk-play / paplay /
# aplay），都把参数记到同一个文件，既不会被真播，也能验证声音到底响没响。
sound_log = os.path.join(home, "sound.log")

def write_stub(name, log_path):
    path = os.path.join(bin_dir, name)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write("#!/bin/sh\nprintf '%s\\n' \"$*\" >> " + log_path + "\n")
    os.chmod(path, 0o755)

write_stub("notify-send", notify_log)
for _player in ("canberra-gtk-play", "paplay", "aplay"):
    write_stub(_player, sound_log)

log_path = os.path.join(home, "web.log")
log_handle = open(log_path, "w+", encoding="utf-8")
env = dict(os.environ, HOME=home, BENBEN_CONFIG=config_path,
           PATH=bin_dir + os.pathsep + os.environ["PATH"])
process = subprocess.Popen(
    [sys.executable, AGENT, "--web", "--web-token", "--port", "0",
     "--config", config_path, "--cwd", workspace, "-m", "m1"],
    stdout=log_handle, stderr=log_handle, text=True, env=env)

url = None
for _ in range(150):
    log_handle.flush()
    match = re.search(r"http://\S+\?token=[\w-]+", open(log_path, encoding="utf-8").read())
    if match:
        url = match.group(0)
        break
    if process.poll() is not None:
        break
    time.sleep(0.1)
check("server started", url is not None, open(log_path, encoding="utf-8").read()[-600:])

notes_file = os.path.join(home, ".benben-agent", "notifications.jsonl")


def lines_of(path):
    if not os.path.exists(path):
        return 0
    return sum(1 for line in open(path, encoding="utf-8") if line.strip())


def wait_until(predicate, timeout=3.0, interval=0.05):
    """等条件成立；桌面通知是异步子进程，桩脚本写日志晚于 /api/chat 返回。"""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()


try:
    if url:
        token = url.rsplit("token=", 1)[1]
        base = url.split("?", 1)[0].rstrip("/")

        def api(path, body=None):
            data = json.dumps(body).encode() if body is not None else None
            req = urllib.request.Request(
                base + path, data=data,
                headers={"Content-Type": "application/json", "X-Token": token},
                method="POST" if body is not None else "GET")
            with urllib.request.urlopen(req, timeout=60) as resp:
                return json.loads(resp.read().decode() or "{}")

        session = api("/api/new", {"workspace": workspace})["session"]

        # 1) enabled + min_seconds=0：只写日志，不弹桌面
        res = api("/api/settings", {"defaults": {"notifications": {
            "enabled": True, "desktop": False, "min_seconds": 0}}})
        check("第一步 applied 含 notifications", "notifications" in res.get("applied", []), res.get("applied"))
        check("第一步不需要重启", "notifications" not in res.get("restart_required", []), res.get("restart_required"))
        check("第一轮完成", api("/api/chat", {"session": session, "message": "hi"}).get("ok") is True)
        check("enabled 时写了通知日志", lines_of(notes_file) == 1, lines_of(notes_file))
        # 反面断言也要等一小段时间：上一轮的截获进程可能还没落完盘。
        check("desktop=false 时没调 notify-send", not wait_until(lambda: lines_of(notify_log) > 0, 0.4), lines_of(notify_log))

        # 2) 只把 desktop 改成 true：下一轮立刻走桌面通知
        res = api("/api/settings", {"defaults": {"notifications": {"desktop": True}}})
        check("第二步 applied 含 notifications", "notifications" in res.get("applied", []), res.get("applied"))
        check("第二轮完成", api("/api/chat", {"session": session, "message": "hi again"}).get("ok") is True)
        check("desktop=true 立刻就调了 notify-send", wait_until(lambda: lines_of(notify_log) >= 1), lines_of(notify_log))
        check("日志也继续写", lines_of(notes_file) == 2, lines_of(notes_file))
        # 提示音默认开：Linux 上会另起一个播放器子进程
        if sys.platform.startswith("linux"):
            check("sound 默认开时响了提示音", wait_until(lambda: lines_of(sound_log) >= 1), lines_of(sound_log))

        # 2b) 关提示音（只改 sound）：下一轮只发通知、不响
        before_sound = lines_of(sound_log)
        res = api("/api/settings", {"defaults": {"notifications": {"sound": False}}})
        check("2b applied 含 notifications", "notifications" in res.get("applied", []), res.get("applied"))
        check("2b 不需要重启", "notifications" not in res.get("restart_required", []), res.get("restart_required"))
        check("2b 轮完成", api("/api/chat", {"session": session, "message": "quiet"}).get("ok") is True)
        if sys.platform.startswith("linux"):
            check("sound=false 后不再响", not wait_until(lambda: lines_of(sound_log) > before_sound, 0.4), lines_of(sound_log))
        check("sound=false 仍然发通知", wait_until(lambda: lines_of(notify_log) >= 2), lines_of(notify_log))
        api("/api/settings", {"defaults": {"notifications": {"sound": True}}})
        api("/api/chat", {"session": session, "message": "loud again"})
        if sys.platform.startswith("linux"):
            check("重新开提示音又响了", wait_until(lambda: lines_of(sound_log) > before_sound), lines_of(sound_log))

        # 3) 关 enabled：不再写、不再弹；再开立刻恢复
        before_notes, before_desktop = lines_of(notes_file), lines_of(notify_log)
        res = api("/api/settings", {"defaults": {"notifications": {"enabled": False}}})
        check("第三步 applied 含 notifications", "notifications" in res.get("applied", []), res.get("applied"))
        check("第三轮完成", api("/api/chat", {"session": session, "message": "hi third"}).get("ok") is True)
        check("enabled=false 后不再写日志", lines_of(notes_file) == before_notes, lines_of(notes_file))
        check("enabled=false 后不再弹桌面通知", not wait_until(lambda: lines_of(notify_log) > before_desktop, 0.4), lines_of(notify_log))
        api("/api/settings", {"defaults": {"notifications": {"enabled": True}}})
        api("/api/chat", {"session": session, "message": "hi fourth"})
        check("重新打开后立刻恢复写日志", wait_until(lambda: lines_of(notes_file) == before_notes + 1), lines_of(notes_file))
finally:
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
    model.shutdown()
    shutil.rmtree(home, ignore_errors=True)

print()
if failures:
    print(f"FAILURES: {len(failures)}")
    for name in failures:
        print("  - " + name)
    sys.exit(1)
print("all live notification checks passed")
