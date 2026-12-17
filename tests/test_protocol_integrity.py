"""Offline protocol regressions. No model credentials or live endpoints needed."""
import io
import importlib.util
import json
from pathlib import Path
import socket
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('agent', ROOT / 'benben-agent.py')
a = importlib.util.module_from_spec(spec)
spec.loader.exec_module(a)
USER = {'role': 'user', 'content': 'hello'}
TOOL = {'type': 'function', 'function': {'name': 'lookup', 'parameters': {'type': 'object', 'properties': {}}}}
FC = {'type': 'function_call', 'name': 'lookup', 'call_id': 'c1', 'arguments': '{}'}


def client(cls, name='test', **kwargs):
    return cls('https://test.invalid', '', name, max_retries=0, **kwargs)


def stream(c, events):
    data = ''.join('data: ' + (json.dumps(e) if isinstance(e, dict) else e) + '\n\n' for e in events)
    with patch.object(c, '_open_stream', return_value=io.BytesIO(data.encode())), \
            patch.object(c, '_chat_once', side_effect=AssertionError('unexpected empty retry')):
        return c.chat([USER], [TOOL], on_delta=lambda *_: None)


def chat_call(args, ident='c1'):
    return {'id': ident, 'type': 'function', 'function': {'name': 'write_file', 'arguments': args}}


class Transport(unittest.TestCase):
    def test_buffered_and_idle(self):
        c = client(a.ChatClient)
        c.stream_idle_timeout = 0.2
        with self.subTest('socket'):
            left, right = socket.socketpair()
            with left, right, left.makefile('rb') as f:
                # Keep peer open: no further packet may be needed to drain buffered data.
                right.sendall(b'data: {"id":1}\n\ndata: {"id":2}\n\n')
                timer = threading.Timer(2, right.close)
                timer.start()
                try:
                    events = c._iter_sse(f)
                    self.assertEqual([next(events), next(events)], [{'id': 1}, {'id': 2}])
                    start = time.monotonic()
                    with self.assertRaisesRegex(a.ChatError, 'idle timeout'):
                        next(events)
                    self.assertLess(time.monotonic() - start, 1.5)
                finally:
                    timer.cancel()
                    timer.join()

    def test_records(self):
        c = client(a.ChatClient)
        raw = '\ufeff: ping\r\nevent: test\r\ndata: {"key":\r\ndata: "中文"}\r\n\r\ndata: [DONE]'.encode()
        class Bytes(io.BytesIO):
            def read1(self, n):
                return self.read(1)
        self.assertEqual(list(c._iter_sse(Bytes(raw))), [{'type': 'test', 'key': '中文'}, a._SSE_DONE])
        with self.assertRaises(a.ChatError):
            list(c._iter_sse(io.BytesIO(b'data: {bad}\n\n')))

    def test_json_cancel(self):
        c = client(a.ChatClient)
        left, right = socket.socketpair()
        with left, right, left.makefile('rb') as f:
            f.headers = {'Content-Type': 'application/json'}
            cancel = threading.Event()
            timer = threading.Timer(0.05, cancel.set)
            timer.start()
            left.settimeout(2)
            with self.assertRaises(a.ChatCancelled):
                c._direct_json_response(f, cancel)
            timer.join()
        bad = io.BytesIO(b'{')
        bad.headers = {'Content-Type': 'application/json'}
        with self.assertRaises(a.ChatError):
            c._direct_json_response(bad)
        self.assertTrue(bad.closed)

    def test_negotiation(self):
        c = client(a.ChatClient, temperature=0.1, max_tokens=50)
        requests = []
        def post(url, payload, **kwargs):
            requests.append(payload)
            for field in ('max_tokens', 'temperature'):
                if field in payload:
                    c._check_cache_rejection(400, 'Unsupported parameter: ' + field, payload)
            return {'choices': [{'message': {'content': 'ok'}, 'finish_reason': 'stop'}]}
        with patch.object(c, '_request', side_effect=post):
            for _ in range(2):
                self.assertEqual(c.chat([USER], [])['content'], 'ok')
        self.assertEqual(len(requests), 4)
        self.assertEqual(requests[-1]['max_completion_tokens'], 50)
        self.assertNotIn('temperature', requests[-1])


