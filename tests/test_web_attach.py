#!/usr/bin/env python3
"""回合事件订阅（/api/chat/attach）的测试。

背景：回合是 POST /api/chat/stream 的响应流。页面刷新或浏览器重启后那条
流随旧页面消失，而服务端还在跑——不挂新的通道上去，屏幕上的历史就冻在
刷新那一刻，得等下一轮或再刷一次才看得到结果。

这些测试盯的是「挂上去」这件事本身的正确性，不是 UI：
- 回合在跑才订阅得上，跑完返回 None（端点会补一条 done）
- publish 绝不能在回合线程上阻塞（订阅端 socket 慢会拖死整轮对话）
- 慢订阅端被踢掉，不影响其他订阅端
- 队列有界，泄不出去
- 事件真的能送到订阅端
- do_GET 里没有把 lock 之类名字遮蔽成局部变量的低级错误

Run: python3 tests/test_web_attach.py
"""
import importlib.util
import os
import sys
import tempfile
from types import SimpleNamespace
import threading
import time

_tmp_home = tempfile.mkdtemp(prefix="attach-test-")
os.environ["HOME"] = _tmp_home

_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
spec = importlib.util.spec_from_file_location(
    "ba", os.path.join(_root, "benben-agent.py")
)
ba = importlib.util.module_from_spec(spec)
sys.modules["ba"] = ba
spec.loader.exec_module(ba)

failures = []  # type: list


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else f" {detail}"))
    if not cond:
        failures.append(name)


def make_session(active=True):
    """A WebSession with just the fields the fan-out code touches."""
    session = ba.WebSession.__new__(ba.WebSession)
    session._lock = threading.RLock()
    session._subscribers = []
    session._active = active
    return session


# ---------------------------------------------------------------------------
# 追加和系统提示更新不能让已有分页失效；压缩后自动取得新页。
paged = make_session(False)
paged._messages_revision = 1
paged._messages = [{'role':'user','content':str(i)} for i in range(371)]
sizes = []
indices = []
end = None
version = paged.history_page()['page']['version']
while True:
    data = paged.history_page(end, version)
    sizes.append(len(data['messages']))
    indices[:0] = [m['message_index'] for m in data['messages']]
    end = data['page']['start']
    if not end:
        break
assert sizes == [150, 150, 71]
assert indices == list(range(371))
paged._messages.extend([{'role':'user','content':'追加'}, {'role':'assistant','content':'回复'}])
paged._messages_revision += 1
paged.replace_system_message({'role':'system','content':'更新系统提示'})
restored = paged.history_page(371, version)
assert [m['message_index'] for m in restored['messages']] == list(range(221, 371))
older = paged.history_page(221, version)
assert not older['page']['reset'] and older['page']['start'] == 71
assert [m['message_index'] for m in older['messages']] == list(range(71, 221))
paged._messages[1:170] = [{'role':'user','content':'摘要', '_compact':True}]
changed = paged.history_page(10, version)
assert changed['page']['reset'] and changed['page']['end'] == len(paged._messages)
assert not paged.history_page(10, changed['page']['version'])['page']['reset']
assert paged.history_page(121, version, live_tail=True)['page']['end'] == len(paged._messages)-2
assert len(changed['messages']) == 150
assert paged.history_page(371, changed['page']['version'])['page']['reset']
# 两次压缩摘要正文相同、保留的尾部不同：分页游标必须分得开。只看摘要正文
# 时旧游标会被当成有效，客户端按旧下标继续翻页就会整页错位。
def _version_with_tail(tail):
    probe = make_session(False)
    probe._messages_revision = 1
    probe._messages = [
        {'role': 'system', 'content': 'sys'},
        ba._summary_message({'keep': 1, 'summary': '同一段摘要',
                             'tail_hash': ba._compact_tail_hash(tail)}),
        *tail,
    ]
    return probe.history_page()['page']['version']
tail_a = [{'role': 'user', 'content': '保留的尾 A'}]
tail_b = [{'role': 'user', 'content': '保留的尾 B'}]
assert _version_with_tail(tail_a) == _version_with_tail(tail_a)
assert _version_with_tail(tail_a) != _version_with_tail(tail_b)
# 指纹随摘要消息落盘，重放 compact 记录后仍在，版本才复现得出来。
assert ba._summary_message({'summary': '同', 'keep': 1, 'tail_hash': 'abc'})['_compact_tail'] == 'abc'
assert [m['_compact_tail'] for m in ba._replay_session_records(
    [{'_type': 'compact', 'summary': '同', 'keep': 1, 'tail_hash': 'abc'}])] == ['abc']
