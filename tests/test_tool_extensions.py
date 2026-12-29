"""离线集成测试：使用实际工具分发、宿主语法检查器和模型客户端。"""
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch


class Extensions(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory(dir=Path.cwd())
        cls.addClassCleanup(temp.cleanup)
        env = patch.dict(os.environ, HOME=temp.name, TMPDIR=temp.name, BENBEN_CONFIG=temp.name+'/config.json')
        env.start()
        cls.addClassCleanup(env.stop)
        cls.source = Path(__file__).resolve().parents[1]/'benben-agent.py'
        spec = importlib.util.spec_from_file_location('extended_agent', cls.source)
        cls.a = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = cls.a
        cls.addClassCleanup(sys.modules.pop, spec.name)
        spec.loader.exec_module(cls.a)

    def setUp(self):
        d = tempfile.TemporaryDirectory(dir=os.environ['HOME'])
        self.addCleanup(d.cleanup)
        self.root = Path(d.name)
        self.ws = self.a.Workspace(d.name)
        self.ws.session_uuid = 'abc12345'

    def put(self, path, data):
        (self.root/path).write_text(data, encoding='utf8')

    def test_placeholder_modes(self):
        self.put('sample', 'one\ntwo\nthree\n')
        self.assertIn('two', self.call('search', path='sample', pattern='two', patterns=[], end_line=0))
        self.assertIn('two', self.call('search', path='sample', pattern='two', patterns=['two']))
        self.assertIn('two', self.call('search', path='sample', pattern=None, patterns=['two']))
        with self.assertRaises(self.a.ToolError):
            self.call('search', pattern='one', patterns=['two'])
        args = dict(path='sample', char_offset=0, char_limit=0, numbered=False, limit=1)
        self.assertTrue(self.call('read_file', offset=2, ranges=[], **args).startswith('two'))
        self.assertIn('three', self.call('read_file', ranges=[[3,3]], **args))
        self.assertTrue(self.call('read_file', path='sample', char_offset=0, char_limit=2).startswith('on'))
        self.assertEqual(self.call('read_file', path='sample', char_offset=0), 'one\ntwo\nthree\n')
        with self.assertRaises(self.a.ToolError):
            self.call('read_file', path='sample', char_offset=2, ranges=[[1,2]])
        self.assertIn('three', self.call('read_files', paths=['sample'], ranges_by_path=[], limit=0))
        mixed = self.call('read_files', paths=['sample','sample'], offset=3, ranges_by_path=[[[1,1]], []])
        self.assertIn('one', mixed)
        self.assertIn('three', mixed)
        self.assertNotIn('two', mixed)
        self.assertEqual(self.call('diagnostics', paths=['sample'], checks=[]), self.call('diagnostics', paths=['sample']))
        with self.assertRaises(self.a.ToolError):
            self.call('read_symbol', path='sample', symbols=[])
        _, fixed = self.a._normalize_tool_call('http_request', {'body':'', 'headers':None, 'follow_redirects':False})
        self.assertEqual(fixed, {'body':'', 'follow_redirects':False})
        _, fixed = self.a._normalize_tool_call('spawn_task', {'profile':'', 'model':None, 'read_only':False})
        self.assertEqual(fixed, {'read_only':False})
        start = self.call('run_command', command='echo hello', timeout_seconds=5, background=True, observe_paths=[])
        self.assertIn('hello', self.call('job_output', id=start.split()[1], wait_seconds=3))
        with self.assertRaises(self.a.ToolError):
            self.call('run_command', command='echo hello', timeout_seconds=5, background=True, observe_paths=['sample'])

    def test_equivalent_ranges_and_defaults(self):
        self.put('sample', 'one\ntwo\nthree\n')
        self.put('second', 'x')
        args = dict(path='sample', offset=2, ranges=[[2,3]], char_offset=0, char_limit=0, limit=1)
        result = self.call('read_file', **args)
        self.assertIn('two', result)
        self.assertNotIn('three', result)
        for conflict in (dict(offset=3), dict(char_offset=1), dict(char_limit=9), dict(offset=True)):
            with self.assertRaises(self.a.ToolError):
                self.call('read_file', **dict(args, **conflict))
        self.assertIn('three', self.call('search', path='sample', pattern='o|e', patterns=['o|e','o|e'], max_results=0))
        self.assertIn('second', self.call('list_dir', max_entries=0, with_size=False))
        for tool, kw in [('search', dict(pattern='a', literal='false')), ('list_dir', dict(depth=False)),
                         ('http_request', dict(follow_redirects='false')), ('run_command', dict(background='false')),
                         ('write_file', dict(path='sample', file='second', content='bad'))]:
            with self.assertRaises(self.a.ToolError):
                self.a._normalize_tool_call(tool, kw)
        self.assertEqual(self.a._normalize_tool_call('read_command', {'timeout_ms':5000})[1], {'timeout_seconds':5})
        self.assertEqual(self.a._normalize_tool_call('job_output', {'cursor':0,'wait_seconds':0})[1], {'cursor':0,'wait_seconds':0})

    def test_schema_clarity_and_empty_todo_changes(self):
        schemas = {t['function']['name']: t['function'] for t in self.a.tool_schemas(self.ws)}
        self.assertIn('node_modules', schemas['glob']['description'])
        self.assertIn('basename', schemas['search']['parameters']['properties']['include']['description'])
        self.assertIn('0 = 3000', schemas['read_file']['parameters']['properties']['limit']['description'])
        self.assertIn('[]', schemas['todo']['description'])
        self.assertIn('Never mix modes', schemas['edit_file']['description'])
        self.assertIn('never both', schemas['multi_edit']['description'])
        self.assertIn('old_string', schemas['multi_edit']['parameters']['properties']['edits']['description'])
        self.assertIn('conflict', schemas['write_file']['description'])
        self.put('sample', 'one\n')
        for bad in (dict(offset=-1), dict(limit=-2)):
            with self.assertRaises(self.a.ToolError):
                self.call('read_file', path='sample', **bad)
        self.assertEqual(json.loads(self.call('todo', changes=[], version=0))['version'], 0)
        self.call('todo', changes=[{'title': 'first'}], version=0)
        state = json.loads(self.call('todo', changes=[], version=99))
        self.assertEqual(state['version'], 1)
        self.assertEqual(state['items'][0]['title'], 'first')

    def test_line_version(self):
        path = self.root/'sample'
        raw = '相同\r\n相同\r\n尾部'.encode()
        path.write_bytes(raw)
        (self.root/'other').write_bytes(raw)
        def version():
            return self.call('read_file',path='sample',with_version=True,ranges=[[2,2]]).splitlines()[0].split(': ')[1]
        args = dict(path='sample', version=version(), start_line=2, end_line=2, new_string='甲\n乙')
        for bad in (dict(path='other'),dict(end_line=4),dict(start_line=False),dict(old_string='相同'),dict(replace_all=True)):
            with self.assertRaises(self.a.ToolError):
                self.call('edit_file', **dict(args, **bad))
        self.assertEqual(path.read_bytes(), raw)
        self.call('edit_file', **args)
        self.assertEqual(path.read_bytes(), '相同\r\n甲\r\n乙\r\n尾部'.encode())
        self.assertEqual(self.ws.run_tool('edit_file', args).data['error_kind'], 'stale_file')
        self.call('edit_file', **dict(args, version=version(), end_line=3, new_string=''))
        self.assertEqual(path.read_bytes(), '相同\r\n尾部'.encode())
        self.call('edit_file', **dict(args, version=version(), new_string='末行'))
        self.assertEqual(path.read_bytes(), '相同\r\n末行'.encode())
        args['version'] = version()
        def external(*a, **kw):
            path.write_bytes(b'external')
            return True
        with patch.object(self.ws, '_approve', external), self.assertRaisesRegex(self.a.ToolError, 'conflict'):
            self.call('edit_file', **args)
        self.assertEqual(path.read_bytes(), b'external')

    def test_retry_batch(self):
        self.put('a','start\n    return 1\n')
        self.put('b','dup\ndup\n')
        edits = [dict(path='a',old_string='start',new_string='middle'),
                 dict(path='a',old_string='        return 1',new_string='    return 2'),
                 dict(path='./a',old_string='middle',new_string='done'),
                 dict(path='b',old_string='dup',new_string='end')]
        failed = self.ws.run_tool('multi_edit',dict(edits=edits))
        self.assertFalse(failed.ok)
        self.assertEqual(failed.data['failed_indices'], [2,4])
        self.assertEqual(failed.data['blocked_indices'], [3])
        self.assertEqual((self.root/'a').read_text(),'start\n    return 1\n')
        token = failed.data['batch_id']
        fixes = [dict(index=2,old_string='    return 1'),dict(index=4,old_string='dup\ndup')]
        edits[0]['new_string'] = 'tampered'
        for bad in (fixes[:1], fixes*2, [dict(fixes[0],new_string='other')], [dict(index=True,old_string='x')]):
            with self.assertRaises(self.a.ToolError):
                self.call('multi_edit', batch_id=token, edits=bad)
        # 重试只修匹配串：带 new_string 时要说清 new_string 沿用原批次、
        # 要改新内容得放弃这个 batch 另发一枚新的 multi_edit（否则模型会连错几次）。
        with self.assertRaises(self.a.ToolError) as ctx:
            self.call('multi_edit', batch_id=token, edits=[dict(fixes[0],new_string='other')])
        self.assertIn('new_string is reused', str(ctx.exception))
        self.assertIn('fresh multi_edit', str(ctx.exception))
        # 重试不能带 path：保存的批次自带它自己的文件
        with self.assertRaises(self.a.ToolError) as ctx:
            self.call('multi_edit', path='a', batch_id=token, edits=fixes)
        self.assertIn('retry takes no path', str(ctx.exception))
        self.ws.session_uuid = 'another'
        with self.assertRaisesRegex(self.a.ToolError, 'expired'):
            self.call('multi_edit',batch_id=token,edits=fixes)
        self.ws.session_uuid = 'abc12345'
        with patch.object(self.ws,'_run_hooks') as hooks, patch.object(self.ws,'_approve',return_value=True) as approve:
            self.call('multi_edit',batch_id=token,edits=fixes)
            self.assertEqual(approve.call_count,1)
            self.assertEqual(len(hooks.call_args_list[0].args[1]['arguments']['edits']),4)
        self.assertEqual((self.root/'a').read_text(),'done\n    return 2\n')
        self.assertEqual((self.root/'b').read_text(),'end\n')
        with self.assertRaisesRegex(self.a.ToolError, 'expired'):
            self.call('multi_edit',batch_id=token,edits=fixes)

    def test_concurrent_batch_claim(self):
        import threading
        from concurrent.futures import ThreadPoolExecutor
        self.put('a', 'one')
        initial = dict(path='a', edits=[dict(old_string='wrong', new_string='two')])
        token = self.ws.run_tool('multi_edit', initial).data['batch_id']
        gate = threading.Barrier(2)
        def claim():
            gate.wait(timeout=5)
            return self.ws.run_tool('multi_edit', dict(batch_id=token, edits=[dict(index=1, old_string='one')]))
        with ThreadPoolExecutor(max_workers=2) as pool:
            jobs = [pool.submit(claim) for _ in range(2)]
            outcomes = [job.result(timeout=10) for job in jobs]
        self.assertEqual(sum(o.ok for o in outcomes), 1)
        self.assertEqual([o.data['error_kind'] for o in outcomes if not o.ok], ['stale_batch'])
        self.assertEqual((self.root/'a').read_text(), 'two')

    def test_retry_conflicts(self):
        self.put('a','aaa')
        self.put('b','old')
        args = dict(path='a',edits=[dict(old_string='aa',new_string='x'),dict(path='b',old_string='old',new_string='new')])
        def retry():
            failed = self.ws.run_tool('multi_edit',args)
            self.assertEqual(failed.data['error_kind'],'ambiguous_match')
            return dict(batch_id=failed.data['batch_id'],edits=[dict(index=1,old_string='aaa')])
        fix = retry()
        self.put('b','old modified')
        with self.assertRaisesRegex(self.a.ToolError,'conflict'):
            self.call('multi_edit',**fix)
        self.assertEqual((self.root/'a').read_text(),'aaa')
        fix = retry()
        with patch.object(self.a.time,'monotonic',return_value=float('inf')), self.assertRaisesRegex(self.a.ToolError,'expired'):
            self.call('multi_edit',**fix)
        fix = retry()
        with patch.object(self.ws,'_approve',return_value=False), self.assertRaisesRegex(self.a.ToolError,'denied'):
            self.call('multi_edit',**fix)
        self.assertEqual((self.root/'b').read_text(),'old modified')
        self.assertEqual((self.root/'a').read_text(),'aaa')

    def test_batch_failure_context(self):
        self.put('a', 'start')
        self.put('b', 'def example():\n    return 123\n')
        edits = [dict(path='a', old_string='start', new_string='middle'),
                 dict(path='b', old_string='123', new_string='456'),
                 dict(path='./a', old_string='middle', new_string='done'),
                 dict(path='./b', old_string='def example():\n    return 124', new_string='')]
        with self.assertRaises(self.a.ToolError) as error:
            self.call('multi_edit', edits=edits)
        for part in ('edit 4/4', '-    return 124', '+    return 456', 'No files were modified', 'earlier edits'):
            self.assertIn(part, str(error.exception))
        self.assertEqual((self.root/'a').read_text(), 'start')
        self.assertIn('123', (self.root/'b').read_text())
        self.call('multi_edit', edits=edits[:-1])
        self.assertEqual((self.root/'a').read_text(), 'done')
        self.put('c','xx')
        with self.assertRaises(self.a.ToolError):
            self.call('multi_edit', path='c', edits=[dict(old_string='x', new_string='', replace_all='false')])
        self.assertEqual((self.root/'c').read_text(), 'xx')
        self.call('edit_file',path='c',old_string='xx',new_string='')
        self.assertEqual((self.root/'c').read_text(), '')
        (self.root/'crlf').write_bytes(b'a\r\nb\r\n')
        self.call('edit_file',path='crlf',old_string='a',new_string='x\ny')
        self.assertEqual((self.root/'crlf').read_bytes(), b'x\r\ny\r\nb\r\n')

    def test_wire_parameter_isolation(self):
        seen = set()
        def visit(value):
            if isinstance(value, (dict,list)):
                self.assertNotIn(id(value), seen)
                seen.add(id(value))
                for item in (value.values() if isinstance(value,dict) else value):
                    visit(item)
        visit(self.a.TOOL_SCHEMAS)
        client = self.a.ChatClient('https://offline.invalid/v1', '', 'offline')
        reply = io.BytesIO(b'{"choices":[{"message":{"role":"assistant","content":"ok"},"finish_reason":"stop"}]}')
        with patch('urllib.request.urlopen', return_value=reply) as send:
            client.chat([{'role':'user','content':'test'}], self.a.tool_schemas(self.ws))
        body = json.loads(send.call_args.args[0].data)
        fields = {t['function']['name']: t['function']['parameters']['properties'] for t in body['tools']}
        for name,key,word in [('read_file','char_limit','Characters'),('search','start_line','First line'),
                              ('search','end_line','Last line'),('run_command','tail_lines','stdout'),('list_dir','depth','Directory')]:
            self.assertIn(word, fields[name][key]['description'])

    def call(self, name, **args):
        return self.ws.dispatch(name, args)

    def test_search(self):
        self.put('one.txt', 'red\nred\nred\nblue\nnext\n')
        with patch.object(self.a, 'open', wraps=open, create=True) as opened:
            out = self.call('search', patterns=['red','blue','missing'], max_per_pattern=1, context=1)
            self.assertEqual(sum(str(c.args[0]).endswith('one.txt') for c in opened.call_args_list), 1)
        for x in ['red (1','blue (1','missing (0','> one.txt:5: next']:
            self.assertIn(x,out)
        self.assertIn('=== one.txt',self.call('search', patterns=['blue','red'],group_by='file'))
        with self.assertRaises(self.a.ToolError):
            self.call('search', patterns=['bad('])

    def test_symbols(self):
        cases = [
            ('api.cjs','exports.fetch = async function(a) {\n return "}";\n}\n','fetch'),
            ('mod.js','module.exports.test = () => {\n return 1;\n};','test'),
            ('index.mjs','export async function run() {\n return `}`;\n}','run'),
            ('cli','#!/usr/bin/env node\nfunction main() {\n return 1;\n}','main'),
            ('x.ts','export class Api {\n public get(id: number): number {\n return id;\n }\n}','Api.get'),
            ('x.java','class App {\n static void start() {\n // }\n }\n}','App.start'),
            ('x.cpp','int add(int a, int b) {\n return a+b;\n}','add'),
            ('x.go','package app\nfunc (c *Client) Run() {\n println(1)\n}','Client.Run'),
            ('x.rs','impl Thing {\n pub fn run() {\n }\n}','Thing.run'),
            ('x.php','<?php\nfunction run() {\n return 1;\n}','run'),
            ('x.lua','local function run()\n return 1\nend','run'),
            ('x.rb','class A\n def run\n  1\n end\nend','A.run'),
            ('x.cmd',':build\necho building\n:next\necho done','build'),
            ('x.zsh','function build {\n echo ok\n}','build'),
            ('script','#!/usr/bin/env bash\nbuild() {\n cat <<EOF\n}\nEOF\n echo ${HOME}\n}','build'),
            ('test.ps1', 'function global:Get-Config {\n @"\n}\n"@\n return 1\n}', 'Get-Config'),
            ('lib.psm1','class AppConfig {\n [void] Load() {\n }\n}','AppConfig.Load'),
        ]
        for path,src,name in cases:
            with self.subTest(path=path):
                self.put(path,src+'\n// AFTER\n')
                out = self.call('read_symbol',path=path,symbols=[name])
                self.assertIn('=== '+name+' [',out)
                self.assertNotIn('AFTER',out)
                self.assertIn('heuristic',out)
                self.assertIn('declaration',self.call('read_file_outline',path=path))
                if path in ('script','test.ps1'):
                    self.assertIn('return 1' if path=='test.ps1' else 'echo ${HOME}',out)

    def test_csharp(self):
        self.put('Api.cs', 'namespace Demo;\npublic partial class Api {\n [Route("}")]\n public async Task<int> Get(int id) {\n return id;\n }\n public int Get(string name) => 2;\n public int Value { get; init; }\n}\n')
        query = lambda name:self.call('read_symbol',path='Api.cs',symbols=[name])
        self.assertIn('ambiguous',query('Api.Get'))
        self.assertIn('return id;',query('Demo.Api.Get(int)'))
        self.assertIn('=> 2;',query('Api.Get(string)'))
        self.assertIn('get; init;',query('Api.Value'))
        self.put('App.csproj','<Project/>')
        self.assertIn('syntax OK',self.call('diagnostics',paths=['App.csproj']))

    @unittest.skipUnless(shutil.which('node'), 'Node unavailable')
    def test_node(self):
        marker = self.root/'executed'
        self.put('package.json','{"type":"module"}')
        self.put('lib.js','export const id = 1;')
        self.put('bad.cjs','export const invalid = 2;')
        self.put('entry.mjs','export default 42;')
        self.put('bin', '#!/usr/bin/env node\nthrow new Error("must not run")')
        self.put('run.cjs',f'require("fs").writeFileSync({json.dumps(str(marker))}, "ran");')
        self.put('page.html','<html>\n<script type="module">export const id = 1;</script>\n<script>\nconst = 42;\n</script>')
        out = self.call('diagnostics',paths=['lib.js','bad.cjs','entry.mjs','bin','run.cjs','page.html'])
        for name in ('lib.js','entry.mjs','bin','run.cjs'):
            self.assertIn(name+': syntax OK',out)
        self.assertIn('bad.cjs:1: error',out)
        self.assertIn('page.html:4: error',out)
        self.assertFalse(marker.exists())
        embedded = self.call('diagnostics',paths=[str(self.source)],checks=['embedded_js'])
        self.assertEqual(embedded.count('syntax OK'), 2, embedded)
        self.assertNotIn('error:', embedded)
        self.put('package.json','{"type":"commonjs"}')
        self.assertIn('error', self.call('diagnostics',paths=['lib.js']))

    def test_scripts(self):
        marker=self.root/'executed'
        self.put('test.sh',f'#!/bin/bash\ntouch "{marker}"\n')
        self.put('bad.sh','#!/bin/sh\nif true; then\n')
        out=self.call('diagnostics', paths=['test.sh','bad.sh'])
        self.assertIn('syntax OK',out)
        self.assertIn('error',out)
        self.assertFalse(marker.exists())
        self.put('test.ps1','function Read-X {')
        with patch('shutil.which',return_value=None):
            out=self.call('diagnostics',paths=['test.ps1'])
            self.assertIn('skipped',out)
            self.assertIn('unclosed',out)
        self.put('dup.py','def go(): pass\ndef go(): pass\n')
        self.assertIn('duplicate go',self.call('diagnostics',paths=['dup.py'],checks=['duplicate_definitions']))

    def test_observe(self):
        # observe_paths 写了不存在的路径不能静默失效
        out = self.call('run_command',command='echo hi',timeout_seconds=5,observe_paths=['typo.txt'])
        self.assertIn('observe_paths',out)
        self.assertIn('不存在',out)
        # 命令输出里的 ANSI 颜色码不进结果（pwsh 的报错就带颜色）
        ansi = self.call('run_command',command="printf '\\033[31;1mboom\\033[0m'",timeout_seconds=5)
        self.assertNotIn('\x1b',ansi)
        self.assertIn('boom',ansi)
        self.put('a.txt','a')
        self.call('edit_file',path='a.txt',old_string='a',new_string='b')
        self.call('run_command',command='printf c > a.txt',timeout_seconds=5,observe_paths=['a.txt'])
        log=self.call('get_changes',scope='activity')
        self.assertIn(' direct ',log)
        self.assertIn(' observed ',log)
        # 精确 old_string 能匹配上就说明内容已知：shell 改了文件也不会
        # 再要求重读（以前这里必须报 conflict）。
        self.call('edit_file',path='a.txt',old_string='c',new_string='d')
        self.assertIn('d',self.call('read_file',path='a.txt'))
        # 匹配不上时仍然是自然失败（不是 conflict）。
        with self.assertRaisesRegex(self.a.ToolError,'old_string not found'):
            self.call('edit_file',path='a.txt',old_string='gone',new_string='e')
        # 整文件覆盖（write_file）仍要求最近读过：重新读一次再写。
        self.call('read_file',path='a.txt')
        self.call('write_file',path='a.txt',content='w')
        with self.a._CHANGE_JOURNAL.watch(self.ws._checkpoint_namespace(),[str(self.root/'a.txt')],'observed'):
            self.call('edit_file',path='a.txt',old_string='w',new_string='d')
        self.assertIn(' concurrent ',self.call('get_changes',scope='activity'))
        self.ws.session_uuid='abcd1234'
        self.assertNotIn('a.txt',self.call('get_changes',scope='activity'))

    def test_model_request_budget(self):
        a=self.a
        calls=[]
        for i in range(4):
            self.put(f'{i}.txt',str(i)*16000)
            calls.append(dict(type='function',id=f'call_{i}',function=dict(name='read_file',arguments=json.dumps(dict(path=f'{i}.txt',numbered=False)))))
        sent=[]
        def capture(req,*args,**kw):
            sent.append(json.loads(req.data))
            msg={'role':'assistant','content':'ok'} if len(sent)>1 else {'role':'assistant','content':'','tool_calls':calls}
            response=io.BytesIO(json.dumps({'choices':[{'message':msg,'finish_reason':'stop' if len(sent)>1 else 'tool_calls'}]}).encode())
            response.status=200
            response.headers={}
            return response
        client=a.ChatClient('https://mock.invalid/v1','','synthetic',max_retries=0)
        with patch('urllib.request.urlopen',capture):
            a.run_turn(client,self.ws,[{'role':'user','content':'test'}],3)
        self.assertEqual(len(sent),2)
        results=[m for m in sent[1]['messages'] if m['role']=='tool']
        self.assertEqual([m['tool_call_id'] for m in results],[x['id'] for x in calls])
        total=sum(len(m['content']) for m in results)
        self.assertLessEqual(total,40000)
        for i,m in enumerate(results):
            match=re.search(r'saved: (.*?)\]',m['content'])
            self.assertIsNotNone(match,m['content'][:120])
            self.assertEqual(Path(match[1]).read_text(),str(i)*16000)
        print('模型下一请求工具文本',total,'原始',64000)


if __name__=='__main__':
    unittest.main()
