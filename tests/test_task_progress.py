"""任务证据、无进展保护和批次撤销，离线真实工具分发。"""
import itertools
import json
import unittest
from unittest.mock import patch
import test_tool_extensions as base


class Progress(unittest.TestCase):
    setUpClass = classmethod(base.Extensions.setUpClass.__func__)
    setUp = base.Extensions.setUp
    put = base.Extensions.put
    call = base.Extensions.call

    def batch(self):
        edits = []
        for path in ('a.py', 'b.py'):
            self.put(path, 'def f(): return 1\ndef g(): return 2\n')
            version = self.call('read_symbol', path=path, symbols=['f','g'], with_version=True).split()[1]
            edits.extend(dict(path=path, symbol=s, version=version, old_string='', new_string='def '+s+'(): return 3') for s in 'fg')
        return edits

    def test_group(self):
        edits = self.batch()
        for wrong in [dict(version='x'), dict(symbol='missing'), dict(new_string='def f('), dict(replace_all=True), dict(old_string='g')]:
            with self.assertRaises(self.a.ToolError):
                self.call('multi_edit', edits=edits[:-1]+[dict(edits[-1], **wrong)])
            self.assertIn('return 1', (self.root/'a.py').read_text())
        self.assertIn('undo(batch=true)', self.call('multi_edit', edits=edits))
        with patch.object(self.ws, '_approve', return_value=False) as ask:
            with self.assertRaisesRegex(self.a.ToolError, 'denied'):
                self.call('undo', batch=True)
            for p in ('a.py','b.py'):
                self.assertIn(p, ask.call_args.args[1])
        original = self.ws._write_text
        def fail_second(path, text, **kw):
            if path.endswith('b.py'):
                raise OSError('simulated')
            return original(path, text, **kw)
        with patch.object(self.ws, '_write_text', side_effect=fail_second):
            with self.assertRaisesRegex(self.a.ToolError, 'simulated'):
                self.call('undo', batch=True)
        self.assertEqual((self.root/'a.py').read_text().count('return 3'), 2)
        self.call('undo', batch=True)
        for p in ('a.py','b.py'):
            self.assertEqual((self.root/p).read_text(), 'def f(): return 1\ndef g(): return 2\n')
        with self.assertRaises(self.a.ToolError):
            self.call('undo', batch=True)

    def test_path_rules(self):
        edits = self.batch()
        manager = self.a.PermissionManager(rules=[dict(action='*',path=str(self.root/'b.py'),decision='deny')])
        with patch.object(self.ws,'permissions',manager):
            with self.assertRaisesRegex(self.a.ToolError,'denied'):
                self.call('multi_edit',edits=edits)
        self.call('multi_edit',edits=edits)
        with patch.object(self.ws,'permissions',manager):
            with self.assertRaisesRegex(self.a.ToolError,'denied'):
                self.call('undo',batch=True)
        self.assertIn('return 3', (self.root/'a.py').read_text())

    def test_missing_member(self):
        self.call('multi_edit', edits=self.batch())
        self.call('undo')
        with self.assertRaisesRegex(self.a.ToolError, 'incomplete'):
            self.call('undo', batch=True)

    def test_conflict(self):
        self.call('multi_edit', edits=self.batch())
        self.put('b.py', 'external')
        with self.assertRaisesRegex(self.a.ToolError, 'conflict'):
            self.call('undo', batch=True)
        self.assertIn('return 3', (self.root/'a.py').read_text())
        self.assertEqual((self.root/'b.py').read_text(), 'external')

    def test_mixed_retry(self):
        edits = self.batch()+[dict(path='b.py', old_string='miss', new_string='g(): return 4')]
        failure = self.ws.run_tool('multi_edit', dict(edits=edits))
        fix = dict(index=5, old_string='g(): return 3', symbol='', version='', new_string='')
        self.call('multi_edit', batch_id=failure.data['batch_id'], edits=[fix])
        self.assertIn('def g(): return 4', (self.root/'b.py').read_text())

    def test_combinations(self):
        for old, symbol, version, flag in itertools.product(('', 'old'), ('', 'f'), ('', 'v'), (False, True)):
            self.put('m.py', 'def f(): return "old"\n')
            v = self.call('read_symbol', path='m.py', symbols=['f'], with_version=True).split()[1]
            item = dict(path='m.py', index=1, symbol=symbol, old_string=old, version=v if version else '', replace_all=flag, new_string='def f(): pass' if symbol else 'new')
            r = self.ws.run_tool('multi_edit', dict(edits=[item]))
            # version 现在是可选的、而且是横切的 fail-fast：old_string 与 symbol
            # 两种模式都接受，只要求不混用 old_string / symbol / replace_all。
            expect = bool(old and not symbol) or bool(symbol and not old and not flag)
            self.assertEqual(r.ok, expect, item)
        failure = self.ws.run_tool('undo', dict(batch='private-value'))
        self.assertEqual(failure.data['argument_types'], {'batch':'str'})
        self.assertNotIn('private-value', str(failure.data))

    def turn(self, script, ok=True):
        a = self.a
        history = [dict(role='user',content='必须单文件')]
        class Client(a.ChatClient):
            def chat(self, messages, tools=None, **kw):
                if not script:
                    return dict(role='assistant',content='done')
                name, args = script.pop(0)
                call = dict(id='c'+str(len(messages)), type='function', function=dict(name=name,arguments=json.dumps(args)))
                return dict(role='assistant',content='',tool_calls=[call])
        self.assertEqual(a.run_turn(Client('https://offline.invalid','','offline'),self.ws,history,24),ok)
        return history

    def test_loop(self):
        self.put('x','value')
        history = self.turn([('read_file',dict(path='x')),('list_dir',{})]*8,False)
        tools = [m for m in history if m['role']=='tool']
        self.assertEqual(len(tools),12)
        self.assertIn('No progress',tools[5]['content'])
        self.assertEqual(tools[-1]['_tool_status']['no_progress'],6)
        self.turn([('job_list',{})]*8)
        self.turn([('read_file',dict(path='x'))]*5+[('edit_file',dict(path='x',old_string='value',new_string='new'))]+[('read_file',dict(path='x'))]*5)

    def test_versions(self):
        self.put('x.py','a=0\n')
        history = self.turn([('edit_file',dict(path='x.py',old_string='0',new_string='1')),
            ('diagnostics',dict(paths=['x.py'])), ('run_command',dict(command='printf ok',observe_paths=['x.py'],timeout_seconds=5)),
            ('edit_file',dict(path='x.py',old_string='1',new_string='2'))])
        at = next(i for i,m in enumerate(history) if m.get('_tool_status',{}).get('name')=='run_command')
        state = self.a._task_state(history[:at+1])
        self.assertEqual(state['files'][0]['status'],'syntax_ok')
        self.assertEqual(state['files'][0]['command_exit'],0)
        note = self.a._summary_message(dict(summary='summary', task_state=state))
        new = self.a._task_state([note]+history[at+1:])
        self.assertEqual(new['files'][0]['status'],'unchecked')
        self.assertNotIn('command_exit',new['files'][0])
        self.assertNotEqual(state['files'][0]['version'],new['files'][0]['version'])
        self.assertEqual(new['constraints'],['必须单文件'])

    def test_runtime(self):
        self.assertIn('current', self.a._runtime_source())
        with patch.object(self.a,'_SOURCE_PATH',str(self.root/'other')):
            self.assertIn('unknown',self.a._runtime_source())
            self.put('other','changed')
            self.assertIn('restart required',self.a._runtime_source())


if __name__=='__main__':
    unittest.main()
