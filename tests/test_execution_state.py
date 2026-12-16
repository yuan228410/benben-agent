"""离线执行、持久化及下一次请求的集成测试。"""
import io
import json
from pathlib import Path
import re
import sys
import unittest
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).parent))
import test_tool_extensions as base


class Execution(unittest.TestCase):
    setUpClass = classmethod(base.Extensions.setUpClass.__func__)
    setUp = base.Extensions.setUp
    put = base.Extensions.put

    def run_calls(self, operations, interrupt=False):
        a = self.a
        self.path = self.root/'log.jsonl'
        self.path.touch()
        session = a.Session(str(self.path),'abc12345',1)
        self.client = a.ChatClient('https://mock.invalid/v1','','synthetic',max_retries=0)
        self.sent = []
        calls = [dict(id=str(i),type='function',function=dict(name=name,arguments=json.dumps(args)))
                 for i,(name,args) in enumerate(operations)]
        def respond(req,*args,**kw):
            self.sent.append(json.loads(req.data))
            msg = dict(role='assistant',content='ok')
            if len(self.sent)==1:
                msg.update(content='',tool_calls=calls)
            response=io.BytesIO(json.dumps({'choices':[{'message':msg,'finish_reason':'stop'}]}).encode())
            response.headers={}
            response.status=200
            return response
        self.messages=[dict(role='system',content='test'),dict(role='user',content='必须保持单文件')]
        old = self.ws.run_tool
        def execute(name,args):
            result=old(name,args)
            if interrupt:
                self.crash=self.path.read_text()
                raise RuntimeError('simulated crash')
            return result
        with patch('urllib.request.urlopen',respond), patch.object(self.ws,'run_tool',side_effect=execute):
            a.run_turn(self.client,self.ws,self.messages,3,session=session)

    def test_recovery(self):
        with self.assertRaisesRegex(RuntimeError,'simulated crash'):
            self.run_calls([('write_file',dict(path='one',content='ok')),('write_file',dict(path='two',content='no'))],True)
        self.assertEqual((self.root/'one').read_text(),'ok')
        records=[json.loads(x) for x in self.crash.splitlines()]
        restored=self.a._replay_session_records(records)
        self.a.repair_session_messages(restored)
        self.assertEqual([x['_tool_status']['state'] for x in restored if x['role']=='tool'],['unknown','not_started'])
        self.assertFalse((self.root/'two').exists())
        self.assertEqual(self.a.repair_session_messages(restored)[0],0)

    def test_output(self):
        self.run_calls([('run_command',dict(command='seq 1 10000',timeout_seconds=5,output='tail',tail_lines=3))])
        text=self.sent[1]['messages'][-1]['content']
        full=Path(re.search(r'saved: (.*?)\]',text)[1]).read_text()
        self.assertIn('\n5000\n',full)
        self.assertNotIn('\n5000\n',text)
        self.assertIn('10000',text)
        self.assertNotIn('_tool_status',json.dumps(self.sent[1]))
        self.assertNotIn('_checkpointed',json.dumps(self.sent[1]))
        self.assertTrue(self.client.observed_capabilities['tools'])

    def test_order_and_summary(self):
        self.put('a','old')
        self.run_calls([('read_file',dict(path='a')),('write_file',dict(path='b',content='new')),('read_file',dict(path='b'))])
        tools=[m for m in self.sent[1]['messages'] if m['role']=='tool']
        self.assertEqual([t['tool_call_id'] for t in tools],['0','1','2'])
        self.assertIn('new',tools[-1]['content'])
        state=self.a._task_state(self.messages)
        self.assertIn('committed',[x['state'] for x in state['events']])
        note=self.a._summary_message(dict(summary='brief',task_state=state))
        self.assertIn('必须保持单文件',note['content'])
        self.assertEqual(self.a._task_state([note]),state)
        self.assertTrue(self.client.observed_capabilities['multiple_calls'])

    def test_compact_reload_request(self):
        self.run_calls([('write_file',dict(path='out',content='ok'))])
        self.messages.append(dict(role='assistant',content='已写入，未测试。' * 25))
        self.messages.append(dict(role='user',content='继续'))
        session=self.a.Session(str(self.path),'abc12345',1)
        session.saved=len(self.messages)-1
        sent=[]
        def respond(req,*args,**kwargs):
            sent.append(json.loads(req.data))
            response=io.BytesIO(json.dumps(dict(choices=[dict(message=dict(role='assistant',content='brief'),finish_reason='stop')])).encode())
            response.headers={}
            response.status=200
            return response
        with patch('urllib.request.urlopen',respond):
            self.a.compact_history(self.client,self.messages,session=session,keep=1)
            records=[json.loads(line) for line in self.path.read_text().splitlines()]
            restored=self.a._replay_session_records(records)
            self.client.chat(restored,[])
        wire=json.dumps(sent[-1],ensure_ascii=False)
        self.assertIn('必须保持单文件',wire)
        self.assertIn('committed',wire)
        self.assertNotIn('_task_state',wire)

    def test_dependencies(self):
        self.ws.confirm=False
        def batches(path):
            calls=[('read_file','a','{"path":"one"}'),('edit_file','b',json.dumps(dict(path=path))),('read_file','c','{"path":"two"}')]
            return [len(b) for b in self.a._execution_segments(calls,self.ws)]
        self.assertEqual(batches('one'),[1,1,1])
        self.assertEqual(batches('two'),[2,1])
        self.ws.confirm=True
        self.assertEqual(batches('two'),[1,1,1])


if __name__=='__main__':
    unittest.main()
