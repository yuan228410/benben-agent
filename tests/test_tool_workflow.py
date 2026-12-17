"""工具联动与真实模型请求前的离线回归。"""
import json
import unittest
from unittest.mock import patch
import test_tool_extensions as base


class Workflow(unittest.TestCase):
    setUpClass = classmethod(base.Extensions.setUpClass.__func__)
    setUp = base.Extensions.setUp
    put = base.Extensions.put
    call = base.Extensions.call
    source_text = ('class A:\n    @staticmethod\n    async def go():\n        def inner(): return hidden()\n'
                   '        return api.run(build())\nclass B:\n    def go(self): return api.run(build())\n')

    def test_outline_and_calls(self):
        self.put('m.py', self.source_text)
        data = self.call('read_file_outline', path='m.py', line=5, query='GO', prefix='g', class_name='A', kind='method')
        self.assertIn('2-5 | method A.go', data)
        self.assertNotIn('B.go', data)
        calls = self.call('read_symbol', path='m.py', symbols=['A.go'], calls_only=True)
        self.assertIn('api.run', calls)
        self.assertIn('build', calls)
        self.assertNotIn('hidden', calls)
        self.assertIn('A.go.inner', self.call('read_file_outline', path='m.py', line=4))
        self.put('a.js', 'function abc() { return 3; }\n')
        self.assertIn('heuristic', self.call('read_file_outline', path='a.js', query='abc'))

    def test_symbol_version(self):
        path = self.root/'m.py'
        path.write_bytes(('\ufeff'+self.source_text.replace('\n','\r\n')).encode())
        read = self.call('read_symbol', path='m.py', symbols=['A.go'], with_version=True)
        args = dict(path='m.py', symbol='A.go', version=read.splitlines()[0].split()[1],
                    old_string='', start_line=0, end_line=0, new_string='    def go(self): return 5')
        for bad in (dict(symbol='go'),dict(symbol='missing'),dict(start_line=1),dict(version=''),
                    dict(old_string='A'),dict(new_string='    def bad('),dict(new_string='def bad(): pass')):
            with self.assertRaises(self.a.ToolError):
                self.call('edit_file', **dict(args, **bad))
        self.call('edit_file', **args)
        self.assertEqual(path.read_bytes(), ('\ufeffclass A:\n    def go(self): return 5\nclass B:\n'
                        '    def go(self): return api.run(build())\n').replace('\n','\r\n').encode())
        with self.assertRaisesRegex(self.a.ToolError, 'stale'):
            self.call('edit_file', **args)

    def test_match_owners(self):
        self.put('m.py', self.source_text)
        fail = self.ws.run_tool('edit_file', dict(path='m.py', old_string='api.run', new_string=''))
        self.assertEqual(fail.data['error_kind'], 'ambiguous_match')
        self.assertEqual(fail.data['match_lines'], [5, 7])
        self.assertIn('L5: A.go', fail.text)
        self.assertIn('L7: B.go', fail.text)

    def test_reports_and_approval(self):
        self.ws.confirm = True
        for mode in ('auto','compact','summary','full'):
            self.put(mode, 'old\n')
            with patch.object(self.ws, '_approve', return_value=True) as approve:
                res = self.call('edit_file', path=mode, old_string='old', new_string='x'*5000+'END', output=mode)
            self.assertIn('END', approve.call_args.args[1])
            self.assertEqual('END' in res, mode == 'full')
            if mode != 'full':
                self.assertIn('+1 -1', res)
                self.assertLess(len(res), 1000)
        self.ws.confirm = False
        fail = self.ws.run_tool('multi_edit', dict(path='auto', edits=[dict(old_string='missing', new_string='fixed')]))
        args = dict(batch_id=fail.data['batch_id'], edits=[dict(index=1, old_string='END')])
        with self.assertRaises(self.a.ToolError):
            self.call('multi_edit', output='bad', **args)
        self.assertIn('+1 -1', self.call('multi_edit', **args))

    def test_default_reports_and_saved_patch(self):
        a = self.a
        session = type('Session', (), {'uuid': self.ws.session_uuid})()
        for name in ('edit_file','multi_edit'):
            edits = []
            for i in range(1 if name=='edit_file' else 2):
                path = name+str(i)
                (self.root/path).write_bytes(b'header\r\nbefore')
                edits.append(dict(path=path,old_string='before',new_string='after'))
            args = edits[0] if name=='edit_file' else dict(edits=edits)
            cap = a._CapturedEdits()
            token = a._EDIT_CAPTURE.set(cap)
            try:
                with patch.object(a.difflib,'unified_diff',wraps=a.difflib.unified_diff) as diff:
                    text = self.call(name, **args)
                    ident = a._save_edit_diff(session, cap)
                    self.assertEqual(cap.stats,[[e['path'],1,1] for e in edits])
                    self.assertEqual(diff.call_count,len(edits))
            finally:
                a._EDIT_CAPTURE.reset(token)
            self.assertEqual(text.count('+1 -1 | -1,2 +1,2'),len(edits))
            for value in ('before','after','header','@@'):
                self.assertNotIn(value,text)
            saved = a._read_edit_diff(session,ident)
            self.assertEqual(saved,a._read_edit_diff(session,a._save_edit_diff(session,list(cap))))
            self.assertIn(' header\r\n-before\n\\ No newline',saved)
            self.assertIn('+after',saved)
            if len(edits)>1:
                self.assertIn('undo(batch=true)',text)
        self.put('small','old\n')
        self.assertIn('+new',self.call('edit_file',path='small',old_string='old',new_string='new',output='auto'))
        self.put('retry','first\n')
        fail=self.ws.run_tool('multi_edit',dict(path='retry',edits=[dict(old_string='absent',new_string='last')]))
        result=self.call('multi_edit',batch_id=fail.data['batch_id'],edits=[dict(index=1,old_string='first')])
        self.assertIn('+1 -1',result)
        self.assertNotIn('last',result)

    def test_job_modes(self):
        start = self.ws.run_command('printf start; sleep 0.6; printf done', timeout_seconds=5, background=True)
        job = start.split()[1]
        first = self.call('job_output', id=job, wait_for='output', wait_seconds=2)
        self.assertIn('start', first)
        self.assertIn('running', first)
        final = self.call('job_output', id=job, wait_for='exit', cursor=0, wait_seconds=3)
        self.assertIn('exited', final)
        self.assertIn('startdone', final)
        with self.assertRaises(self.a.ToolError):
            self.call('job_output', id=job, wait_for='never')

    def simulate(self, name, args):
        a = self.a
        seen = []
        class Client(a.ChatClient):
            def chat(self, messages, tools=None, **kw):
                seen.append(messages)
                if len(seen) == 3:
                    return dict(role='assistant', content='ok')
                call = dict(id='c'+str(len(seen)), type='function', function=dict(name=name, arguments=json.dumps(args)))
                return dict(role='assistant', content='', tool_calls=[call])
        history = [dict(role='user', content='test')]
        with patch.object(self.ws, 'run_tool', wraps=self.ws.run_tool) as execute:
            self.assertTrue(a.run_turn(Client('https://offline.invalid','','synthetic'), self.ws, history, 4))
        return history, seen[-1], execute.call_count

    def test_reuse_and_stats(self):
        self.put('a', 'hello\n'*180)
        history, sent, count = self.simulate('read_file', dict(path='a'))
        self.assertEqual(count, 2)
        self.assertIn('identical', sent[-1]['content'])
        reads = [m for m in history if m['role'] == 'tool']
        self.assertEqual(reads[0]['content'], reads[1]['content'])
        self.assertGreater(len(reads[0]['content']), 512)
        for first in (dict(reads[0], content='short'), dict(role='system', _compact=True)):
            self.assertEqual(self.a._reuse_visible_reads([first,reads[1]])[-1], reads[1])
        self.assertEqual(self.a._reuse_visible_reads([reads[0],dict(role='user'),reads[1]])[-1], reads[1])
        self.assertEqual(self.a._reuse_visible_reads([reads[0],dict(role='system',_compact=True),reads[1]])[-1], reads[1])
        rows = self.a._tool_quality(history)
        self.assertEqual((rows[0]['first_pct'],rows[0]['attempts']), (100,2))
        self.assertIn('synthetic/chat', next(self.a._quality_lines(rows)))

    def test_block_identical_invalid_edit(self):
        self.put('a','old')
        history, sent, count = self.simulate('edit_file', dict(path='a', old_string='old', new_string='', start_line=1))
        self.assertEqual(count, 1)
        self.assertIn('skipped', sent[-1]['content'])
        row = self.a._tool_quality(history)[0]
        self.assertEqual((row['first_pct'],row['retries'],row['suppressed']), (0,1,1))
        self.assertEqual((self.root/'a').read_text(), 'old')

    def test_four_payloads(self):
        a = self.a
        for cls in (a.ChatClient,a.AnthropicClient,a.ResponsesClient,a.GeminiClient):
            c = cls('https://offline.invalid/v1','','synthetic',max_retries=0)
            wire = json.dumps(c._build_payload([dict(role='user',content='test')],a.tool_schemas(self.ws)))
            for field in ('calls_only','symbol','wait_for','class_name','with_version'):
                self.assertIn('"'+field+'"', wire, cls.__name__)

    def test_parallel_diagnostics(self):
        self.ws.confirm = False
        diag = ('diagnostics', 'a', json.dumps(dict(paths=['a.py'])))
        def groups(path):
            write = ('edit_file', 'b', json.dumps(dict(path=path)))
            return [len(group) for group in self.a._execution_segments([diag, write], self.ws)]
        self.assertEqual(groups('./a.py'), [1,1])
        self.assertEqual(groups('b.py'), [2])

    def test_highlights(self):
        self.assertIn('b.py:9', self.a._result_highlights('search','a.py:1: found\n'*50+'b.py:9: found',500))
        self.assertIn('FAILED', self.a._result_highlights('run_command','x\nFAILED module\n',500))


if __name__ == '__main__':
    unittest.main()