class Protocols(unittest.TestCase):
    def test_models(self):
        data = a.extract_remote_model_info({'data': [
            {'id': 'M', 'supported_endpoint_types': ['openai', 'anthropic', 'gemini']},
            {'id': 'R', 'supported_endpoint_types': ['openai-responses']}]})
        self.assertEqual(set(data['m']['api_formats']), set(a.API_FORMATS) - {'openai-responses'})
        self.assertEqual(data['r']['api_formats'], ['openai-responses'])

    def test_chat(self):
        c = client(a.ChatClient, 'deepseek-test')
        r = stream(c, [{'choices': [{'delta': {'refusal': 'no'}, 'finish_reason': 'stop'}]}, '[DONE]'])
        self.assertEqual((r['content'], c.last_finish_reason), ('no', 'refusal'))
        r = c._finalize({'choices': [{'message': {'refusal': 'no', 'content': None}, 'finish_reason': 'stop'}]})
        self.assertEqual(r['content'], 'no')
        parts = ['{"a":', '{"foo":"x"}', '}']
        events = [{'choices': [{'delta': {'tool_calls': [chat_call(p)]}}]} for p in parts]
        events[0]['choices'][0]['delta']['reasoning_content'] = 'state'
        events[-1]['choices'][0]['finish_reason'] = 'tool_calls'
        r = a.clean_assistant_message(stream(c, events + ['[DONE]']))
        self.assertEqual(r['tool_calls'][0]['function']['arguments'], ''.join(parts))
        self.assertEqual(c._build_payload([USER, r], [])['messages'][-1]['reasoning_content'], 'state')
        self.assertNotIn('reasoning_content', c._build_payload([USER, r, USER], [])['messages'][1])
        self.assertNotIn('_chat_reasoning', c._build_payload([r], [])['messages'][0])

    def test_bad_tool_batch_never_dispatched(self):
        for reason, suffix in [('length', ''), ('tool_calls', ','), ('tool_calls', 'bad')]:
            with self.subTest(reason=reason, suffix=suffix), tempfile.TemporaryDirectory(dir=ROOT) as root:
                ws = a.Workspace(root, allow_shell=False)
                c = client(a.ChatClient)
                dest = Path(root) / 'must_not_exist'
                args = json.dumps({'path': str(dest), 'content': 'half'})
                invalid = args[:-1] + suffix if suffix else args
                calls = [chat_call(args), chat_call(invalid, 'c2')]
                replies = [{'choices': [{'message': {'tool_calls': calls}, 'finish_reason': reason}]},
                           {'choices': [{'message': {'content': 'done'}, 'finish_reason': 'stop'}]}]
                history = [dict(USER)]
                with patch.object(c, '_request', side_effect=replies) as post:
                    self.assertTrue(a.run_turn(c, ws, history, 2, emit=lambda *_: None))
                self.assertFalse(dest.exists())
                sent = post.call_args_list[-1].args[1]['messages']
                results = [m for m in sent if m['role'] == 'tool']
                self.assertEqual([m['tool_call_id'] for m in results], ['c1', 'c2'])
                self.assertTrue(all('no tools ran' in m['content'] for m in results))

    def test_incomplete_markers_and_replay_override(self):
        c = a.build_client(a.Connection('https://test.invalid', 'alias', 'openai-chat-completions',
                                        model_info={'replay_reasoning_content': True}))
        self.assertTrue(c.replay_reasoning)
        complete = {'message': {'tool_calls': [chat_call('{}')]}}
        c._finalize({'choices': [complete]})
        self.assertTrue(c.last_result.completed)
        with self.assertRaisesRegex(a.ChatError, 'finish_reason'):
            c._finalize({'choices': [dict(complete, finish_reason=None)]})
        with self.assertRaisesRegex(a.ChatError, 'finish_reason'):
            stream(c, [{'choices': [{'delta': complete['message']}]}])
        msg = stream(c, [{'choices': [{'delta': {'tool_calls': [chat_call('{}')]}, 'finish_reason': 'tool_calls'}]}])
        self.assertTrue(msg['_tool_error'])
        self.assertFalse(c.last_result.completed)
        stream(c, [{'choices': [{'delta': {'content': 'ok'}, 'finish_reason': 'stop'}]}, '[DONE]'])
        self.assertTrue(c.last_result.completed)
        with self.assertRaises(a.ChatError):
            a._tool_batch_error({'tool_calls': [chat_call('{}'), chat_call('{}')]}, 'tool_calls')
        with self.assertRaises(a.ChatError):
            client(a.ResponsesClient)._finalize({'output': [dict(FC, call_id='')]})
        with self.assertRaises(a.ChatError):
            client(a.AnthropicClient)._finalize({'content': [{'type': 'tool_use', 'id': 'id', 'name': 'lookup', 'input': {}}]})

    def test_responses_order(self):
        c = client(a.ResponsesClient)
        rs = {'type': 'reasoning', 'id': 'rs_1', 'summary': [], 'encrypted_content': 'opaque'}
        r = a.clean_assistant_message(c._finalize({'output': [rs, FC], 'status': 'completed'}))
        history = [USER, r, {'role': 'tool', 'tool_call_id': 'c1', 'content': 'blue'}]
        payload = c._build_payload(history, [TOOL])
        self.assertEqual(payload['input'][1:3], [rs, FC])
        self.assertFalse(payload['store'])
        self.assertFalse(payload['tools'][0]['strict'])
        self.assertIn('reasoning.encrypted_content', payload['include'])
        other = client(a.ResponsesClient, 'different')
        with patch.object(other, '_request', return_value={'output': 'ok'}) as post:
            other.chat(history, [])
        self.assertNotIn('opaque', json.dumps(post.call_args.args[1]))
        plain = a.clean_assistant_message(c._finalize({'output': [dict(rs, encrypted_content=None), FC]}))
        self.assertEqual(c._build_payload([plain], [TOOL])['input'], [FC])
        self.assertIn('opaque', json.dumps(history))

    def test_responses_stream(self):
        c = client(a.ResponsesClient)
        events = [{'type': 'response.output_text.delta', 'delta': 'ab', 'output_index': 1},
                  {'type': 'response.output_text.done', 'text': 'abc', 'output_index': 1},
                  {'type': 'response.reasoning_summary_text.done', 'text': 'sum', 'output_index': 0},
                  {'type': 'response.completed', 'response': {'status': 'completed', 'output': []}}]
        r = stream(c, events)
        self.assertEqual((r['content'], r['reasoning_content']), ('abc', 'sum'))
        stream(c, events[:1])
        self.assertTrue(c.last_stream_incomplete)
        self.assertFalse(c.last_result.completed)
        with self.assertRaisesRegex(a.ChatError, 'example'):
            stream(c, [{'type': 'error', 'message': 'example'}])
        for status in ['failed', 'cancelled', 'in_progress', 'queued', 'incomplete']:
            with self.assertRaises(a.ChatError):
                c._finalize({'status': status, 'output': []})
        added = {'type': 'response.output_item.added', 'output_index': 0, 'item': FC}
        for tail in [[], ['[DONE]']]:
            with self.assertRaises(a.ChatError):
                stream(c, [added] + tail)
        r = stream(c, [added, dict(added, type='response.output_item.done'), '[DONE]'])
        self.assertTrue(c.last_result.completed)
        self.assertEqual(r['tool_calls'][0]['id'], 'c1')

    def test_anthropic(self):
        c = client(a.AnthropicClient, max_tokens=1300, reasoning=a.ReasoningConfig('medium'))
        self.assertLess(c._build_payload([USER], [])['thinking']['budget_tokens'], 1300)
        blocks = [{'type': 'text', 'text': 'first'}, {'type': 'thinking', 'thinking': 't', 'signature': 's'},
                  {'type': 'tool_use', 'id': 'x', 'name': 'lookup', 'input': {}}, {'type': 'text', 'text': 'after'}]
        r = c._finalize({'content': blocks, 'stop_reason': 'tool_use'})
        self.assertEqual(a._anthropic_assistant_blocks(a.clean_assistant_message(r)), blocks)
        for raw, finish in [('pause_turn', 'pause'), ('refusal', 'refusal'), ('model_context_window_exceeded', 'length')]:
            c._finalize({'content': [], 'stop_reason': raw})
            self.assertEqual(c.last_finish_reason, finish)
        with self.assertRaises(a.ChatError):
            stream(c, [{'type': 'content_block_start', 'index': 0, 'content_block': blocks[2]},
                       {'type': 'content_block_delta', 'index': 0, 'delta': {'type': 'input_json_delta', 'partial_json': '{'}},
                       {'type': 'content_block_stop', 'index': 0}, {'type': 'message_stop'}])

    def test_gemini(self):
        c = client(a.GeminiClient, 'gemini-3-pro', reasoning=a.ReasoningConfig('off'))
        self.assertEqual(c._thinking_config()['thinkingLevel'], 'LOW')
        parts = [{'text': 'a', 'thoughtSignature': 'one'},
                 {'functionCall': {'id': 'x', 'name': 'lookup', 'args': {}}, 'thoughtSignature': 'two'},
                 {'text': 'b', 'thoughtSignature': 'three'}, {'text': ''}]
        event = {'candidates': [{'content': {'parts': parts}}]}
        with self.assertRaises(a.ChatError):
            stream(c, [event])
        r = stream(c, [event, {'candidates': [{'finishReason': 'STOP'}]}])
        self.assertEqual(a._gemini_assistant_parts(a.clean_assistant_message(r)), parts[:-1])
        with self.assertRaisesRegex(a.ChatError, 'MALFORMED_FUNCTION_CALL'):
            stream(c, [{'candidates': [{'finishReason': 'MALFORMED_FUNCTION_CALL'}]}])
        schema = {'type': 'object', 'properties': {'x': {'type': ['string', 'integer', 'null']}}}
        converted = a._gemini_tools([{'function': {'name': 'lookup', 'parameters': schema}}])
        self.assertEqual(converted[0]['functionDeclarations'][0]['parametersJsonSchema'], schema)


if __name__ == '__main__':
    unittest.main()
