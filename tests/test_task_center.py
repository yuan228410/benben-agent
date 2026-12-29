"""任务中心离线集成：真实分派、四协议序列化、运行中干预及磁盘恢复。"""
import json
import re
import sys
import tempfile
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
        # 删会话时清 todo 的是 remove_session_state（以前被塞在名字不相干的
        # remove_session_goal 里；现在那一类由 SESSION_ASSET_SWEEPS 统一登记）。
        a.remove_session_state(ws.session_uuid)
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
            # 立即引导不拦工具：这一批调用是模型自己规划的，工具本身没错，
            # 全部跑完；新消息在下一轮请求里送达（这里 write_file 真的执行了）。
            tool_result = messages[-2]
            self.assertEqual(tool_result['role'], 'tool')
            self.assertNotIn('user instruction pending', tool_result['content'])
            return dict(role='assistant',content='ok')
        self.assertTrue(self.run_script(chat))
        self.assertTrue((self.root/'forbidden').exists())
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
        # 子代理各自消耗自己的模型额度；父回合只统计自己的两次请求。
        self.assertEqual(run['budget']['model_calls'],2)
        self.assertEqual([r['budget']['model_calls'] for r in run['agents']],[1,1])
        self.assertEqual(run['agents'][0]['usage']['total_tokens'],10)

    def test_subagent_call_budget_isolated_from_parent(self):
        a=self.a
        self.ws.config_loader=lambda: dict(active='mock')
        (self.root/'sample.txt').write_text('hello budget', encoding='utf8')
        agent=a.ChatClient('https://mock.invalid/v1','','mock',max_retries=0)
        prompts=[]
        def respond(messages,tools,**kwargs):
            prompts.append(messages[0]['content'])
            agent.last_usage=dict(prompt_tokens=3,completion_tokens=2)
            if messages[-1]['role']=='tool':
                return dict(role='assistant',content='子任务完成')
            return call('read_file',path='sample.txt')
        # 父回合只够调用 spawn_task 一次工具；子代理仍应能独立读文件。
        budget=a.TurnBudget(max_model_calls=3,max_tool_calls=1)
        with patch.object(a.TaskSubagentRunner,'_resolve_client',return_value=agent),patch.object(agent,'chat',side_effect=respond):
            ok=self.run_script([call('spawn_task',task='读取文件'),dict(role='assistant',content='主任务完成')],budget=budget)
        self.assertTrue(ok)
        self.assertEqual((budget.model_calls,budget.tool_calls),(2,1))
        run=a._last_run(self.ws,self.ws.session_uuid)
        self.assertEqual(run['budget']['model_calls'],2)
        child=run['agents'][0]
        self.assertEqual(child['status'],'completed',child)
        self.assertEqual((child['budget']['model_calls'],child['budget']['tool_calls']),(2,1))
        tool=next(e for e in child['trace'] if e['kind']=='tool')
        self.assertEqual(tool['status'],'ok')
        self.assertIn('hello budget',tool['result'])
        self.assertIn('本任务最多 1 次工具调用',prompts[0])

    def test_parallel_subagent_budgets_are_independent(self):
        a=self.a
        self.ws.config_loader=lambda: dict(active='mock')
        (self.root/'sample.txt').write_text('parallel evidence', encoding='utf8')
        agent=a.ChatClient('https://mock.invalid/v1','','mock',max_retries=0)
        barrier=threading.Barrier(2)
        def respond(messages,tools,**kwargs):
            agent.last_usage=dict(prompt_tokens=3,completion_tokens=2)
            if messages[-1]['role']=='tool':
                return dict(role='assistant',content='完成 '+messages[1]['content'].split()[0])
            # 两个子代理都进入第一轮后再分派工具，确保它们真的并行竞争。
            barrier.wait(timeout=3)
            return call('read_file',path='sample.txt')
        budget=a.TurnBudget(max_model_calls=3,max_tool_calls=1)
        script=[call('spawn_tasks',tasks=[dict(task='A'),dict(task='B')],max_parallel=2),
                dict(role='assistant',content='主任务完成')]
        with patch.object(a.TaskSubagentRunner,'_resolve_client',return_value=agent),patch.object(agent,'chat',side_effect=respond):
            ok=self.run_script(script,budget=budget)
        self.assertTrue(ok)
        self.assertEqual((budget.model_calls,budget.tool_calls),(2,1))
        rows=a._last_run(self.ws,self.ws.session_uuid)['agents']
        self.assertEqual([r['status'] for r in rows],['completed','completed'],rows)
        for row in rows:
            self.assertEqual((row['budget']['model_calls'],row['budget']['tool_calls']),(2,1))
            tool=next(e for e in row['trace'] if e['kind']=='tool')
            self.assertEqual(tool['status'],'ok')
            self.assertIn('parallel evidence',tool['result'])

    def test_subagent_local_tool_limit_is_enforced(self):
        a=self.a
        self.ws.config_loader=lambda: dict(active='mock')
        (self.root/'sample.txt').write_text('local limit', encoding='utf8')
        agent=a.ChatClient('https://mock.invalid/v1','','mock',max_retries=0)
        def respond(messages,tools,**kwargs):
            agent.last_usage=dict(prompt_tokens=3,completion_tokens=2)
            if messages[-1]['role']=='tool':
                return dict(role='assistant',content='子任务完成')
            reply=call('list_dir',path='.')
            reply['tool_calls'].append(call('read_file',path='sample.txt')['tool_calls'][0])
            return reply
        budget=a.TurnBudget(max_model_calls=3,max_tool_calls=1)
        with patch.object(a.TaskSubagentRunner,'_resolve_client',return_value=agent),patch.object(agent,'chat',side_effect=respond):
            ok=self.run_script([call('spawn_task',task='检查目录'),dict(role='assistant',content='主任务完成')],budget=budget)
        self.assertTrue(ok)
        self.assertEqual((budget.model_calls,budget.tool_calls),(2,1))
        child=a._last_run(self.ws,self.ws.session_uuid)['agents'][0]
        self.assertEqual(child['budget']['tool_calls'],1)
        tools=[e for e in child['trace'] if e['kind']=='tool']
        self.assertEqual([e['status'] for e in tools],['ok','error'],tools)
        self.assertIn('tool-call budget of 1 exceeded',tools[1]['result'])

    def test_subagent_budget_keeps_shared_controls(self):
        a=self.a
        stop=threading.Event()
        parent=a.TurnBudget(max_seconds=60,max_tool_calls=1,max_model_calls=1)
        parent.consume_tools(1)
        parent.check_model()
        child=a.TurnBudget(max_tool_calls=1,max_model_calls=1)
        run=a._TaskRun(self.ws,'abc12345','t',parent,stop,None)
        # 父计数耗尽不阻止子代理使用自己的额度。
        self.assertIsNone(run.boundary(stop,budget=child))
        self.assertEqual((parent.tool_calls,child.tool_calls),(1,1))
        self.assertIn('tool-call',run.boundary(stop,budget=child))
        self.assertIsNone(run.boundary(stop,model=True,budget=child))
        self.assertEqual((parent.model_calls,child.model_calls),(1,1))
        self.assertIn('model-call',run.boundary(stop,model=True,budget=child))
        run.reconsider=True
        self.assertIn('checklist',run.boundary(stop,budget=a.TurnBudget()))
        run.reconsider=False
        # 暂停仍然等待人工恢复，即使子代理自己的工具额度已经用完。
        run.control('pause',None)
        with ThreadPoolExecutor(1) as pool:
            pending=pool.submit(run.boundary,stop,False,child)
            try:
                with self.assertRaises(FutureTimeout): pending.result(.1)
            finally:
                run.control('resume',None)
            self.assertIn('tool-call',pending.result(2))
        # 整回合时间截止和取消仍然对子代理生效。
        parent.started-=61
        self.assertIn('time budget',run.boundary(stop,budget=a.TurnBudget()))
        stop.set()
        self.assertEqual(run.boundary(stop,budget=a.TurnBudget()),'cancelled')

    def test_agent_trace_tools_thinking(self):
        a=self.a
        (self.root/'sample.txt').write_text('hello trace', encoding='utf8')
        self.ws.config_loader=lambda: dict(active='mock')
        agent=a.ChatClient('https://mock.invalid/v1','','mock',max_retries=0)
        def respond(messages,tools,**kwargs):
            task=messages[1]['content'].split()[0]
            agent.last_usage=dict(prompt_tokens=3,completion_tokens=2)
            if messages[-1]['role']=='tool':
                return dict(role='assistant',content='完成 '+task,reasoning_content='复核 '+task)
            target='missing.txt' if task=='BAD' else 'sample.txt'
            return dict(role='assistant',content='',reasoning_content='先查看 '+task,
                        tool_calls=[dict(id='c-'+task,type='function',function=dict(
                            name='read_file',arguments=json.dumps(dict(path=target),ensure_ascii=False)))])
        tasks=[dict(task='A'),dict(task='BAD')]
        with patch.object(a.TaskSubagentRunner,'_resolve_client',return_value=agent),patch.object(agent,'chat',side_effect=respond):
            self.assertTrue(self.run_script([call('spawn_tasks',tasks=tasks),dict(role='assistant',content='ok')]))
        rows={r['task']:r for r in a._last_run(self.ws,self.ws.session_uuid)['agents']}
        good=rows['A']['trace']
        bad=rows['BAD']['trace']
        self.assertEqual([e['kind'] for e in good],['thinking','tool','thinking'])
        self.assertEqual(good[0]['text'],'先查看 A')
        self.assertEqual(good[2]['text'],'复核 A')
        tool=good[1]
        self.assertEqual(tool['name'],'read_file')
        self.assertEqual(json.loads(tool['args']),{'path':'sample.txt'})
        self.assertIn('hello trace',tool['result'])
        self.assertEqual(tool['status'],'ok')
        self.assertGreaterEqual(tool['duration_ms'],0)
        self.assertNotIn('复核 BAD', json.dumps(rows['A'], ensure_ascii=False))
        self.assertNotIn('先查看 BAD', json.dumps(rows['A'], ensure_ascii=False))
        bad_tool=bad[1]
        self.assertEqual(bad_tool['status'],'error')
        self.assertIn('error', bad_tool['result'])
        self.assertEqual([e['kind'] for e in bad],['thinking','tool','thinking'])
        pushed=[]
        live=a._TaskRun(self.ws,'feed0001','t',a.TurnBudget(),threading.Event(),
                        lambda kind,text,delta: pushed.append(delta))
        key,=live.enqueue([dict(task='A')])
        token=a._CHILD.set(key)
        try:
            live.trace_thinking('实时思考',1)
            live.trace_tool_start('read_file','c1',{'path':'sample.txt'},1)
            live.trace_tool_end('c1','实时结果','ok')
        finally:
            a._CHILD.reset(token)
        result_push=[d for d in pushed if d['entry']['kind']=='tool_result']
        self.assertTrue(result_push)
        self.assertEqual(result_push[0]['agent']['trace'][-1]['result'],'实时结果')
        self.assertEqual(result_push[0]['agent']['trace'][-1]['status'],'ok')
        self.assertEqual(next(d for d in pushed if d.get('agent'))['agent']['trace'][0]['text'],'实时思考')
        live.save(True)
        saved=a._last_run(self.ws,'feed0001')['agents'][0]['trace']
        self.assertEqual(saved[-1]['result'],'实时结果')
        self.assertEqual(saved[0]['text'],'实时思考')

    def test_agent_trace_full_text(self):
        """被截断的原文落盘、条目带 ref，取回来和原文一致。

        截断是为了 state 大小（推送/落盘频率高），但用户要能看全量。
        """
        a = self.a
        run = a._TaskRun(self.ws, 'abc12345', 't', a.TurnBudget(), threading.Event(), None)
        ident, = run.enqueue([dict(task='big')])
        token = a._CHILD.set(ident)
        try:
            run.trace_tool_start('read_file', 'c1', {'path': 'x' * 5000}, 1)
            run.trace_tool_end('c1', 'y' * 9000)
            run.trace_thinking('z' * 6000, 1)
        finally:
            a._CHILD.reset(token)
        trace = run.snapshot()['agents'][0]['trace']
        args_entry, result_entry = trace[0], trace[0]
        think = trace[1]
        self.assertTrue(args_entry['args_truncated'])
        self.assertTrue(result_entry['result_truncated'])
        self.assertTrue(think['truncated'])
        self.assertLessEqual(len(args_entry['args']), a._TRACE_ARGS_LIMIT)
        self.assertLessEqual(len(result_entry['result']), a._TRACE_RESULT_LIMIT)
        # ref 是 32 位 hex，能取回原文（原文长过限制）。
        for ref, expected in ((args_entry['args_ref'], 'x' * 5000),
                              (result_entry['result_ref'], 'y' * 9000),
                              (think['text_ref'], 'z' * 6000)):
            self.assertRegex(ref, r'^[0-9a-f]{32}$')
            full = a._read_trace_full(ref)
            self.assertIsNotNone(full)
            self.assertIn(expected[:200], full)
            self.assertGreaterEqual(len(full), len(expected))
        # 没被截断的不落盘、不挂 ref。
        token = a._CHILD.set(ident)
        try:
            run.trace_tool_start('read_file', 'c2', {'path': 'short'}, 2)
        finally:
            a._CHILD.reset(token)
        self.assertEqual(run.snapshot()['agents'][0]['trace'][-1]['args_ref'], '')
        # token 是路径：非法形状一律拒（否则 ../../ 能读任意文件）。
        self.assertFalse(a._trace_full_path('../../etc/passwd'))
        self.assertFalse(a._trace_full_path('x' * 32))
        self.assertIsNone(a._read_trace_full('0' * 32))
        self.assertTrue(a._trace_full_path('0' * 32))

    def test_subagent_resume_after_limit(self):
        """子代理超步数停下后，调用方可以改 max_steps 续跑，接着已有历史继续。

        以前只能重新 spawn 一个：(a) 上下文从零，前面几十步白跑；(b) 没有
        改动参数的余地。现在失败的结果里给出 id，spawn_task(resume_agent=…)
        带着历史继续，max_steps / profile 可以按新值算。
        """
        a = self.a
        self.ws.config_loader = lambda: dict(active='mock')
        (self.root / 'note.txt').write_text('hello resume', encoding='utf8')
        sub = a.ChatClient('https://mock.invalid/v1', '', 'mock', max_retries=0)
        seen = []
        tool_rounds = {'n': 0}     # 本轮子代理已经发起过几次工具调用

        def sub_chat(messages, tools, **kw):
            seen.append(json.dumps(messages, ensure_ascii=False))
            if tool_rounds['n'] >= 1:
                return dict(role='assistant', content=f'第 {len(seen)} 轮拿到结论')
            tool_rounds['n'] += 1
            return dict(role='assistant', content='', tool_calls=[dict(
                id='c1', type='function',
                function=dict(name='read_file', arguments=json.dumps({'path': 'note.txt'})))])

        def parent_turn(tool_call):
            """父回合：第一步发 spawn_task，然后把工具结果交给模型收尾。"""
            sent = []
            script = iter([tool_call, dict(role='assistant', content='ok')])

            def respond(messages, tools, **kw):
                sent.append(json.dumps(messages, ensure_ascii=False))
                return next(script)

            with patch.object(a.TaskSubagentRunner, '_resolve_client', return_value=sub), \
                    patch.object(sub, 'chat', side_effect=sub_chat), \
                    patch.object(self.client, 'chat', side_effect=respond):
                self.assertTrue(self.run_script(respond))
            return sent

        sent = parent_turn(call('spawn_task', task='调研一下', profile='explore',
                                max_steps=1, read_only=True))
        blob = sent[-1]
        self.assertIn('达到步数上限', blob)
        self.assertIn('resume_agent', blob)
        ident = re.search(r'resume_agent=\\?"([^"\\]+)', blob).group(1)
        saved = a._load_subagent_context(self.ws.session_uuid, ident)
        self.assertIsNotNone(saved)
        self.assertEqual(saved['meta']['steps'], 1)
        self.assertIn('调研一下', json.dumps(saved['messages'], ensure_ascii=False))

        seen.clear()
        tool_rounds['n'] = 0
        sent2 = parent_turn(call('spawn_task', resume_agent=ident, max_steps=4))
        # 续跑的那一轮：上下文里带着上次的历史，并且明说是续跑、还剩几步。
        payload = seen[0]
        self.assertIn('调研一下', payload)
        self.assertIn('续跑', payload)
        # 上次那一轮的工具调用与结果都在（不是从头重来）。
        self.assertIn('read_file', payload)
        self.assertIn('hello resume', payload)
        # 续跑这一轮真的跑起来了并给出了结论。
        self.assertIn('拿到结论', sent2[-1])
        rows = a._last_run(self.ws, self.ws.session_uuid)['agents']
        resumed = next(r for r in rows if r.get('id') != ident)
        self.assertEqual(resumed.get('resumed_from'), ident)
        # 续跑没改 profile → 沿用上次的（不让续跑悄悄放宽/收紧权限）。
        self.assertEqual(resumed.get('profile'), 'explore')
        self.assertTrue(resumed.get('read_only'))

    def test_subagent_resume_rebuilds_without_saved_context(self):
        """完整上下文丢了也能续：从已结束子代理的记录（trace + result）重建。"""
        a = self.a
        run = a._TaskRun(self.ws, 'abc12345', 't', a.TurnBudget(), threading.Event(), None)
        ident, = run.enqueue([dict(task='重建测试')])
        token = a._CHILD.set(ident)
        try:
            run.trace_thinking('我看到 utils.py 里有个 bug', 1)
            run.trace_tool_start('read_file', 'c1', {'path': 'utils.py'}, 1)
            run.trace_tool_end('c1', 'def f(): pass', 'ok')
        finally:
            a._CHILD.reset(token)
        row = run.snapshot()['agents'][0]
        row.update(status='failed', steps=7, end=1.0, result='模型调用失败: HTTP 500')
        rebuilt = a._rebuild_subagent_context(row)
        self.assertIsNotNone(rebuilt)
        self.assertTrue(rebuilt['rebuilt'])
        blob = json.dumps(rebuilt['messages'], ensure_ascii=False)
        self.assertIn('utils.py', blob)
        self.assertIn('def f(): pass', blob)
        self.assertIn('HTTP 500', blob)
        self.assertEqual(rebuilt['meta']['task'], '重建测试')
        self.assertIsNone(a._rebuild_subagent_context({'id': 'x'}))
        # 没有可重建的记录 → 明确报错（不能静默从头跑一遍）。
        with self.assertRaises(a.ToolError):
            self.ws._resume_context('adeadbeef')

    def test_agent_trace_bounded(self):
        a=self.a
        run=a._TaskRun(self.ws,'abc12345','t',a.TurnBudget(),threading.Event(),None)
        ident,=run.enqueue([dict(task='limits')])
        token=a._CHILD.set(ident)
        try:
            for i in range(40):
                run.trace_tool_start('read_file',f'c{i}',{'path':'x'*3000},i+1)
                run.trace_tool_end(f'c{i}','r'*5000)
            run.trace_thinking('z'*5000,1)
        finally:
            a._CHILD.reset(token)
        row=run.snapshot()['agents'][0]
        trace=row['trace']
        self.assertLessEqual(len(trace),a._AGENT_TRACE_ENTRIES)
        self.assertLessEqual(sum(a._trace_entry_size(e) for e in trace),a._AGENT_TRACE_CHARS)
        self.assertEqual([e['kind'] for e in trace[:-1]], ['tool']*(len(trace)-1))
        self.assertEqual(trace[-1]['kind'], 'thinking')
        self.assertEqual(len(trace[-1]['text']), a._TRACE_THINKING_LIMIT)
        self.assertTrue(trace[-1]['truncated'])
        self.assertTrue(all(len(e['args'])<=a._TRACE_ARGS_LIMIT and len(e['result'])<=a._TRACE_RESULT_LIMIT
                            for e in trace if e['kind']=='tool'))
        self.assertTrue(trace[-2]['args_truncated'] and trace[-2]['result_truncated'])
        empty=a._TaskRun(self.ws,'abc12345','t',a.TurnBudget(),threading.Event(),None)
        other=empty.enqueue([dict(task='A'),dict(task='B')])
        for i,key in enumerate(other):
            token=a._CHILD.set(key)
            try:
                empty.trace_tool_start('read_file','c1',{'path':str(i)},1)
            finally:
                a._CHILD.reset(token)
        for key in other:
            token=a._CHILD.set(key)
            try:
                empty.trace_tool_end('c1','结果'+key)
            finally:
                a._CHILD.reset(token)
        snap=empty.snapshot()['agents']
        self.assertEqual(json.loads(snap[0]['trace'][0]['args']),{'path':'0'})
        self.assertEqual(json.loads(snap[1]['trace'][0]['args']),{'path':'1'})
        self.assertEqual(snap[0]['trace'][0]['result'],'结果'+other[0])
        self.assertEqual(snap[1]['trace'][0]['result'],'结果'+other[1])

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

    def test_delete_todo_history_batch(self):
        a,w=self.a,self.ws
        w.todo([dict(title='one',status='in_progress')],0)
        a._todos(w,evidence=dict(name='run_command',state='exited',exit_code=0))
        w.todo([dict(id='t1',status='completed'),dict(title='two')],1)
        w.todo([dict(id='t2',status='completed'),dict(title='three')],2)
        hist=json.loads(w.todo(history=True))['history']
        self.assertEqual({r['id'] for r in hist},{'t1','t2'})
        version=json.loads(w.todo())['version']
        with self.assertRaises(a.ToolError):
            a._todos(w,[dict(delete_history=[])],version,user=True)
        with self.assertRaises(a.ToolError):
            a._todos(w,[dict(delete_history=['missing'])],version,user=True)
        state=a._todos(w,[dict(delete_history=['t1'])],version,user=True)
        self.assertEqual(state['version'],version+1)
        self.assertNotIn('t1',w.todo(history=True,proof=True))
        self.assertEqual({r['id'] for r in json.loads(w.todo())['items']},{'t3'})
        a._center_command(w,'/todo delete t2')
        self.assertEqual(json.loads(w.todo(history=True))['history'],[])

    def test_batch_cancel_todo_by_user(self):
        """面板上的「取消未完成」：一批 patch 一次提交，只填一次原因。"""
        a,w=self.a,self.ws
        w.todo([dict(title='一',status='in_progress'),dict(title='二'),
                dict(title='三',status='blocked',reason='等接口')],0)
        state=json.loads(w.todo())
        version=state['version']
        patches=[dict(id=r['id'],status='cancelled',reason='批量不需要了') for r in state['items']]
        after=a._todos(w,patches,version,user=True)
        self.assertEqual(after['version'],version+1)          # 一次提交只涨一个版本
        self.assertTrue(all(r['status']=='cancelled' for r in after['items']))
        self.assertTrue(all(r.get('user_cancelled') for r in after['items']))
        # 取消后模型不能接着做，也不能重建同名项
        with self.assertRaises(a.ToolError):
            w.todo([dict(id=state['items'][0]['id'],status='in_progress')],after['version'])
        with self.assertRaises(a.ToolError):
            w.todo([dict(title='二')],after['version'])
        # 用户可逐条恢复成待办
        restored=a._todos(w,[dict(id=state['items'][0]['id'],restore=True)],after['version'],user=True)
        row=next(r for r in restored['items'] if r['id']==state['items'][0]['id'])
        self.assertEqual(row['status'],'pending')
        self.assertFalse(row.get('user_cancelled'))

    def test_todo_details_evidence_summary(self):
        a,w=self.a,self.ws
        # 强制模式默认关闭；这段测的就是打开后的规则。
        w.todo_strict=True
        state=json.loads(w.todo([dict(title='改配置',details='只改 rules 段\n保留其余',status='in_progress')],0))
        row=state['items'][0]
        self.assertEqual(row['details'],'只改 rules 段\n保留其余')
        version=state['version']
        # 完成必须带证据
        with self.assertRaises(a.ToolError) as ctx:
            w.todo([dict(id=row['id'],status='completed')],version)
        self.assertIn('completed requires evidence',str(ctx.exception))
        # 没有总结时不允许把清单全部结束
        with self.assertRaises(a.ToolError) as ctx:
            w.todo([dict(id=row['id'],status='completed',evidence='pytest 12 passed')],version)
        self.assertIn('checklist finished',str(ctx.exception))
        state=json.loads(w.todo([dict(id=row['id'],status='completed',evidence='pytest 12 passed')],version,
                                summary='配置改完，测试通过'))
        self.assertEqual(state['summary'],'配置改完，测试通过')
        self.assertEqual(state['items'][0]['evidence'],'pytest 12 passed')
        # 总结跟着批次归档，当前清单清空
        state=json.loads(w.todo([dict(title='下一批')],state['version']))
        self.assertNotIn('summary',state)
        hist=json.loads(w.todo(history=True))
        self.assertEqual(hist['batch_summaries'][str(hist['history'][0]['batch'])],'配置改完，测试通过')
        self.assertEqual([r['title'] for r in hist['history']],['改配置'])

    def test_todo_user_details_reopen_and_times(self):
        """用户写的细节归用户；结束的项用户能重开；起止时间打点。"""
        a,w=self.a,self.ws
        state=json.loads(w.todo([dict(title='改配置',status='in_progress')],0))
        row=state['items'][0]; tid=row['id']
        self.assertIsInstance(row.get('started_at'),float)
        self.assertNotIn('done_at',row)
        state=json.loads(w.todo([dict(id=tid,status='completed',evidence='pytest 3 passed')],state['version']))
        self.assertIsInstance(state['items'][0].get('done_at'),float)
        # 用户重开：只能改回 pending（标完成仍归模型），完成时间清掉、开始时间留着
        state=a._todos(w,[dict(id=tid,status='pending')],state['version'],user=True)
        self.assertEqual(state['items'][0]['status'],'pending')
        self.assertNotIn('done_at',state['items'][0])
        self.assertIsInstance(state['items'][0].get('started_at'),float)
        with self.assertRaises(a.ToolError):
            a._todos(w,[dict(id=tid,status='completed')],state['version'],user=True)
        # 用户写细节：user_details 保护，模型不能改写（和 user_title 同理）
        state=a._todos(w,[dict(id=tid,details='必须带单测\n并更新 README')],state['version'],user=True)
        self.assertEqual(state['items'][0]['details'],'必须带单测\n并更新 README')
        self.assertTrue(state['items'][0].get('user_details'))
        with self.assertRaises(a.ToolError) as ctx:
            w.todo([dict(id=tid,status='in_progress',details='模型自己的')],state['version'])
        self.assertIn('details set by the user',str(ctx.exception))
        # 模型只改状态（不动细节）照旧可以
        state=json.loads(w.todo([dict(id=tid,status='in_progress')],state['version']))
        self.assertEqual(state['items'][0]['details'],'必须带单测\n并更新 README')
        # 用户清空 = 撤回自己的要求，之后模型可以再写
        state=a._todos(w,[dict(id=tid,details='')],state['version'],user=True)
        self.assertNotIn('user_details',state['items'][0])
        state=json.loads(w.todo([dict(id=tid,details='模型补充')],state['version']))
        self.assertEqual(state['items'][0]['details'],'模型补充')

    def test_todo_version_messages(self):
        """版本不匹配的几种情况各有各的话，模型才知道下一步做什么。"""
        a,w=self.a,self.ws
        w.todo([dict(title='一')],0)
        w.todo([dict(title='二')],1)
        state=json.loads(w.todo())
        current=state['version']
        # 漏传 version（不是必填，最常见）
        with self.assertRaises(a.ToolError) as ctx:
            w.todo([dict(title='漏传')])
        self.assertIn(f'needs version={current}',str(ctx.exception))
        # 历史上把「首次写入可以省」误解成默认 0，所以漏传时要说清：
        # version 是必填，首次写入也是显式传 0（而不是省略）。
        missing = str(ctx.exception)
        self.assertIn('required whenever changes', missing)
        self.assertIn('first write passes 0', missing)
        # 传旧值：把两边数字都说出来
        with self.assertRaises(a.ToolError) as ctx:
            w.todo([dict(title='旧值')],current-1)
        self.assertIn(f'you sent {current-1}, current is {current}',str(ctx.exception))
        # 比磁盘还新：文件被换/清过
        with self.assertRaises(a.ToolError) as ctx:
            w.todo([dict(title='未来')],current+5)
        self.assertIn('newer than the stored one',str(ctx.exception))
        # 类型不对
        with self.assertRaises(a.ToolError) as ctx:
            w.todo([dict(title='字符串')],str(current))
        self.assertIn('must be an integer',str(ctx.exception))
        # 对了就照常成功
        after=json.loads(w.todo([dict(title='对')],current))
        self.assertEqual(after['version'],current+1)
        self.assertEqual(after['items'][-1]['title'],'对')
        # rules 只给用户，模型传要被明确拒
        with self.assertRaises(a.ToolError) as ctx:
            a._todos(w,rules={'notes':'x'},version=after['version'])
        self.assertIn('only be set by the user',str(ctx.exception))
        # 用户传错版本也走同一套提示
        with self.assertRaises(a.ToolError) as ctx:
            a._todos(w,rules={'notes':'x'},version=0,user=True)
        self.assertIn('current is '+str(after['version']),str(ctx.exception))
        # 正好 current+1：最常见的一种「把成功后 +1 理解成要自己加 1」，
        # 提示要说清「用上一次结果里的版本，别自己加」，不能再误诊成列表被重置。
        cur2 = after['version']
        with self.assertRaises(a.ToolError) as ctx:
            w.todo([dict(title='自己加了1')],cur2+1)
        msg = str(ctx.exception)
        self.assertIn('one ahead of the stored one', msg)
        self.assertIn('do not add 1 yourself', msg)
        self.assertNotIn('reset or replaced', msg)
        # 上一次成功返回的 version 就是下一次直接要发的值（不用读、不用加）
        after_ok = json.loads(w.todo([dict(title='原样版本')], cur2))
        self.assertEqual(after_ok['version'], cur2 + 1)
        # 参数描述本身要写明「别自己加 1」
        todo_schema = next(t for t in a.tool_schemas(w) if t['function']['name']=='todo')
        todo_fn = todo_schema['function']
        ver_desc = todo_fn['parameters']['properties']['version']['description']
        # 版本规则只写一处（工具 description），字段描述指向它 —— 同一套规则
        # 写两遍只是多花 token。所以断言看合并后的文本。
        rules = todo_fn['description'] + ' ' + ver_desc
        self.assertIn('never add 1', rules)
        self.assertIn('your last todo result', rules)
        # 「0 only before the first write」会被读成「首次写入可用默认 0」：
        # 描述里必须明说首次写入也要显式传 0、且开新 batch 也不归零。
        self.assertIn('first write', rules)
        self.assertIn('pass 0 explicitly', rules)
        self.assertIn('new batch', rules)
        # 字段描述本身仍要指路（不能把规则删了却没留指针）
        self.assertIn('description', ver_desc)
        # 传 0 而当前不是 0（以为开新 batch 会归零）：要把「新 batch 不归零」说出来
        with self.assertRaises(a.ToolError) as ctx:
            w.todo([dict(title='开新batch')], 0)
        zero_msg = str(ctx.exception)
        self.assertIn('new batch', zero_msg)
        self.assertIn('never resets', zero_msg)

    def test_todo_unknown_id_messages(self):
        """id 找不到的三种原因分开说：计划/目标行、已归档、根本没有。"""
        a,w=self.a,self.ws
        state=json.loads(w.todo([dict(title='普通项')],0))
        # 1) 根本没有这个 id（列出当前 id）
        with self.assertRaises(a.ToolError) as ctx:
            w.todo([dict(id='t99',status='completed')],state['version'])
        self.assertIn("unknown todo id 't99'",str(ctx.exception))
        self.assertIn('current ids are',str(ctx.exception))
        # 2) 计划/目标投影出来的行：说清用哪个工具改，而不是笼统一句
        w.plan_result=dict(id='p1',approval=dict(step_ids=['s1']),
                           steps=[dict(id='s1',title='计划步骤',status='running')])
        state=json.loads(w.todo())
        with self.assertRaises(a.ToolError) as ctx:
            w.todo([dict(id='plan:p1:s1',status='completed',evidence='x')],state['version'])
        self.assertIn('is a plan row',str(ctx.exception))
        self.assertIn('update_plan_step',str(ctx.exception))
        self.assertNotIn('unknown todo id',str(ctx.exception))
        w.goal_result=dict(id='g1',status='paused',milestones=[dict(id='m1',title='里程碑',status='pending')])
        state=json.loads(w.todo())
        with self.assertRaises(a.ToolError) as ctx:
            w.todo([dict(id='goal:g1:m1',status='completed')],state['version'])
        self.assertIn('is a goal row',str(ctx.exception))
        self.assertIn('update_goal_progress',str(ctx.exception))
        # 3) 已归档的 id：只读，等用户在面板里恢复
        w.plan_result=None
        w.goal_result=None
        state=json.loads(w.todo())
        state=json.loads(w.todo([dict(id='t1',status='completed',evidence='ok')],state['version']))
        state=json.loads(w.todo([dict(title='下一批')],state['version']))
        with self.assertRaises(a.ToolError) as ctx:
            w.todo([dict(id='t1',status='pending')],state['version'])
        self.assertIn('already archived',str(ctx.exception))
        # 4) 空清单时的提示
        other=self.a.Workspace(self.root/'empty-ws')
        with self.assertRaises(a.ToolError) as ctx:
            other.todo([dict(id='t1',status='completed')],0)
        self.assertIn('the checklist is empty',str(ctx.exception))

    def test_agent_history_archive_and_delete(self):
        a,ws=self.a,self.ws
        sid='abc12345'
        run=a._TaskRun(ws,sid,'turn1',a.TurnBudget(),threading.Event(),None)
        first,=run.enqueue([dict(task='old')])
        run.child(first,lambda stop: a.TaskSubagentResult(True,'旧结果',1,{'total_tokens':3}))
        run.save(True)
        self.assertEqual(a._read_agent_history(ws,sid)['agents'],[])
        second,=run.enqueue([dict(task='new')])
        hist=a._read_agent_history(ws,sid)['agents']
        self.assertEqual([h['task'] for h in hist],['old'])
        self.assertEqual(hist[0]['run'],'turn1')
        self.assertEqual(run.snapshot()['agents'][0]['task'],'new')
        run.child(second,lambda stop: a.TaskSubagentResult(True,'新结果',1,{}))
        run.save(True)
        a._TaskRun(ws,sid,'turn2',a.TurnBudget(),threading.Event(),None)
        hist=a._read_agent_history(ws,sid)['agents']
        self.assertEqual([h['task'] for h in hist],['old','new'])
        self.assertEqual(a._last_run(ws,sid)['agents'],[])
        a._TaskRun(ws,sid,'turn3',a.TurnBudget(),threading.Event(),None)
        self.assertEqual([h['task'] for h in a._read_agent_history(ws,sid)['agents']],['old','new'])
        self.assertEqual(a._delete_agents_history(ws,sid,[hist[0]['id']]),1)
        self.assertEqual([h['task'] for h in a._read_agent_history(ws,sid)['agents']],['new'])
        a._change_agents_history(ws,sid,{'clear':'confirm'})
        self.assertEqual(a._read_agent_history(ws,sid)['agents'],[])
        with self.assertRaises(a.ToolError):
            a._change_agents_history(ws,sid,{'delete':['missing']})
        for i in range(45):
            a._archive_agents(ws,'feed0002',[dict(id=f'z{i}',batch=f'xb{i}',task=f't{i}',status='completed',end=1,trace=[])],f'r{i}')
        bounded=a._read_agent_history(ws,'feed0002')['agents']
        self.assertEqual(len(bounded),a._AGENT_HISTORY_BATCHES_LIMIT)
        self.assertEqual(bounded[0]['batch'],'xb5')

    def test_agents_history_api(self):
        a,ws=self.a,self.ws
        web=a.WebSession(ws.session_uuid,self.history[0],conn_resolver=None,client_factory=None,timeout_applier=None,default_workspace=ws)
        results=[]
        request=SimpleNamespace(app=SimpleNamespace(workspace=ws,registry=SimpleNamespace(ensure=lambda _:web)),
                                _json=lambda status,x:results.append((status,x)),_error=lambda status,x:results.append((status,x)),require_idle=lambda *_:True)
        def post(**kw):
            a.route_post_api_tasks(request,SimpleNamespace(body=dict(session=web.uuid,**kw)))
            return results[-1]
        a._archive_agents(ws,web.uuid,[dict(id='a1',batch='b1',task='old',status='completed',end=1,trace=[])],'r1')
        a._archive_agents(ws,web.uuid,[dict(id='a2',batch='b2',task='keep',status='completed',end=1,trace=[])],'r2')
        status,body=post(action='show')
        self.assertEqual(status,200)
        self.assertEqual(body['run']['agents_archived'],2)
        self.assertNotIn('agents_history',body)
        status,body=post(action='show',agents_history=True)
        self.assertEqual([x['id'] for x in body['agents_history']],['a1','a2'])
        status,body=post(action='agents_history',value={'delete':['a1']})
        self.assertEqual(status,200)
        self.assertEqual([x['id'] for x in body['agents_history']],['a2'])
        status,body=post(action='agents_history',value={'clear':'confirm'})
        self.assertEqual(body['agents_history'],[])
        self.assertEqual(post(action='agents_history',value={'delete':['none']})[0],400)

    def test_tasks_api_exposes_git(self):
        a,ws=self.a,self.ws
        repo=Path(self.root)/'api-git-repo'; repo.mkdir()
        a._git_run(str(repo),['init','-q'])
        a._git_run(str(repo),['-c','user.email=t@e','-c','user.name=t','commit','-q','--allow-empty','-m','init'])
        (repo/'api-git.txt').write_text('x')
        web=a.WebSession(ws.session_uuid,self.history[0],conn_resolver=None,client_factory=None,timeout_applier=None,default_workspace=ws)
        web.bind_workspace(str(repo))
        results=[]
        request=SimpleNamespace(app=SimpleNamespace(workspace=ws,registry=SimpleNamespace(ensure=lambda _:web)),
                                _json=lambda status,x:results.append((status,x)),_error=lambda status,x:results.append((status,x)),require_idle=lambda *_:True)
        a._git_cache_clear()
        a.route_post_api_tasks(request,SimpleNamespace(body=dict(session=web.uuid)))
        status,body=results[-1]
        self.assertEqual(status,200)
        self.assertTrue(body['git']['is_git'])
        self.assertTrue(body['git']['branch'])
        self.assertEqual(body['git']['workspace'],str(repo))
        self.assertEqual(body['git']['untracked'],1,body['git'])
        self.assertEqual(len(body['git']['files']),1)

    def test_batches_and_guards(self):
        a,w=self.a,self.ws
        w.todo([dict(title='one',status='completed'),dict(title='two')],0)
        a._center_command(w,'/todo cancel t2')
        # 全部结束时不写列表明细 —— 但要留一行版本提示：这正是模型容易以为
        # 「新批 → 版本归零」的时刻（真实会话 74524373 就是这么错的）。
        finished = a._todo_note(a._todos(w))
        self.assertIn(f"version={a._todos(w)['version']}", finished)
        self.assertIn('new batch keeps this version', finished)
        self.assertNotIn('open/blocked', finished)
        # 那一行只在刚结束那一次说：每轮重复注入会被模型复述到输出里，用户看到
        # 对话里凭空多出一段英文（真实会话 9363b701）。
        once = a._todo_note(a._todos(w), finished_notice=False)
        self.assertNotIn('Checklist finished', once)
        self.assertNotIn('new batch keeps this version', once)
        # 用户约束不受这个开关影响，仍要照常给模型。
        w2 = a.Workspace(tempfile.mkdtemp(prefix="todo-rules-"))
        a._todos(w2, rules={'no_shell': True}, version=0, user=True)
        self.assertIn('no_shell', a._todo_note(a._todos(w2), finished_notice=False))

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

    def test_finished_notice_once(self):
        """「清单已结束」的版本提示只在刚结束那一次注入模型。

        以前每轮都往最后一条用户消息里贴，模型会把它复述到思考/输出里，用户
        就在对话里多看到一段与上下文无关的英文（真实会话 9363b701）。
        """
        a = self.a
        sent = []

        def chat(messages, tools, **kw):
            sent.append(json.dumps(messages, ensure_ascii=False))
            return dict(role='assistant', content='ok')

        self.ws.run_tool('todo', dict(version=0, changes=[dict(title='t1', status='completed')]))
        self.assertTrue(self.run_script(chat))
        self.assertIn('Checklist finished', sent[-1])
        sent.clear()
        self.assertTrue(self.run_script(chat))
        self.assertNotIn('Checklist finished', sent[-1])
        # 新一批再完成（version 变了）要重新提示一次：那才是模型容易搞错 version
        # 的时刻。
        state = a._todos(self.ws)
        self.ws.run_tool('todo', dict(version=state['version'], changes=[dict(title='t2')]))
        state = a._todos(self.ws)
        self.ws.run_tool('todo', dict(version=state['version'],
                                      changes=[dict(id='t2', status='completed')]))
        sent.clear()
        self.assertTrue(self.run_script(chat))
        self.assertIn('Checklist finished', sent[-1])

    def test_agent_card_notes_filter(self):
        """子代理卡片不列「验证记录/文件修改」。

        checked / changed 是 evidence() 给待办记的账，detail 就是工具名：子代理
        每次工具调用都会多出一条「验证记录 run_command」「文件修改 write_file」，
        而参数和结果在卡片的工具轨迹里已经有了。
        """
        page = (Path(__file__).resolve().parents[1] / "benben-agent.py").read_text(encoding="utf-8")
        routine = re.search(r"const TC_AGENT_ROUTINE = \[(.*?)\];", page, re.S)
        self.assertIsNotNone(routine)
        self.assertIn("'checked'", routine.group(1))
        self.assertIn("'changed'", routine.group(1))
        # 卡片（tcAgentCard）和签名（tcAgentsSig）都用同一份名单过滤，
        # 两处口径一致才不会 80ms 一次地重建面板。
        self.assertEqual(page.count("!TC_AGENT_ROUTINE.includes(e.kind)"), 2)

    def test_empty_changes_reads(self):
        a,w=self.a,self.ws
        w.todo([dict(title='one',status='completed')],0)
        state=json.loads(w.todo(changes=[],version=999))
        self.assertEqual(state['version'],1)
        self.assertEqual([r['title'] for r in state['items']],['one'])
        w.todo([dict(title='two')],1)
        state=json.loads(w.todo(changes=[],history=True,version=999))
        self.assertEqual([r['title'] for r in state['history']],['one'])
        self.assertEqual([r['title'] for r in state['items']],['two'])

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

    def test_time_reminder_in_next_request(self):
        a=self.a
        budget=a.TurnBudget(max_tool_calls=1000)
        prompts=[]
        def respond(messages,tools,**kw):
            prompts.append(messages[1]['content'])
            if len(prompts)==1:
                # 第一次模型请求之后模拟已耗时 300s，提醒应随下一次正常请求发送。
                budget.started -= 300
                return call('list_dir',path='.')
            return dict(role='assistant',content='结束')
        self.assertTrue(self.run_script(respond,budget=budget))
        self.assertEqual(len(prompts),2)
        self.assertNotIn('[time]',prompts[0])
        self.assertIn('[time]',prompts[1])
        self.assertIn('only a reminder',prompts[1])
        self.assertEqual(budget.tool_calls,1)
        run=a._last_run(self.ws,self.ws.session_uuid)
        self.assertTrue(any(e.get('kind')=='time_reminder' for e in run.get('timeline',[])),run.get('timeline'))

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

    def test_git_snapshot_in_turn(self):
        a=self.a
        # 一个全新的仓库：分支名读得到，改动统计随工作区变化。
        repo=Path(self.root)/'gitrepo'; repo.mkdir()
        a._git_run(str(repo),['init','-q'])
        a._git_run(str(repo),['-c','user.email=t@e','-c','user.name=t','commit','-q','--allow-empty','-m','init'])
        (repo/'new.txt').write_text('x')
        a._git_cache_clear()
        snap=a._run_git_snapshot(SimpleNamespace(root=str(repo)))
        self.assertTrue(snap['branch'])
        self.assertEqual((snap['untracked'],snap['changes']),(1,1),snap)
        # 真实回合：开始与结束各记一次。
        root=self.ws.root
        a._git_run(root,['init','-q'])
        a._git_run(root,['-c','user.email=t@e','-c','user.name=t','commit','-q','--allow-empty','-m','init'])
        a._git_cache_clear()
        self.assertTrue(self.run_script([dict(role='assistant',content='ok')]))
        run=a._last_run(self.ws,self.ws.session_uuid)
        for key in ('git_start','git_end'):
            self.assertIn(key,run)
            self.assertTrue(run[key]['branch'])
            self.assertFalse(run[key]['detached'])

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
