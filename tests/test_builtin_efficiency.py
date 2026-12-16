"""内置工具端到端回归，所有数据使用临时工作区。"""
import importlib.util
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest.mock import patch


class Builtins(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory(dir=Path.cwd())
        cls.addClassCleanup(temp.cleanup)
        env = patch.dict(os.environ, HOME=temp.name, BENBEN_CONFIG=temp.name + '/config.json')
        env.start()
        cls.addClassCleanup(env.stop)
        cls.root = Path(temp.name) / 'fixtures'
        cls.root.mkdir()
        source = Path(__file__).resolve().parents[1] / 'benben-agent.py'
        spec = importlib.util.spec_from_file_location('builtin_agent', source)
        cls.a = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = cls.a
        cls.addClassCleanup(sys.modules.pop, spec.name)
        spec.loader.exec_module(cls.a)
        cls.ws = cls.a.Workspace(str(cls.root))
        (cls.root/'sample.py').write_text('class A:\n    @staticmethod\n    def go():\n        return 42\nclass B:\n    async def go(self): return 99\n', encoding='utf8')

    def call(self, name, **args):
        return self.ws.dispatch(name, args)

    def test_search(self):
        (self.root/'huge.txt').write_text('filler\n' * 300000 + 'needle\n', encoding='utf8')
        self.assertIn('300001: needle', self.call('search', path='huge.txt', pattern='needle'))
        self.assertIn('300001: needle', self.call('search', path='.', pattern='needle'))
        with (self.root/'large.txt').open('wb') as f:
            f.truncate(9 * 1024 * 1024)
        result = self.call('search', path='.', pattern='needle')
        self.assertIn('oversized', result)
        self.assertIn('large.txt', result)
        self.assertIn('read_file:', self.call('search_tools', query='读取文件'))

    def test_ranges(self):
        result = self.call('read_file', path='sample.py', ranges=[[5,6],[1,2],[2,3]])
        self.assertEqual(result.count('@staticmethod'), 1)
        self.assertNotIn('return 42', result)
        self.assertIn('6 |', result)
        self.assertIn('budget', self.call('read_file', path='sample.py', ranges=[[1,5]], limit=2))
        with self.assertRaises(self.a.ToolError):
            self.call('read_file', path='sample.py', ranges=[[3,1]])
        result = self.call('read_files', paths=['sample.py','sample.py'], ranges_by_path=[[[1,1]],[[5,5]]])
        self.assertIn('class A', result)
        self.assertIn('class B', result)
        self.assertNotIn('return', result)

    def test_symbols_and_diagnostics(self):
        result = self.call('read_symbol', path='sample.py', symbols=['A.go','missing'])
        self.assertIn('@staticmethod', result)
        self.assertIn('return 42', result)
        self.assertIn('not found', result)
        self.assertIn('ambiguous', self.call('read_symbol', path='sample.py', symbols=['go']))
        signature = self.call('read_symbol', path='sample.py', symbols=['B.go'], signatures_only=True)
        self.assertIn('async def go(self):', signature)
        self.assertNotIn('return 99', signature)
        (self.root/'bad.json').write_text('{  \n')
        (self.root/'ok.xml').write_text('<root/>')
        (self.root/'bad.py').write_text('def (')
        out = self.call('diagnostics', paths=['sample.py','bad.json','bad.py','ok.xml'])
        for fragment in ['bad.json: error','bad.py: error','trailing whitespace','sample.py: syntax OK','ok.xml: syntax OK']:
            self.assertIn(fragment, out)

    def test_tree_changes(self):
        sub = self.root / 'folder'
        sub.mkdir()
        path = sub / 'edit.txt'
        path.write_text('before\n')
        tree = self.call('list_dir', depth=2, with_size=False, exclude=['sample.*'])
        self.assertIn('  edit.txt', tree)
        self.assertNotIn('sample.py', tree)
        first = self.a.create_session('local', str(self.root))
        second = self.a.create_session('local', str(self.root))
        self.ws.session_uuid = first.uuid
        self.call('edit_file', path='folder/edit.txt', old_string='before', new_string='after')
        self.ws.session_uuid = second.uuid
        self.assertNotIn('before', self.call('get_changes', paths=['folder/edit.txt'], output='diff'))
        self.ws.session_uuid = first.uuid
        out = self.call('get_changes', paths=['folder/edit.txt'], output='diff')
        self.assertIn('-before', out)
        self.assertIn('+after', out)
        self.call('undo')
        self.assertEqual(path.read_text(), 'before\n')

    def test_output(self):
        out = self.call('run_command', command="printf 'FAIL item\\na\\nb\\nlast\\n'", timeout_seconds=5, output='summary', tail_lines=1)
        self.assertIn('FAIL item', out)
        self.assertIn('last', out)
        self.assertIn('2 lines omitted', out)
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args): pass
            def do_GET(self):
                self.send_response(200)
                self.send_header('Content-Type','application/json')
                self.end_headers()
                self.wfile.write(b'{"data":[{"id":3},{"id":5}],"other":"omit-me"}')
        with HTTPServer(('127.0.0.1',0), Handler) as server:
            threading.Thread(target=server.handle_request, daemon=True).start()
            out = self.call('http_request', url='http://127.0.0.1:%d/' % server.server_port, select='data[*].id')
            self.assertIn('[3, 5]', out)
            self.assertNotIn('omit-me', out)

    def test_protocol_payloads(self):
        schemas = self.a.tool_schemas(self.ws)
        for client, reply in [(self.a.ChatClient, dict(choices=[dict(message=dict(role='assistant',content='ok'),finish_reason='stop')])),
                              (self.a.ResponsesClient, dict(status='completed',output=[dict(type='message',role='assistant',content=[dict(type='output_text',text='ok')])])),
                              (self.a.AnthropicClient, dict(type='message',content=[dict(type='text',text='ok')],stop_reason='end_turn'))]:
            c = client('https://mock.invalid/v1','','local',max_retries=0)
            sent = []
            def capture(req,*args,**kw):
                sent.append(req.data)
                response = io.BytesIO(json.dumps(reply).encode())
                response.status = 200
                response.headers = {}
                return response
            with patch('urllib.request.urlopen',capture):
                for tools in ([], schemas, schemas):
                    c.chat([dict(role='user',content='ok')], tools)
            self.assertEqual(sent[1], sent[2])
            tools = json.loads(sent[1])['tools']
            names = [x.get('function',x)['name'] for x in tools]
            for name in ('read_symbol','get_changes','diagnostics'):
                self.assertEqual(names.count(name), 1)
            print(client.__name__,len(names),'工具，额外字节',len(sent[1])-len(sent[0]))


if __name__ == '__main__':
    unittest.main()
