"""用本地 HTTP 网关核对缓存降级时真正发出的请求。"""
import importlib.util
import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest.mock import patch


class Gateway(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        self.server.calls.append(body)
        code, detail = self.server.replies.pop(0) if self.server.replies else (200, '')
        if code != 200:
            result = {'error': detail}
        elif self.path.endswith('/messages'):
            result = {'type':'message','content':[{'type':'text','text':'OK'}], 'stop_reason':'end_turn'}
        elif self.path.endswith('/responses'):
            result = {'status':'completed','output':[{'type':'message','role':'assistant',
                      'content':[{'type':'output_text','text':'OK'}]}]}
        else:
            result = {'choices':[{'message':{'role':'assistant','content':'OK'},'finish_reason':'stop'}]}
        data = json.dumps(result).encode()
        self.send_response(code)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class CacheGateway(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        home = tempfile.TemporaryDirectory(dir=Path.cwd())
        cls.addClassCleanup(home.cleanup)
        with patch.dict(os.environ, HOME=home.name, BENBEN_CONFIG=home.name + '/config.json'):
            spec = importlib.util.spec_from_file_location('cache_test_agent', Path(__file__).resolve().parents[1] / 'benben-agent.py')
            cls.a = importlib.util.module_from_spec(spec)
            sys.modules[spec.name] = cls.a
            cls.addClassCleanup(sys.modules.pop, spec.name)
            spec.loader.exec_module(cls.a)
        cls.server = HTTPServer(('127.0.0.1', 0), Gateway)
        cls.addClassCleanup(cls.server.server_close)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.addClassCleanup(cls.server.shutdown)
        cls.messages = [{'role':'system','content':'test'}, {'role':'user','content':'hello'}]

    def setUp(self):
        self.server.calls = []
        self.server.replies = []
        self.a._CACHE_REJECTIONS.clear()

    def client(self, kind='ChatClient', name='local', model='unlisted'):
        client = getattr(self.a, kind)('http://127.0.0.1:%d/v1' % self.server.server_port,
                                      'dummy', model, max_retries=0, timeout=4)
        client._cache_connection = name
        client.cache_key = 'stable'
        return client

    def test_protocols(self):
        for kind in ('ChatClient', 'ResponsesClient', 'AnthropicClient'):
            field = 'cache_control' if kind == 'AnthropicClient' else 'prompt_cache_key'
            for stream in (False, True):
                for code in (400, 422):
                    with self.subTest(kind=kind, stream=stream, code=code):
                        self.setUp()
                        self.server.replies = [(code, 'unknown field ' + field)]
                        client = self.client(kind)
                        reply = client.chat(self.messages, [], on_delta=(lambda *_: None) if stream else None)
                        self.assertEqual(reply['content'], 'OK')
                        self.client(kind).chat(self.messages, [])
                        self.assertEqual([field in json.dumps(p) for p in self.server.calls], [True, False, False])
                        self.assertEqual([bool(p.get('stream')) for p in self.server.calls], [stream, stream, False])
                        self.assertTrue(client.supports_stream_options)

    def test_scope_and_expiry(self):
        self.server.replies = [(400, 'unsupported prompt_cache_key')]
        client = self.client()
        client.chat(self.messages, [])
        for other in (self.client(model='other'), self.client(name='other'), self.client('ResponsesClient')):
            other.chat(self.messages, [])
            self.assertIn('prompt_cache_key', self.server.calls[-1])
        self.a._CACHE_REJECTIONS[client._cache_scope()] = 0
        client.chat(self.messages, [])
        self.assertIn('prompt_cache_key', self.server.calls[-1])

    def test_no_replay(self):
        for code, error in [(400, 'unknown model; body: prompt_cache_key'),
                            (400, {'message':'unsupported temperature', 'param':'temperature', 'input':{'prompt_cache_key':'stable'}}),
                            (400, 'invalid model'), (422, 'invalid prompt_cache_key length'),
                            (500, 'unsupported prompt_cache_key'), (400, 'unknown model')]:
            self.server.calls.clear()
            self.server.replies = [(code, error)]
            with self.assertRaises(self.a.ChatError):
                self.client().chat(self.messages, [], on_delta=lambda *_: None)
            self.assertEqual(len(self.server.calls), 1)
            self.assertFalse(self.a._CACHE_REJECTIONS)
        for emitted in (True, False):
            client = self.client()
            cancel = threading.Event()
            def partial(messages, tools, on_delta, cancel_event):
                if emitted:
                    on_delta('content', 'partial')
                else:
                    cancel_event.set()
                raise self.a._CacheOptionRejected('unsupported prompt_cache_key')
            with patch.object(client, '_chat_with_mode', side_effect=partial) as run:
                with self.assertRaises(self.a.ChatError if emitted else self.a.ChatCancelled):
                    client.chat(self.messages, [], on_delta=lambda *_: None, cancel_event=cancel)
                self.assertEqual(run.call_count, 1)


if __name__ == '__main__':
    unittest.main()