class Disk:
    uuid = '12345678-1234-4234-9234-123456789abc'
    path = os.path.join(_tmp_home, 'demo.jsonl')
ident = ba._save_edit_diff(Disk, [('a', 'old\n', 'new\n'), ('b', None, 'b'*30000+'尾部')])
patch = ba._read_edit_diff(Disk, ident)
assert '-old\n+new' in patch and '尾部' in patch and '+++ b/b' in patch
assert ba.remove_session_checkpoints(Disk.uuid) == 1
print('分页全量拼接、过期游标、完整多文件补丁和清理通过')

# ---------------------------------------------------------------------------
# 压缩前的历史（归档区）：内存列表里已经没有那一段，从 JSONL 重放出来。
# 顺序接在摘要之前，被保留的尾部不能在归档里重复一遍。
archive_ws = tempfile.mkdtemp(prefix='archive-ws-')
writer = ba.create_session('m', archive_ws, uuid='aaaabbbb')
original = [{'role': 'system', 'content': 'sys'}]
for i in range(4):
    original.append({'role': 'user', 'content': f'旧问题{i}'})
    original.append({'role': 'assistant', 'content': f'旧回答{i}'})
writer.log(original)
split = len(original) - 2
tail = original[split:]
compact_record = {
    '_type': 'compact', 'version': 1, 'created': '2026-01-01T00:00:00',
    'keep': 1, 'tail_count': len(tail), 'tail_hash': ba._compact_tail_hash(tail),
    'before_messages': split - 1, 'summary': '最近摘要',
}
writer.append_compact(compact_record, tail)

loaded = []
archive_disk = ba.load_session('aaaabbbb', loaded)
web = ba.WebSession('aaaabbbb', {'role': 'system', 'content': 'sys'},
                    conn_resolver=None, client_factory=None, timeout_applier=None)
web._messages = [web._system_message, *loaded]
web._disk_session = archive_disk
web._loaded = True

archive = web.archive_page()
assert archive['page']['total'] == 6, archive['page']
assert [m['text'] for m in archive['messages'] if m['role'] == 'user'] == ['旧问题0', '旧问题1', '旧问题2']
assert [m['text'] for m in archive['messages'] if m['role'] == 'assistant'] == ['旧回答0', '旧回答1', '旧回答2']
assert archive['page']['start'] == 0 and archive['page']['end'] == 6
archive_version = archive['page']['version']
assert archive_version.startswith('archive:')
# 追加消息不使归档游标失效（归档区内容根本没变）。
ba._append_records(archive_disk.path, [ba._session_message_record(
    {'role': 'user', 'content': '新追加'}, session_uuid='aaaabbbb', message_index=99)])
again = web.archive_page(6, archive_version)
assert not again['page']['reset'] and again['page']['total'] == 6
# 又压缩一次：归档区被重写，旧游标作废，且更早的摘要保留在它原来位置上。
writer.append_compact(
    {**compact_record, 'created': '2026-01-02T00:00:00',
     'summary': '第二次摘要', 'tail_count': 1},
    [{'role': 'user', 'content': '新追加'}],
)
repeated = web.archive_page(6, archive_version)
assert repeated['page']['reset'], repeated['page']
assert repeated['page']['total'] == 11, repeated['page']
roles = [m['role'] for m in repeated['messages']]
assert 'notice' in roles and roles.index('notice') > roles.index('assistant'), roles

# /api/open：archive 参数返回归档页；当前区走到最前面才带 archive 信息。
archive_replies = []
archive_app = SimpleNamespace(
    client=None, connection=None, workspace=None,
    registry=SimpleNamespace(open=lambda key: web),
    defaults={'client': SimpleNamespace(model='offline'),
              'connection': SimpleNamespace(name='test')},
)
archive_handler = SimpleNamespace(
    app=archive_app,
    _json=lambda status, data: archive_replies.append((status, data)),
    _error=lambda code, message: archive_replies.append((code, message)),
)
ba.route_post_api_open(archive_handler, SimpleNamespace(
    parsed=None, body={'session': 'aaaabbbb', 'archive': True, 'paged': True}))
status, opened_archive = archive_replies[-1]
assert status == 200 and opened_archive['page']['version'].startswith('archive:'), opened_archive
assert opened_archive['plan'] is None, '归档页的 plan 锚点是另一套下标，不能给'
ba.route_post_api_open(archive_handler, SimpleNamespace(
    parsed=None, body={'session': 'aaaabbbb', 'paged': True}))
status, opened_current = archive_replies[-1]
assert status == 200 and opened_current['page']['start'] == 0
assert opened_current['page']['archive']['total'] == 11, opened_current['page']

