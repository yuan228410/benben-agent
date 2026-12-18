"""任务中心离线集成：真实分派、四协议序列化、运行中干预及磁盘恢复。"""
import json
import sys
import threading
from types import SimpleNamespace
import unittest
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).parent))
import test_tool_extensions as base


def call(name, **kw):
    return dict(role='assistant', content='',tool_calls=[dict(id='call-'+name,type='function',
                function=dict(name=name,arguments=json.dumps(kw)))])


class Tasks(unittest.TestCase):
    setUpClass=classmethod(base.Extensions.setUpClass.__func__)

    def setUp(self):
        base.Extensions.setUp(self)
        self.a.SESSION_DIR=str(self.root/'data')
        self.ws.checkpoint_store=self.a.CheckpointStore(str(self.root/'snap'))
        self.addCleanup(self.ws.close)
        self.client=self.a.ChatClient('https://mock.invalid/v1','','offline',max_retries=0)
        self.history=[dict(role='system',content='sys'),dict(role='user',content='修复')]

    def run_script(self,script,**opts):
        with patch.object(self.client,'chat',side_effect=script):
            return self.a.run_turn(self.client,self.ws,self.history,8,**opts)

    def test_transactions(self):
        ws,a=self.ws,self.a
        def add(i):
            return ws.run_tool('todo',dict(changes=[dict(title=str(i))],version=0)).ok
        with ThreadPoolExecutor(8) as pool:
            self.assertEqual(sum(pool.map(add,range(12))),1)
        for changes in ([dict(title='x'),dict(id='t9',status='completed')],
                        [dict(title='x',status='blocked')],
                        [dict(id='t1',status='in_progress'),dict(title='x',status='in_progress')]):
            self.assertFalse(ws.run_tool('todo',dict(version=1,changes=changes)).ok)
        self.assertEqual(len(a._todos(ws)['items']),1)
        a._center_command(ws,'/todo cancel t1 不做')
        self.assertFalse(ws.run_tool('todo',dict(changes=[dict(id='t1',status='pending')],version=2)).ok)
        a._copy_todos('abc12345','aaa11111')
        ws.session_uuid='aaa11111'
        self.assertIn('pending',a._center_command(ws,'/todo restore t1'))
        ws.session_uuid='abc12345'
        self.assertIn('不做',a._center_command(ws,'/todo'))
        a.remove_session_goal(ws.session_uuid)
        self.assertFalse(a._todos(ws)['items'])

    def test_linked(self):
        self.ws.plan_result=dict(id='p',approval=dict(step_ids=['s']),steps=[dict(id='s',title='A',status='running'),dict(id='x',title='B')])
        self.ws.goal_result=dict(id='g',status='paused',milestones=[dict(id='m',title='C',status='done')])
        rows=json.loads(self.ws.todo())['items']
        self.assertEqual([r['title'] for r in rows],['A','C'])
        self.assertEqual(rows[1]['status'],'completed')
        with self.assertRaises(self.a.ToolError): self.ws.todo([dict(id=rows[0]['id'],status='completed')],0)
        self.assertEqual(self.ws.plan_result['steps'][0]['status'],'running')

    def test_protocols(self):
        for i,cls in enumerate((self.a.ChatClient,self.a.ResponsesClient,self.a.GeminiClient,self.a.AnthropicClient)):
            with self.subTest(cls=cls):
                self.ws.session_uuid=f'aa00000{i}'
                self.history=self.history[:2]
                self.client=cls('https://mock.invalid/v1','','offline',max_retries=0)
                calls=iter([call('todo',version=0,changes=[dict(title='改文件',status='in_progress')]),
                            call('write_file',path=f'f{i}.py',content='a=1\n'),call('diagnostics',paths=[f'f{i}.py']),
                            call('todo',version=1,changes=[dict(id='t1',status='completed')]),dict(role='assistant',content='ok')])
                sent=[]
                def respond(messages,tools,**kw):
                    payload=json.dumps(self.client._build_payload(messages,tools),ensure_ascii=False)
                    self.assertIn('todo',payload)
                    sent.append(payload)
                    return next(calls)
                self.assertTrue(self.run_script(respond))
                self.assertIn('version=1',sent[1])
                self.assertNotIn('Checklist data',str(self.history[:2]))
                state=self.a._todos(self.ws)
                self.assertEqual(state['version'],2)
                self.assertEqual(state['items'][0]['files'][0]['status'],'syntax_ok')
                run=self.a._last_run(self.ws,self.ws.session_uuid)
                self.assertEqual(run['phase'],'ended')
                self.a._center_files(self.ws,run)
                self.assertEqual(run['files'][0]['current'],'same')
                (self.root/f'f{i}.py').write_text('b=0')
                self.a._center_files(self.ws,run)
                self.assertEqual(run['files'][0]['current'],'changed')

    def test_intervention(self):
        a=self.a
        a._todos(self.ws,version=0,user=True,rules=dict(notes='不要改接口',no_agents=True,no_http=True,no_shell=True))
        turns=[]
        def chat(messages,tools,**kw):
            turns.append(messages)
            center=a._CENTER.get()
            if len(turns)==1:
                self.assertIn('不要改接口',messages[-1]['content'])
                for name in ('spawn_task','spawn_tasks','http_request','run_command'):
                    self.assertIn('disabled by user',self.ws.run_tool(name,{}).text)
                center.control('instruction','不要写入')
                return call('write_file',path='forbidden',content='not allowed')
            self.assertIn('不要写入',messages[-1]['content'])
            return dict(role='assistant',content='ok')
        self.assertTrue(self.run_script(chat))
        self.assertFalse((self.root/'forbidden').exists())
        self.assertEqual(len(turns),2)

    def test_interrupt_response(self):
        a=self.a
        parent=threading.Event()
        seen=[]
        def chat(messages,tools,cancel_event,**kw):
            seen.append(cancel_event)
            if len(seen)==1:
                a._CENTER.get().control('instruction','第一条')
                self.assertFalse(cancel_event.is_set())
                a._CENTER.get().control('interrupt_instruction','第二条')
                self.assertTrue(cancel_event.is_set())
                raise a.ChatCancelled()
            self.assertFalse(cancel_event.is_set())
            self.assertEqual([x['content'] for x in messages[-2:]],['第一条','第二条'])
            return dict(role='assistant',content='收到')
        self.assertTrue(self.run_script(chat,cancel_event=parent))
        self.assertFalse(parent.is_set())
        self.assertEqual(len(seen),2)

    def test_interrupt_tool(self):
        a=self.a
        responses=[]
        started=threading.Event()
        def chat(messages,tools,**kw):
            responses.append(messages)
            if len(responses)==1:
                return call('run_command',command="echo started; sleep 7; echo finished > unwanted",timeout_seconds=12)
            self.assertEqual(messages[-1]['content'],'不要继续旧命令')
            self.assertEqual(messages[-2]['role'],'tool')
            return dict(role='assistant',content='已纠正')
        def emit(kind,text):
            if kind=='command_output' and 'started' in text:
                started.set()
        with ThreadPoolExecutor(1) as pool:
            future=pool.submit(self.run_script,chat,emit=emit,cancel_event=threading.Event())
            self.assertTrue(started.wait(3),self.history)
            run=a._RUNNING[a._center_key(self.ws,self.ws.session_uuid)]
            run.control('interrupt_instruction','不要继续旧命令')
            self.assertTrue(future.result(4))
        self.assertFalse((self.root/'unwanted').exists())
        self.assertEqual(len(responses),2)

    def test_pause_cancel_budget(self):
        a=self.a
        stop=threading.Event()
        run=a._TaskRun(self.ws,'abc12345','t',a.TurnBudget(max_model_calls=2,max_tool_calls=1),stop,None)
        run.control('pause',None)
        with ThreadPoolExecutor(2) as pool:
            pending=pool.submit(run.boundary,stop,True)
            try:
                with self.assertRaises(FutureTimeout): pending.result(.1)
            finally:
                run.control('resume',None)
            self.assertIsNone(pending.result(2))
        ids=run.enqueue([dict(task='a'),dict(task='b')])
        run.control('stop_agent',ids[0])
        self.assertTrue(run.child(ids[0],lambda _: self.fail('started cancelled child')).cancelled)
        self.assertFalse(run.children[ids[1]][1].is_set())
        self.assertFalse(stop.is_set())
        self.assertIsNone(run.boundary(stop,True))
        self.assertIn('budget',run.boundary(stop,True))
        self.assertIsNone(run.boundary(stop))
        self.assertIn('budget',run.boundary(stop))
        stop.set()
        self.assertTrue(run.children[ids[1]][1].is_set())
        run.save(True)
        self.assertEqual(a._last_run(self.ws,'abc12345')['phase'],'interrupted')

    def test_synthetic_agent(self):
        a=self.a
        self.ws.config_loader=lambda: dict(active='mock')
        agent=a.ChatClient('https://mock.invalid/v1','','mock',max_retries=0)
        def respond(messages,tools,**kwargs):
            self.assertFalse(set(t['function']['name'] for t in tools)&a.TASK_SUBAGENT_BLOCKED_TOOLS)
            agent.last_usage=dict(prompt_tokens=7,completion_tokens=3)
            return dict(role='assistant',content='检查完毕')
        with patch.object(a.TaskSubagentRunner,'_resolve_client',return_value=agent),patch.object(agent,'chat',side_effect=respond):
            self.assertTrue(self.run_script([call('spawn_tasks',tasks=[dict(task='A'),dict(task='B')]),dict(role='assistant',content='ok')]))
        run=a._last_run(self.ws,self.ws.session_uuid)
        self.assertEqual([r['status'] for r in run['agents']],['completed','completed'],run)
        self.assertEqual(run['budget']['model_calls'],4)
        self.assertEqual(run['agents'][0]['usage']['total_tokens'],10)

    def test_user_override_and_draft(self):
        a,ws=self.a,self.ws
        ws.session_uuid=''
        a._center_command(ws,'/todo add 首轮')
        a._adopt_todo_draft(ws,'abcdef12')
        ws.session_uuid='abcdef12'
        self.assertFalse(ws.run_tool('todo',dict(changes=[dict(id='t1',title='覆盖用户标题')],version=1)).ok)
        ws.todo([dict(id='t1',status='in_progress')],1)
        def respond(messages,tools,**kw):
            center=a._CENTER.get()
            if messages[-1]['role']=='tool':
                self.assertIn('用户取消',messages[1]['content'])
                return dict(role='assistant',content='ok')
            child,=center.enqueue([dict(task='check')])
            a._center_command(ws,'/todo cancel t1')
            self.assertTrue(center.children[child][1].is_set())
            return call('write_file',path='blocked.py',content='stale')
        self.assertTrue(self.run_script(respond))
        self.assertFalse((self.root/'blocked.py').exists())
        self.assertEqual(a._todos(ws)['items'][0]['status'],'cancelled')

    def test_batches_and_guards(self):
        a,w=self.a,self.ws
        w.todo([dict(title='one',status='completed'),dict(title='two')],0)
        a._center_command(w,'/todo cancel t2')
        self.assertEqual(a._todo_note(a._todos(w)),'')
        with self.assertRaises(a.ToolError): w.todo([dict(title='TWO')],2)
        self.assertEqual(len(a._todos(w)['items']),2)
        w.todo([dict(title='new')],2)
        self.assertEqual([r['id'] for r in json.loads(w.todo())['items']],['t3'])
        self.assertNotIn('history',json.loads(w.todo()))
        self.assertEqual([r['batch'] for r in json.loads(w.todo(history=True))['history']],[1,1])
        self.assertNotIn('new',a._center_command(w,'/todo history'))
        listing=a._center_command(w,'/todo all')
        self.assertIn('1. [pending] new',listing)
        self.assertIn('1. [completed] one',listing)
        self.assertIn('2. [cancelled] two',listing)
        self.assertIn('ID: t3',listing)
        self.assertIn('pending',a._center_command(w,'/todo restore t1'))
        w.todo([dict(id='t1',status='completed')],4)
        a._center_command(w,'/todo archive')
        self.assertIn('confirm',a._center_command(w,'/todo clear'))
        self.assertIn('two',a._center_command(w,'/todo history'))
        with self.assertRaises(a.ToolError): a._todos(w,[dict(clear='confirm')],5,user=True)
        a._center_command(w,'/todo clear confirm')
        self.assertEqual(json.loads(w.todo(history=True))['history'],[])
        with self.assertRaises(a.ToolError): w.todo([dict(title='two')],7)
        self.assertIn('t4',a._center_command(w,'/todo add two'))
        w.todo([dict(id='t4',status='in_progress')],8)

    def test_evidence_survives_archive(self):
        a,w=self.a,self.ws
        w.todo([dict(title='verify',status='in_progress')],0)
        a._todos(w,evidence=dict(name='run_command',state='exited',exit_code=0))
        self.assertNotIn('events',w.todo())
        self.assertIn('events',w.todo(proof=True))
        state=json.loads(w.todo([dict(id='t1',status='completed'),dict(title='next')],1))
        self.assertEqual({r['id'] for r in state['items']},{'t1','t2'})
        self.assertIn('events',w.todo(history=True,proof=True))
        self.assertNotIn('events',w.todo(history=True))
        a._center_command(w,'/todo restore t1')
        self.assertIn('events',w.todo(proof=True))

    def test_short_turn_no_reminder(self):
        self.ws.todo([dict(title='open',status='in_progress')],0)
        sent=[]
        def respond(messages,tools,**kw):
            sent.append(messages[1]['content'])
            if len(sent)==1: return call('list_dir',path='.')
            return dict(role='assistant',content='ok')
        self.assertTrue(self.run_script(respond))
        self.assertEqual(len(sent),2)
        self.assertNotIn('Before finishing',str(sent))
        self.assertIn('in_progress',self.ws.todo())

    def test_reminders_never_intervene(self):
        sent=[]
        def respond(messages,tools,**kw):
            sent.append(messages[1]['content'])
            n=len(sent)
            if n==1: return call('todo',version=0,changes=[dict(title='检查',status='in_progress')])
            if n==5: return call('job_list')
            if n==6: return call('todo')
            if n>=20: return dict(role='assistant',content='本阶段结束')
            (self.root/f'{n}.txt').write_text(f'file {n}')
            msg=call('read_file',path=f'{n}.txt')
            msg['tool_calls'].extend(call('list_dir',path='.',max_entries=n)['tool_calls'])
            return msg
        budget=self.a.TurnBudget(max_model_calls=30)
        with patch.object(self.client,'chat',side_effect=respond):
            self.assertTrue(self.a.run_turn(self.client,self.ws,self.history,30,budget=budget,stream=True))
        self.assertEqual([i for i,n in enumerate(sent,1) if 'After 15 tool rounds' in n],[19])
        self.assertEqual((len(sent),budget.model_calls,budget.tool_calls),(20,20,35))
        state=self.a._todos(self.ws)
        self.assertEqual((state['version'],state['items'][0]['status']),(1,'in_progress'))
        self.assertEqual(self.history[-1]['content'],'本阶段结束')
        self.assertNotIn('After 15 tool rounds',str(self.history))

    def test_long_step_does_not_nag(self):
        state=dict(items=[dict(id='t1',status='pending')])
        progress=self.a._TodoProgress()
        self.assertFalse(progress.reminder(state))
        for _ in range(14): self.assertFalse(progress.reminder(state,worked=True))
        state['items'][0]['status']='in_progress'
        self.assertFalse(progress.reminder(state))
        self.assertEqual([i for i in range(1,101) if progress.reminder(state,worked=True)],[15])
        progress=self.a._TodoProgress()
        self.assertFalse(progress.reminder(state,compacted=True))
        hints=[progress.reminder(state,worked=True,compacted=True) for _ in range(100)]
        self.assertEqual(sum(bool(h) for h in hints),1)
        self.assertIn('compacted summary',hints[14])
        for status in ('completed','blocked','cancelled'):
            state['items'][0]['status']=status
            self.assertFalse(self.a._TodoProgress().reminder(state,compacted=True))

    def test_display_live_and_replay(self):
        (self.root/'sample.py').write_text('error: literal\n')
        calls=iter([call('read_file',path='sample.py'),call('diagnostics',paths=['missing.py']),
                    call('run_command',command='exit 7',timeout_seconds=5),dict(role='assistant',content='ok')])
        self.ws.allow_shell=True
        events=[]
        self.assertTrue(self.run_script(calls,verbose_tools=True,emit=lambda *_:None,emit_data=lambda kind,text,data:events.append((kind,data))))
        live=[data['display'] for kind,data in events if kind=='tool_result']
        replay=[item['display'] for item in self.a.history_view(self.history,include_tools=True) if item['role']=='tool_result']
        self.assertEqual(live,replay)
        self.assertEqual([x['ok'] for x in live],[True,False,False])
        self.assertEqual([x['state'] for x in live],['returned','issues','failed'])

    def test_checkpoint_api(self):
        a,ws=self.a,self.ws
        web=a.WebSession(ws.session_uuid,self.history[0],conn_resolver=None,client_factory=None,timeout_applier=None,default_workspace=ws)
        results=[]
        request=SimpleNamespace(app=SimpleNamespace(workspace=ws,registry=SimpleNamespace(ensure=lambda _:web)),
                                _json=lambda status,x:results.append((status,x)),_error=lambda status,x:results.append((status,x)),require_idle=lambda *_:True)
        def post(**kw):
            a.route_post_api_tasks(request,SimpleNamespace(body=dict(session=web.uuid,**kw)))
            return results[-1]
        edits=[]
        for name in ['one.py','two.py']:
            (self.root/name).write_text('a=0\n')
            ws.read_file(name)
            edits.append(dict(path=name,old_string='a=0',new_string='a=1'))
        ws.multi_edit(edits=edits)
        checkpoints=post(action='files')[1]['checkpoints']
        self.assertEqual(len(checkpoints),2)
        stamp=checkpoints[0]['id']
        diff=post(action='diff',value=stamp,batch=True)[1]
        self.assertEqual(set(diff['paths']),{'one.py','two.py'})
        self.assertIn('+a=1',diff['diff'])
        self.assertEqual(post(action='undo',value=stamp,batch=True)[0],400)
        (self.root/'two.py').write_text('a=2\n')
        self.assertEqual(post(action='undo',value=stamp,batch=True,confirm=True)[0],409)
        self.assertEqual((self.root/'one.py').read_text(),'a=1\n')
        (self.root/'two.py').write_text('a=1\n')
        ws.read_file('two.py')  # 重新读取外部修改后的文件，不能绕过已有的版本保护。
        result=post(action='undo',value=stamp,batch=True,confirm=True)
        self.assertEqual(result[0],200,result)
        self.assertEqual((self.root/'one.py').read_text(),'a=0\n')
        self.assertFalse(web.active)

    def test_compact_restore(self):
        a,ws=self.a,self.ws
        ws.todo([dict(title='跨压缩')],0)
        self.history[1]['content']='旧记录'*1000
        response=dict(role='assistant',content='保留进度')
        with patch.object(self.client,'chat',return_value=response):
            a.compact_history(self.client,self.history,keep=0,context_window=8192)
        self.assertIn('_compression',self.history[1])
        self.history.append(dict(role='user',content='继续'))
        def reply(messages,tools,**kw):
            self.assertIn('跨压缩',messages[-1]['content'])
            return dict(role='assistant',content='ok')
        self.assertTrue(self.run_script(reply))
        data=a._last_run(ws,ws.session_uuid)
        self.assertGreater(data['compression']['before'],data['compression']['after'])
        self.assertEqual(data['unfinished'],1)

    def test_corruption(self):
        a=self.a
        self.ws.todo([dict(title='x')],0)
        p=Path(a._todo_path(self.ws.session_uuid));p.write_text('{')
        self.assertFalse(self.run_script([]))
        self.assertEqual(p.read_text(),'{')


if __name__=='__main__':
    unittest.main()
