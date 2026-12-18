"""会话删除、回收与有界列表缓存的回归测试。"""
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import patch


class SessionLifecycle(unittest.TestCase):
    def setUp(self):
        home = tempfile.TemporaryDirectory(dir=Path.cwd())
        self.addCleanup(home.cleanup)
        env = patch.dict(os.environ, HOME=home.name, BENBEN_CONFIG=home.name + '/config.json')
        env.start()
        self.addCleanup(env.stop)
        path = Path(__file__).resolve().parents[1] / 'benben-agent.py'
        spec = importlib.util.spec_from_file_location('session_regression_agent', path)
        self.agent = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = self.agent
        self.addCleanup(sys.modules.pop, spec.name)
        spec.loader.exec_module(self.agent)
        self.folder = Path(self.agent.SESSIONS_DIR) / 'example'
        self.folder.mkdir(parents=True, exist_ok=True)

    def transcript(self, number):
        path = self.folder / f'{number}-20250101-{number:08x}.jsonl'
        path.write_text('{"_type":"meta","workspace":"example","model":"local"}\n'
                        '{"role":"user","content":"hello"}\n', encoding='utf8')
        return path

    def test_cache(self):
        a = self.agent
        for i in range(1025):
            self.transcript(i)
        rows = a.session_summaries()
        with patch.object(a, '_scan_session_summary', wraps=a._scan_session_summary) as count:
            self.assertEqual(rows, a.session_summaries())
            self.assertEqual(count.call_count, 1)
        self.assertEqual(len(a._SESSION_SUMMARY_CACHE), 1024)
        path = self.transcript(1024)
        with path.open('a') as f:
            f.write('{"role":"assistant","content":"ok"}\n')
        first = a.session_summaries({'example': {'name': 'changed', 'pinned': True}})[0]
        self.assertEqual((first['count'], first['workspace_name'], first['workspace_pinned']),
                         (2, 'changed', True))

    def test_append_compact_rewind_and_replace(self):
        a = self.agent
        session = a.create_session('m', str(self.folder))
        messages = [{'role': 'system', 'content': 's'}, {'role': 'user', 'content': '你好'}]
        session.log(messages)
        path = Path(session.path)

        def check_history(expected):
            with path.open('rb') as stream:
                replay = a._replay_session_records(a._iter_session_records(stream))
            self.assertEqual(len(replay), expected)
            self.assertEqual(a.session_summaries()[0]['count'], expected)

        check_history(1)
        messages.append({'role': 'assistant', 'content': '多行\n回答'})
        with patch.object(a, '_scan_session_summary', side_effect=AssertionError('不应重扫历史')):
            session.log(messages)
            check_history(2)
        session.append_compact({'_type': 'compact', 'summary': '摘要'}, messages[1:])
        check_history(3)
        session.append_rewind(messages[1:2])
        check_history(1)
        session.append_rewind([])
        check_history(0)
        replacement = path.with_suffix('.new')
        replacement.write_text('{"_type":"meta"}\n{"role":"user","content":"new"}\n', encoding='utf8')
        replacement.replace(path)
        check_history(1)
        path.write_text('{"_type":"meta"}\n', encoding='utf8')
        check_history(0)

    def test_long_summary_io(self):
        a = self.agent
        session = a.create_session('initial', str(self.folder))
        session.set_title('固定标题')
        session.set_model('local', 'new-model')
        session.set_bot('example')
        messages = [{'role': 'system', 'content': 's'}, {'role': 'user', 'content': '原始提问'},
                    {'role': 'assistant', 'content': 'x' * 600000}]
        session.log(messages)
        with patch.object(a, 'open', wraps=open, create=True) as opened:
            row = a.session_summaries()[0]
            self.assertEqual(sum(c.args[0] == session.path for c in opened.call_args_list), 1)
            self.assertEqual((row['title'], row['model'], row['connection'], row['bot']),
                             ('固定标题', 'new-model', 'local', 'example'))
            messages.append({'role': 'user', 'content': '继续'})
            session.log(messages)
            opened.reset_mock()
            updated = a.session_summaries()[0]
            self.assertFalse(any(c.args[0] == session.path for c in opened.call_args_list))
            self.assertEqual(updated['count'], 3)
        a._SESSION_SUMMARY_CACHE.clear()
        self.assertEqual(a.session_summaries()[0], updated)
        trashed = a.trash_session(session.uuid)
        trash_row = a._session_row_from_path(trashed, trashed=True)
        self.assertEqual((trash_row['title'], trash_row['model'], trash_row['count']),
                         ('固定标题', 'new-model', 3))

    def test_parallel_writes_and_replay(self):
        a = self.agent
        session = a.create_session('m', str(self.folder))
        path = Path(session.path)
        messages = [{'role': 'system', 'content': 's'}, {'role': 'user', 'content': '唯一'}]
        a.session_summaries()
        barrier = threading.Barrier(8, timeout=5)

        def save(_):
            barrier.wait()
            session.log(messages)

        with ThreadPoolExecutor(8) as pool:
            list(pool.map(save, range(8)))
        rows = [json.loads(line) for line in path.read_bytes().splitlines()]
        self.assertEqual([r.get('content') for r in rows if r.get('role')], ['唯一'])
        barrier = threading.Barrier(8, timeout=5)

        def batch(i):
            barrier.wait()
            tail = [{'role': 'user', 'content': str(i)}] * 4
            if i % 2:
                session.append_rewind(tail, note=str(i))
            else:
                session.append_compact({'_type': 'compact', 'summary': str(i)}, tail)
            session.set_title('标题' + str(i))

        with patch.object(a, '_scan_session_summary', side_effect=AssertionError('不应重扫历史')):
            with ThreadPoolExecutor(8) as pool:
                list(pool.map(batch, range(8)))
            warm = a.session_summaries()[0]
        rows = [json.loads(line) for line in path.read_bytes().splitlines()]
        markers = 0
        for n, row in enumerate(rows):
            if row.get('_type') in ('compact', 'rewind'):
                markers += 1
                label = row.get('note', row.get('summary'))
                self.assertEqual([r['content'] for r in rows[n+1:n+5]], [label]*4)
        self.assertEqual(markers, 8)
        self.assertEqual(len(rows), 50)
        a._SESSION_SUMMARY_CACHE.clear()
        self.assertEqual(a.session_summaries()[0], warm)
        self.assertEqual(len(a._replay_session_records(rows)), warm['count'])

    def test_append_failure(self):
        a = self.agent
        session = a.create_session('m', str(self.folder))
        path = Path(session.path)
        original = path.read_bytes()
        baseline = a.session_summaries()
        with self.assertRaises(TypeError):
            a._append_records(session.path, [{'role': 'user', 'content': '未完成'}, {'bad': object()}])
        self.assertEqual(path.read_bytes(), original)
        self.assertEqual(a.session_summaries(), baseline)
        a.trash_session(session.uuid)
        with self.assertRaises(a.SessionError):
            session.log([{'role': 'system'}, {'role': 'user', 'content': '延迟写入'}])
        self.assertFalse(path.exists())
        self.assertEqual(session.saved, 1)
        self.assertEqual((Path(a.TRASH_DIR) / path.name).read_bytes(), original)

    def test_previous_request_cannot_end_next_turn(self):
        a = self.agent
        registry = a.SessionRegistry(lambda key: a.WebSession(
            key, {'role': 'system', 'content': 's'}, conn_resolver=lambda _: None,
            client_factory=lambda _: None, timeout_applier=lambda _: None))
        session = registry.create('00000001')
        events, viewers = [], []
        pending = a._Approval('read_file', '等待中的请求')

        def inner(payload, stream, current):
            old = current.cancel
            viewers.append(current.subscribe(events.append, turn=old))
            current.request_stop()
            current.end_turn(old, {'type': 'done', 'stopped': True})
            self.assertIs(registry.start_turn(current.uuid), current)
            self.assertIsNone(current.subscribe(events.append, turn=old))
            self.assertTrue(old.is_set())
            self.assertFalse(current.cancel.is_set())
            current._approval = pending
            current.publish({'type': 'delta'})

        handler = SimpleNamespace(app=SimpleNamespace(registry=registry), _handle_chat_inner=inner)
        a.Handler._handle_chat(handler, {'session': session.uuid}, True)
        self.assertTrue(session.active)
        self.assertFalse(pending.event.is_set())
        viewers[0].thread.join(2)
        self.assertFalse(viewers[0].thread.is_alive())
        self.assertEqual(events, [{'type': 'done', 'stopped': True}])
        viewer = session.subscribe(events.append)
        session.end_turn(session.cancel)
        viewer.thread.join(2)
        self.assertFalse(viewer.thread.is_alive())
        self.assertTrue(pending.event.is_set())
        self.assertEqual(events[1]['type'], 'approval')
        self.assertEqual(json.loads(events[1]['text'])['id'], pending.id)
        self.assertEqual(events[-1]['type'], 'done')
        self.assertFalse(events[-1]['ok'])

    def test_job_reservations_and_retention(self):
        a = self.agent
        manager = a.BackgroundJobManager()
        for n in range(a.MAX_FINISHED_JOBS + 3):
            job = a._BackgroundJob(str(n), 'example', 'sh', 'one')
            job.finished_at = n + 1
            manager._jobs[job.id] = job
        for n in range(a.MAX_BACKGROUND_JOBS):
            job = a._BackgroundJob('starting-' + str(n), 'example', 'sh', 'one')
            manager._jobs[job.id] = job
        with patch.object(a.subprocess, 'Popen') as launch:
            with self.assertRaises(a.ToolError):
                manager.start(['example'], str(self.folder), 'example', 'sh', owner='one')
            launch.assert_not_called()
        self.assertEqual(len(manager._jobs), a.MAX_FINISHED_JOBS + a.MAX_BACKGROUND_JOBS)
        self.assertNotIn('2', manager._jobs)
        self.assertIn('3', manager._jobs)
        self.assertIn('starting-0', manager._jobs)

    def test_parallel_history_stress(self):
        a = self.agent
        sessions = [a.create_session('local', str(self.folder)) for _ in range(8)]
        barrier = threading.Barrier(len(sessions), timeout=10)

        def exercise(session):
            messages = [{'role': 'system', 'content': 's'}]
            barrier.wait()
            for n in range(60):
                content = f'{session.uuid}:{n}'
                messages.append({'role': 'user', 'content': content})
                session.log(messages)
                if n % 10 == 0:
                    session.set_title(content)
                    rows = {row['uuid']: row for row in a.session_summaries()}
                    self.assertEqual(rows[session.uuid]['count'], n + 1)
                    self.assertEqual(rows[session.uuid]['title'], content)

        with ThreadPoolExecutor(len(sessions)) as pool:
            list(pool.map(exercise, sessions))
        warm = a.session_summaries()
        a._SESSION_SUMMARY_CACHE.clear()
        self.assertEqual(a.session_summaries(), warm)
        self.assertEqual(len(warm), len(sessions))
        for session in sessions:
            with open(session.path, encoding='utf-8') as stream:
                records = [json.loads(line) for line in stream]
            self.assertEqual([r['content'] for r in records if r.get('role')],
                             [f'{session.uuid}:{n}' for n in range(60)])
            self.assertEqual([r['title'] for r in records if r.get('_type') == 'title'],
                             [f'{session.uuid}:{n}' for n in range(0, 60, 10)])

    def test_live_sidebar_stats(self):
        a = self.agent
        disk = a.create_session('local', str(self.folder))
        messages = [{'role':'system', 'content':'s'}, {'role':'user', 'content':'问题'}]
        live = a._LiveSessionStats(disk, messages)
        start = live.update({'type':'session_stats'})
        first = live.update({'type':'content_delta', 'text':'你'})
        self.assertEqual((start['count'], first['count'], first['size']-start['size']), (1, 2, 3))
        live.update({'type':'content_delta', 'text':'好'})
        full = live.update({'type':'content', 'text':'你好'})
        self.assertEqual(full['size'], start['size'] + 6)
        self.assertEqual(full['count'], 2)
        messages.append({'role':'assistant','content':'你好'})
        disk.log(messages)
        self.assertEqual(live.persisted(), dict(count=2, size=Path(disk.path).stat().st_size, estimated=False))

    def test_concurrent_flags(self):
        a = self.agent
        path = self.transcript(1)
        barrier = threading.Barrier(2, timeout=5)

        def update(field):
            barrier.wait()
            a.set_session_flags('00000001', **{field: True})

        with ThreadPoolExecutor(2) as pool:
            list(pool.map(update, ('pinned', 'archived')))
        self.assertEqual(a._session_flags(str(path)), {'pinned': True, 'archived': True})
        row = a.session_summaries()[0]
        self.assertTrue(row['pinned'] and row['archived'])

    def test_delete_and_chat(self):
        a = self.agent
        path = self.transcript(1)
        key = '00000001'
        registry = a.SessionRegistry(lambda _: self.fail('已删除会话不能被重新加载'))
        entered, resume, waiting = threading.Event(), threading.Event(), threading.Event()
        original = a.delete_session
        responses = []
        handler = SimpleNamespace(app=SimpleNamespace(registry=registry,
            workspace=SimpleNamespace(drop_plan_state=lambda _: None)),
            _json=lambda status, body: responses.append((status, body)))
        request = SimpleNamespace(parsed=None, body={'session': key})

        def delayed_delete(uuid):
            entered.set()
            self.assertTrue(resume.wait(5))
            original(uuid)

        def chat():
            waiting.set()
            return registry.start_turn(key)

        with patch.object(a, 'delete_session', delayed_delete), ThreadPoolExecutor(2) as pool:
            deletion = pool.submit(a.route_post_api_delete, handler, request)
            try:
                self.assertTrue(entered.wait(5))
                turn = pool.submit(chat)
                self.assertTrue(waiting.wait(5))
                self.assertFalse(turn.done())
            finally:
                resume.set()
            deletion.result(5)
            with self.assertRaises(a.SessionError):
                turn.result(5)
        self.assertFalse(path.exists())
        self.assertTrue((Path(a.TRASH_DIR) / path.name).exists())
        self.assertIsNone(registry.ensure(key))
        self.assertEqual(responses[0][0], 200)
        self.assertIs(responses[0][1]['dropped'], False)

    def test_claim_protects_against_eviction(self):
        a = self.agent
        class Slot:
            active = False
            session_uuid = '00000001'
            def reset(self): pass
            def ensure_loaded(self): pass
            def evictable(self): return not self.active
            def idle_seconds(self): return 999
            def begin_turn(self):
                if self.active:
                    return False
                self.active = True
                return True
        registry = a.SessionRegistry(lambda _: Slot())
        key = '00000001'
        slot = registry.create(key)
        with registry._gate(key):
            self.assertEqual(registry.evict_idle(1), 0)
        self.assertIs(registry.start_turn(key), slot)
        self.assertIsNone(registry.start_turn(key))
        self.assertIsNone(registry.delete_idle(key, True))
        slot.active = False
        self.assertEqual(registry.evict_idle(1), 1)


if __name__ == '__main__':
    unittest.main()