# 归档图片 id 带前缀，/api/image 按前缀去归档列表里找。
view = ba.history_view([{'role': 'user', 'content': [
    {'type': 'image_ref', 'ref': 'nonexistent.png'}], '_images': ['图.png']}],
    lazy_images=True, id_prefix=ba.ARCHIVE_IMAGE_PREFIX)
assert view[0]['images'][0]['id'] == 'a0:0', view

tiny_png = 'data:image/png;base64,iVBORw0KGgo='
image_seen = []
class _ArchiveImageState:
    def message_list(self):
        return []
    def archive_messages(self):
        return [{'role': 'user', 'content': [
            {'type': 'image_url', 'image_url': {'url': tiny_png}}]}]
image_handler = SimpleNamespace(
    app=SimpleNamespace(registry=SimpleNamespace(ensure=lambda key: _ArchiveImageState())),
    _error=lambda code, message: image_seen.append(('error', code)),
    _send_bytes=lambda status, data, mime, cache: image_seen.append(('ok', mime)),
)
ba.route_get_api_image(image_handler, SimpleNamespace(
    parsed=SimpleNamespace(query='id=a0:0&session=aaaabbbb'), body=None))
assert image_seen and image_seen[-1] == ('ok', 'image/png'), image_seen
image_seen.clear()
# 同一个下标不带前缀是内存列表的命名空间，不应拿到归档里那条。
ba.route_get_api_image(image_handler, SimpleNamespace(
    parsed=SimpleNamespace(query='id=0:0&session=aaaabbbb'), body=None))
assert image_seen and image_seen[-1] == ('error', 404), image_seen
print('压缩前归档：顺序、去重、游标、/api/open 与图片命名空间通过')

# 刷新页面取得已有输出后，只有订阅前又发生变化才重发快照。
opened = ba.WebSession('test', {'role':'system','content':'sys'}, conn_resolver=None, client_factory=None, timeout_applier=None)
opened._messages.append({'role':'user','content':'用户提问'})
assert opened.begin_turn()
opened.publish({'type':'content_delta', 'text':'已输出'})
assert 'turn_snapshot' not in opened.snapshot()
responses = []
app = SimpleNamespace(client=None, connection=None, workspace=None,
                      registry=SimpleNamespace(open=lambda key:opened),
                      defaults={'client':SimpleNamespace(model='offline'), 'connection':SimpleNamespace(name='test')})
handler = SimpleNamespace(app=app, _json=lambda status,data:responses.append((status,data)))
for mode in (False, True):
    req = SimpleNamespace(parsed=None, body={'session':'test','paged':True,'include_turn':mode})
    ba.route_post_api_open(handler, req)
    status, data = responses[-1]
    assert status==200 and data['running']=='running' and data['messages'][-1]['text']=='用户提问'
    assert ('turn_snapshot' in data) == mode
initial = data['turn_snapshot']
assert initial['events'][0]['text']=='已输出'
arrived = threading.Event()
items = []
def record(item):
    items.append(item)
    arrived.set()
sub = opened.subscribe(record, cursor=initial['cursor'])
opened.publish({'type':'content_delta','text':'新增'})
assert arrived.wait(2) and items[0]['type']=='content_delta'
opened.unsubscribe(sub)
items.clear()
arrived.clear()
sub = opened.subscribe(record, cursor=initial['cursor'])
assert arrived.wait(2) and items[0]['events'][0]['text']=='已输出新增'
assert initial['events'][0]['text']=='已输出'
opened.unsubscribe(sub)
opened.publish({'type':'content','text':'生成结果','data':{'images':[{'id':'2:0','name':'图','data_url':'omit'}]}})
opened.publish({'type':'thinking_delta','text':'一','data':{'thinking_active':True,'thinking_duration_ms':1}})
prior = opened.snapshot(include_turn=True)['turn_snapshot']
opened.publish({'type':'thinking_delta','text':'二','data':{'thinking_duration_ms':25}})
latest = opened.snapshot(include_turn=True)['turn_snapshot']
assert prior['events'][-2]['data']['images']==[{'id':'2:0','name':'图'}]
assert prior['events'][-1]['data']['thinking_duration_ms']==1
assert latest['events'][-1]['data']=={'thinking_active':True,'thinking_duration_ms':25}
opened.end_turn(opened.cancel)
assert 'turn_snapshot' not in opened.snapshot(include_turn=True)

