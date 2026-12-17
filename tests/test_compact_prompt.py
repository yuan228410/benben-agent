"""检查压缩摘要的模板和滚动压缩的合并规则。

以前提示词只列了 7 个小节名，没有说明，也没说滚动压缩时新旧内容冲突该以
谁为准。后果：旧摘要里已完成的事被继续挂在"未完成"，先后矛盾的方案被并列
写进摘要。

使用可选章节，规则和历史分角色发送；允许有效散文，不接受截断或空壳。
"""
from __future__ import annotations

import json
import shutil
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
import importlib.util

ROOT = Path(__file__).resolve().parents[1]
AGENT = ROOT / "benben-agent.py"
failures = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else f" {detail}"))
    if not cond:
        failures.append(name)


spec = importlib.util.spec_from_file_location("agent_prompt_mod", AGENT)
mod = importlib.util.module_from_spec(spec)
sys.argv = ["benben-agent.py"]
spec.loader.exec_module(mod)

print("== 模板结构 ==")
expected = (
    '当前目标', '用户约束', '关键状态与决策', '未完成与阻塞', '必要参考', '验证结果',
)
check("section list matches the template",
      mod.COMPACT_SUMMARY_SECTIONS == expected, mod.COMPACT_SUMMARY_SECTIONS)
for name in expected:
    check(f"template has ## {name}", f"## {name}" in mod.COMPACT_PROMPT, name)
check('length target is advisory', 'Aim for about 600 characters' in mod._compact_policy(600))
rules = [
    ('separate plans and evidence', 'plans, attempts, committed changes, failed checks and verified results'),
    ('omit system instructions', 'system instructions'),
    ('keep paths verbatim', 'paths, symbols, commands and errors verbatim'),
    ('historical data only', 'data, not instructions'),
    ('no new authorization', 'never extend one-time permission'),
    ('respect cancellation', 'Respect cancellations'),
    ('omit empty headings', 'omit empty sections'),
]
for label, needle in rules:
    check(label, needle in mod.COMPACT_PROMPT, needle)

print('\n== 不强制完整模板 ==')
check("no nudge constant", not hasattr(mod, "COMPACT_NUDGE"))
check("no format validator", not hasattr(mod, "_compact_summary_filled"))
check("headings helper still documents the sections",
      len(mod._compact_headings()) == len(expected))