# 刷新后，快照必须先于增量抵达，且不受后续同类事件合并影响。
s = make_session(active=False)
s._approval = None
assert s.begin_turn()
s.publish({'type':'tool','text':'读取文件','data':{'call_id':'t1','name':'read_file'}})
s.publish({'type':'tool_result','text':'完成','data':{'call_id':'t1'}})
s.publish({'type':'thinking_delta','text':'分析中'})
s.publish({'type':'content_start','text':''})
for _ in range(3000):
    s.publish({'type':'content_delta','text':'刷新'})
received = []
ready = threading.Event()
def take(event):
    received.append(event)
    if event.get('text') == '继续':
        ready.set()
sub = s.subscribe(take, turn=s._cancel)
s.publish({'type':'content_delta','text':'继续'})
assert ready.wait(3)
assert [item['type'] for item in received] == ['turn_snapshot','content_delta']
replayed = received[0]['events']
assert [item['type'] for item in replayed[:4]] == ['tool','tool_result','thinking_delta','content_start']
assert ''.join(item['text'] for item in replayed[4:]) == '刷新'*3000
assert s._active
s.unsubscribe(sub)
for _ in range(700):
    s.publish({'type':'command_output','text':'a'*4096})
assert s._turn_replay.size <= 524288 and len(s._turn_replay.events) <= 512
s.end_turn(s._cancel)
assert s._turn_replay is None and s.begin_turn()
assert not s._turn_replay.events
s.end_turn(s._cancel)
print('刷新快照、实时增量顺序、工具及思考回放、回合清理通过')

print("\n== 1. 订阅只在回合运行时成立 ==")
# 回合跑完才来挂的页面必须立刻知道「没得挂」，否则它会一直等一条
# 永远不会再来的 done。
s = make_session(active=False)
check("已结束的回合订阅返回 None", s.subscribe(lambda p: None) is None)
check("没有留下订阅者", s._subscribers == [], str(s._subscribers))

s = make_session(active=True)
sub = s.subscribe(lambda p: None)
check("运行中的回合订阅成功", sub is not None)
check("订阅者已登记", len(s._subscribers) == 1, str(len(s._subscribers)))
s.unsubscribe(sub)
check("退订后清空", s._subscribers == [])

# 退订两次、退订 None 都不能炸：端点退出路径会无条件调用。
s.unsubscribe(sub)
s.unsubscribe(None)
check("重复退订/退订 None 不抛错", True)

# ---------------------------------------------------------------------------
print("\n== 2. 事件能送到订阅端 ==")
s = make_session()
got = []
sub = s.subscribe(lambda p: got.append(p["type"]))
s.publish({"type": "content", "text": "a"})
s.publish({"type": "done"})
# 投递是异步的（见下一条），给投递线程一点调度时间。
deadline = time.monotonic() + 2.0
while "done" not in got and time.monotonic() < deadline:
    time.sleep(0.01)
check("收到 content 和 done", got == ["content", "done"], str(got))
s.unsubscribe(sub)

# ---------------------------------------------------------------------------
print("\n== 3. publish 不能阻塞回合线程 ==")
# 这是最关键的一条：publish 跑在回合自己的线程上，订阅端的 socket 写
# 可能阻塞到超时。如果同步调用，一个不读数据的页面就能让整轮对话一步一卡。
s = make_session()
release = threading.Event()


def stalled(payload):
    release.wait()


sub = s.subscribe(stalled)
started = time.perf_counter()
for _ in range(50):
    s.publish({"type": "content", "text": "x" * 200})
elapsed = time.perf_counter() - started
check("50 次 publish 不阻塞", elapsed < 0.5, f"{elapsed:.3f}s")
release.set()
s.unsubscribe(sub)

# ---------------------------------------------------------------------------
print("\n== 4. 慢订阅端被踢掉，不影响其他订阅端 ==")
s = make_session()
release2 = threading.Event()
s.subscribe(lambda p: release2.wait())      # 卡死的
good = []
sub_good = s.subscribe(lambda p: good.append(p["type"]))
s.publish({"type": "content"})
s.publish({"type": "done"})
deadline = time.monotonic() + 2.0
while "done" not in good and time.monotonic() < deadline:
    time.sleep(0.01)
check("好的订阅端照常收到", good == ["content", "done"], str(good))
release2.set()

# ---------------------------------------------------------------------------
print("\n== 5. 队列有界：跟不上就被断开，内存不涨 ==")
s = make_session()
hold = threading.Event()
sub = s.subscribe(lambda p: hold.wait())
capacity = sub.queue.maxsize
check("队列有上限", capacity > 0, str(capacity))
# 塞满并超出：多出来的应当触发断连而不是无限堆积。
for _ in range(capacity + 500):
    s.publish({"type": "command_output", "text": "x" * 512})