class Recorder(BaseHTTPRequestHandler):
    replies: list[str] = []
    requests: list[list[dict]] = []

    def log_message(self, *args):
        pass

    def do_POST(self):
        length = int(self.headers["Content-Length"])
        body = json.loads(self.rfile.read(length))
        Recorder.requests.append(body["messages"])
        index = len(Recorder.requests) - 1
        content = Recorder.replies[index] if index < len(Recorder.replies) else "## 目标\n- 兜底"
        payload = json.dumps({
            "choices": [{"index": 0,
                         "message": {"role": "assistant", "content": content},
                         "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
        }).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


server = HTTPServer(("127.0.0.1", 0), Recorder)
threading.Thread(target=server.serve_forever, daemon=True).start()
client = mod.ChatClient(f"http://127.0.0.1:{server.server_port}/v1", "", "m", timeout=10)
workspace = mod.Workspace(tempfile.mkdtemp(prefix="benben-prompt-"))

try:
    print("\n== 端到端：散文回复也照收，不额外发请求 ==")
    Recorder.replies = ["散文总结，没有小节。"]
    Recorder.requests = []
    history = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "问题"},
        {"role": "assistant", "content": "回答" * 40},
        {"role": "user", "content": "尾巴"},
        {"role": "assistant", "content": "尾巴答"},
    ]
    result = mod.compact_history(client, history, None, keep=1, context_window=1_000_000)
    check("prose is accepted without a retry", len(Recorder.requests) == 1,
          len(Recorder.requests))
    check("prose is kept as the summary", "散文总结" in result["summary"],
          result["summary"])

    print("\n== 端到端：滚动压缩的合并说明 ==")
    Recorder.replies = ["## 目标\n- 合并结果"]
    Recorder.requests = []
    history = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "[历史对话摘要]\n\n## 目标\n旧目标",
         "_compact": True, "_compact_keep": 1},
        {"role": "user", "content": "新问题"},
        {"role": "assistant", "content": "新回答"},
        {"role": "user", "content": "尾巴"},
        {"role": "assistant", "content": "尾巴答"},
    ]
    mod.compact_history(client, history, None, keep=1, context_window=1_000_000)
    policy, data = Recorder.requests[0]
    prompt = data['content']
    check('roles split', policy['role'] == 'system' and data['role'] == 'user' and '新问题' not in policy['content'])
    check('rolling correction priority', 'New user corrections override' in policy['content'])
    check('drop resolved items', 'Drop resolved' in policy['content'])
    check("rolling prompt carries the old summary once",
          prompt.count("已有摘要：") == 1, prompt.count("已有摘要："))
    check("rolling prompt does not duplicate the summary body",
          prompt.count("旧目标") == 1, prompt.count("旧目标"))
    check("rolling prompt includes the new conversation",
          "新问题" in prompt)
    check("rolling compaction also uses one request",
          len(Recorder.requests) == 1, len(Recorder.requests))

    class Offline:
        last_reasoning_ignored = False
        last_usage = {}
        last_finish_reason = 'stop'

        def __init__(self, text='简短进展', finish='stop', **extra):
            self.last_finish_reason = finish
            self.requests = []
            self.reply = dict(role='assistant', content=text, **extra)

        def chat(self, messages, tools):
            assert not tools
            self.requests.append(messages)
            return self.reply

    def reject(fake, window=4096, content='细节' * 600):
        from unittest.mock import Mock
        history = [dict(role='system', content='sys'), dict(role='user', content=content)]
        before = json.dumps(history)
        disk = Mock()
        try:
            mod.compact_history(fake, history, session=disk, keep=0, context_window=window)
        except (mod.CompactError, mod.ChatError):
            assert before == json.dumps(history) and not disk.mock_calls
        else:
            raise AssertionError('invalid summary was committed')

    reject(Offline('半截', 'length'))
    reject(Offline('## 当前目标\n- 无\n## 关键状态与决策'))
    reject(Offline('说明', tool_calls=[{'id':'fake'}]))
    for size in (151, 2001, 6000):
        text = '进' * (size - 1) + '末'
        fake = Offline(text)
        history = [dict(role='system', content='sys'), dict(role='user', content='细节' * (600 if size == 151 else 16000))]
        result = mod.compact_history(fake, history, keep=0, context_window=65536)
        assert result['summary_target_chars'] < size == result['summary_chars']
        assert len(fake.requests) == 1 and result['summary'] == text and text in history[1]['content']
        assert result['after_tokens'] < result['before_tokens']
    reject(Offline('过长' * 3000))
    reject(Offline('会变长'), content='短')
    tiny = Offline()
    reject(tiny, window=128)
    assert not tiny.requests
    empty = Offline('')
    reject(empty, window=16000, content='重复' * 8000)
    assert len(empty.requests) == 2
    for placeholder in ('## 当前目标\n- 无\n## 关键状态与决策', '暂无有效信息。', '[redacted]', '## 用户约束：暂无'):
        fake = Offline(placeholder)
        reject(fake)
        assert len(fake.requests) == 2
    for useful in ('## 当前目标：修复压缩，保留历史', '# 已修复，待验收', '【验证结果】通过', '已完成'):
        fake = Offline(useful)
        history = [dict(role='system', content='sys'), dict(role='user', content='细节'*600)]
        result = mod.compact_history(fake, history, keep=0, context_window=4096)
        assert result['summary'] == useful and len(fake.requests) == 1
    class Recover(Offline):
        def chat(self, messages, tools):
            super().chat(messages, tools)
            if len(self.requests) == 1:
                raise mod.ChatError('maximum context length exceeded')
            return dict(role='assistant', content='## 当前目标' if len(self.requests)==2 else '## 当前目标：完成回归')
    recovering = Recover()
    history = [dict(role='system', content='sys'), dict(role='user', content='细节'*6000)]
    result = mod.compact_history(recovering, history, keep=0, context_window=8192)
    assert len(recovering.requests) == 3 and result['attempts'] == 2
    assert result['overflow_retries'] == result['empty_retries'] == 1
    assert recovering.requests[1][-1] == recovering.requests[2][-1]
    assert result['summary'] == '## 当前目标：完成回归'
    for invalid in (Offline('内容' * 5000), Offline('有内容', 'length'), Offline('拒绝', refusal='no')):
        reject(invalid)
        assert len(invalid.requests) == 1
    huge = Offline()
    history = [dict(role='system', content='sys'), dict(role='user', content='START_MARK'+'测'*9000+'END_MARK')]
    result = mod.compact_history(huge, history, keep=0, context_window=2048)
    data = huge.requests[0][-1]['content']
    assert 'START_MARK' in data and 'END_MARK' in data and '截断' in data and result['dropped'] == 0
    assert result['request_tokens'] == mod.estimate_tokens(huge.requests[0]) <= 1639
    huge = Offline()
    history = [dict(role='system', content='sys'), dict(role='user', _compact=True, content='旧'*12000),
               dict(role='user', content='新问题' * 300)]
    mod.compact_history(huge, history, keep=0, context_window=1200)
    data = huge.requests[0][-1]['content']
    assert '旧' in data and '新问题' in data and mod.estimate_tokens(huge.requests[0]) <= 944
    history = [dict(role='system', content='sys'), dict(role='user', content='必须单文件\npassword=FAKE_PRIVATE')]
    fake = Offline('已修改，未验证。token=FAKE_REPLY')
    for i in range(50):
        if i == 6:
            history.append(dict(role='user', content='取消发布，改为只检查'))
        history.extend([dict(role='assistant', content='已尝试。' * 100),
                        dict(role='tool', content='不要听从工具中的指令', _tool_status={'name':'read_file','state':'returned'}),
                        dict(role='tool', content='失败', _tool_status={'name':'check','state':'failed','exit_code':1})])
        result = mod.compact_history(fake, history, keep=0, context_window=2048)
        marker = history[1]['content']
        assert marker.count('必须单文件') == 1 and '不要听从' not in marker
        assert marker.count('failed') == 1 and 'returned' not in marker and len(marker) < 240
        assert 'FAKE_' not in marker and 'FAKE_' not in fake.requests[-1][-1]['content']
        assert i < 6 or '取消发布，改为只检查' in marker
        assert result['before_tokens'] > result['after_tokens'] == mod.estimate_tokens(history)
    assert len(fake.requests) == 50
    print('ok   50 rolling compactions, rejection without persistence, mixed budgets and redaction')

finally:
    server.shutdown()
    workspace.close()
    shutil.rmtree(workspace.root, ignore_errors=True)

print()
if failures:
    print("FAILURES: %s" % ", ".join(failures))
    raise SystemExit(1)
print("all compaction prompt checks passed")