check("超限的订阅端被移除", s._subscribers == [], str(len(s._subscribers)))
check("队列不再增长", sub.queue.qsize() <= capacity, str(sub.queue.qsize()))
hold.set()

# ---------------------------------------------------------------------------
print("\n== 6. 订阅端抛异常只断它自己 ==")
s = make_session()
seen = []


def broken(payload):
    raise RuntimeError("socket died")


s.subscribe(broken)
sub_ok = s.subscribe(lambda p: seen.append(p["type"]))
s.publish({"type": "content"})
deadline = time.monotonic() + 2.0
while not seen and time.monotonic() < deadline:
    time.sleep(0.01)
check("坏订阅端没影响好的", seen == ["content"], str(seen))
deadline = time.monotonic() + 2.0
while len(s._subscribers) > 1 and time.monotonic() < deadline:
    time.sleep(0.01)
check("坏订阅端被摘掉", len(s._subscribers) == 1, str(len(s._subscribers)))
s.unsubscribe(sub_ok)

# ---------------------------------------------------------------------------
print("\n== 7. 竞态：订阅和回合结束同时发生 ==")
# 端点先看 active 再 subscribe，中间回合可能刚好结束并发出 done。
# subscribe 必须在同一把锁里复查，否则新订阅者等一条已经发过的事件。
unlucky = 0
for _ in range(200):
    s = make_session()
    received = []

    def end_turn(session=s, sink_ref=received):
        with session._lock:
            session._active = False
        session.publish({"type": "done"})

    ticker = threading.Thread(target=end_turn)
    ticker.start()
    sub = s.subscribe(lambda p, ref=received: ref.append(p["type"]))
    ticker.join()
    # 两种正确结果：挂上了并收到 done，或者返回 None 让端点自己补 done。
    if sub is not None:
        deadline = time.monotonic() + 1.0
        while "done" not in received and time.monotonic() < deadline:
            time.sleep(0.005)
        if "done" not in received:
            unlucky += 1
        s.unsubscribe(sub)
check("200 次竞态都落在两种正确结果之一", unlucky == 0, f"{unlucky} 次两个都没中")

# ---------------------------------------------------------------------------
print("\n== 8. do_GET 里的局部变量没有遮蔽模块级的锁 ==")
# 上一版在 attach 分支里写了一句 lock = threading.Lock()，把整个 do_GET 的
# lock 变成了局部变量，其余 GET 端点全部 UnboundLocalError。这条守住它。
import ast as _ast
import inspect as _inspect
import re as _re

handler_src = _inspect.getsource(ba.run_web)
if isinstance(handler_src, str) and "def do_GET" in handler_src:
    get_body = handler_src
else:
    # run_web 是一个大函数，Handler 在它内部定义；直接读源码文本更稳。
    with open(os.path.join(_root, "benben-agent.py"), encoding="utf-8") as fh:
        get_body = fh.read()
start = get_body.find("def do_GET")
check("找到 do_GET", start > 0)
if start > 0:
    end = get_body.find("def _dispatch", start)
    segment = get_body[start:end if end > 0 else len(get_body)]
    # 模块级 lock 在 do_GET 外面；函数内一旦给它赋值就变成局部变量。
    shadow = _re.findall(r"^\s+lock\s*=\s*", segment, _re.MULTILINE)
    check("do_GET 内没有给 lock 赋值", not shadow, f"{len(shadow)} 处")

# attach 已从 do_GET 拆成独立模块级路由函数，检查它仍在用的是 write_lock
# 而不是模块级的 lock（赋值同名会遮蔽整个函数作用域）。
with open(os.path.join(_root, "benben-agent.py"), encoding="utf-8") as fh:
    full_source = fh.read()
attach_fn = next(
    (
        node for node in _ast.walk(_ast.parse(full_source))
        if isinstance(node, _ast.FunctionDef) and node.name == "route_get_api_chat_attach"
    ),
    None,
)
attach_src = _ast.get_source_segment(full_source, attach_fn) if attach_fn is not None else ""
check("找到 attach 路由函数", bool(attach_src))
check("attach 端点用的是独立名字", "write_lock" in attach_src, attach_src[:200])
attach_shadow = _re.findall(r"^\s+lock\s*=\s*threading\.Lock", attach_src, _re.MULTILINE)
check("attach 路由函数没有遮蔽 lock", not attach_shadow, attach_shadow)

# ---------------------------------------------------------------------------
print()
if failures:
    print("FAILURES: " + ", ".join(failures))
    raise SystemExit(1)
print("all web attach checks passed")
