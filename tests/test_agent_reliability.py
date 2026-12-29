"""离线行为评测：临时项目、并发提交、实际工具分发、故障注入。"""
import ast
import os
import re
import sys
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).parent))
import test_tool_extensions as base


class Reliability(unittest.TestCase):
    setUpClass = classmethod(base.Extensions.setUpClass.__func__)
    setUp = base.Extensions.setUp
    put = base.Extensions.put
    call = base.Extensions.call

    def test_race(self):
        self.put('a','init')
        other = self.a.Workspace(str(self.root))
        other.session_uuid = 'ffff1234'
        barrier = threading.Barrier(2)
        def edit(ws, new):
            with patch.object(ws, '_approve', side_effect=lambda *a,**k: (barrier.wait(5),True)[1]):
                try:
                    ws.write_file('a',new)
                except self.a.ToolError as e:
                    self.assertIn('conflict',str(e))
                    return False
                return True
        with ThreadPoolExecutor(2) as pool:
            calls = [pool.submit(edit,w,v) for w,v in [(self.ws,'first'),(other,'second')]]
            results = [f.result() for f in calls]
        self.assertEqual(sum(results),1)
        self.assertEqual((self.root/'a').read_text(), 'first' if results[0] else 'second')

    def test_stale_and_undo(self):
        self.put('a','old')
        self.call('read_file',path='a')
        other = self.a.Workspace(str(self.root))
        other.session_uuid = 'ffff1234'
        other.write_file('a','new')
        with self.assertRaisesRegex(self.a.ToolError,'conflict'):
            self.ws.write_file('a','lost')
        self.assertIn('new',self.ws.read_file('a'))
        self.ws.write_file('a','updated')
        self.put('a','manual')
        with self.assertRaisesRegex(self.a.ToolError,'conflict'):
            self.ws.undo()
        self.assertEqual((self.root/'a').read_text(),'manual')
        self.put('a','updated')
        self.ws.undo()
        self.assertEqual((self.root/'a').read_text(),'new')

    def test_rollback(self):
        for path in 'ab':
            self.put(path,'old')
        actual = self.ws._write_text
        def fail(path,*args,**kwargs):
            if Path(path).name == 'b':
                raise OSError('full')
            actual(path,*args,**kwargs)
        with patch.object(self.ws,'_write_text',side_effect=fail):
            with self.assertRaisesRegex(self.a.ToolError,'full'):
                self.ws.multi_edit(edits=[dict(path=p,old_string='old',new_string='new') for p in 'ab'])
        self.assertEqual([(self.root/p).read_text() for p in 'ab'],['old','old'])

    def test_search_modes(self):
        self.put('lib.py','def target(): pass\ntarget()\ntarget()\nother_target()\n')
        out=self.call('search',pattern='target()',literal=True,whole_word=True,start_line=3,end_line=4)
        self.assertEqual(out,'lib.py:3: target()')
        out=self.call('search',pattern='target',mode='definition')
        self.assertIn('lib.py:1: target',out)
        self.assertNotIn('lib.py:2',out)
        self.assertIn('no matches',self.call('search',pattern='target',exclude=['*.py']))
        self.put('file','甲乙丙丁')
        self.assertIn('乙丙\n... next char_offset=3',self.call('read_file',path='file',char_offset=1,char_limit=2))

    def test_ast_cache(self):
        self.a._outline_cache_clear()
        self.put('lib.py','@decorate\ndef target():\n    return 1234\n')
        with patch('ast.parse',wraps=ast.parse) as parsed:
            self.ws.read_file_outline('lib.py')
            self.assertNotIn('return',self.ws.read_symbol('lib.py',['target'],signatures_only=True))
            self.ws.diagnostics(['lib.py'],checks=['duplicate_definitions'])
            self.assertEqual(parsed.call_count,1)
        self.put('lib.py','def other(): pass\n')
        self.assertIn('other',self.ws.read_symbol('lib.py',['other']))

    def test_node_export(self):
        self.put('x.cjs','module.exports.handle = function internal() { return 7; };')
        self.assertIn('=== handle',self.ws.read_symbol('x.cjs',['handle']))

    def test_output_policy(self):
        text = 'x'*30000+'\nerror: middle\n'+'y'*30000
        out = self.a._budget_results([('diagnostics','id',text,None)],self.ws)[0][2]
        self.assertIn('error: middle',out)
        self.assertLessEqual(len(out),self.a.compression_limit())
        # run_command 的输出同样是按行的日志：截断不能切在半行上
        rows = ''.join('LINE_%d %s\n' % (i,'x'*400) for i in range(1,301))
        cut = self.a._budget_results([('run_command','id',rows,None)],self.ws)[0][2]
        head, _, rest = cut.partition('\n... [')
        self.assertTrue(head.split('\n')[-1].startswith('LINE_'),
                        'head 切在半行: %r' % head[-40:])
        self.assertTrue(all(re.fullmatch(r'LINE_\d+ x{400}', l) for l in head.split('\n')),
                        'head 里有半行: %r' % [l[:20] for l in head.split('\n')
                                              if not re.fullmatch(r'LINE_\d+ x{400}', l)])
        tail_first = rest.split('\n')[1] if '\n' in rest else ''
        self.assertTrue(tail_first.startswith('LINE_'), 'tail 从半行开始: %r' % tail_first[:40])
        self.assertNotIn('\n\n... [', cut, 'head 与提示之间有空行')
        # [highlights] 按字符截同样会切出半行
        hint = self.a._result_highlights(
            'run_command', ''.join('error: e%d %s\n' % (i, 'y' * 200) for i in range(1, 40)), 300)
        last = hint.rstrip('\n').split('\n')[-1]
        self.assertTrue(re.fullmatch(r'error: e\d+ y+', last) and len(last) == 186,
                        'highlight 半行: %r' % last[-30:])
        room = lambda x:self.a._result_room([('read_file','id',x*4000,None)],2048)
        self.assertLess(room('汉'),room('a'))
        self.assertEqual(self.a._call_key('read_file','{"a":1,"b":2}'),self.a._call_key('read_file','{ "b":2,"a":1}'))

    def test_regex_limits(self):
        self.put('slow.txt', 'a'*42+'!')
        procs = []
        launch = self.a.subprocess.Popen
        def record(*args, **kwargs):
            p = launch(*args, **kwargs)
            procs.append(p)
            return p
        with patch.object(self.a.subprocess, 'Popen', side_effect=record):
            with patch.object(self.a, 'MAX_SEARCH_SECONDS', .25):
                with self.assertRaisesRegex(self.a.ToolError,'timeout'):
                    self.call('search',path='slow.txt',pattern='^(a+)+$')
            event = threading.Event()
            timer = threading.Timer(.3, event.set)
            timer.start()
            try:
                with patch.object(self.a.Workspace, 'cancel_event', new=event, create=True):
                    with self.assertRaises(self.a.ChatCancelled):
                        self.ws.search(path='slow.txt',patterns=['none','^(a+)+$'])
            finally:
                timer.cancel()
                timer.join()
        self.assertEqual(len(procs),2)
        self.assertTrue(all(p.poll() is not None for p in procs))
        self.put('slow.txt','起点\nAA12\n终点\n')
        result=self.call('search',path='slow.txt',patterns=['aa[0-9]+','终点'],ignore_case=True,context=1)
        self.assertIn('slow.txt:2: AA12',result)
        self.assertIn('> slow.txt:3: 终点',result)

    def test_definition_versions(self):
        self.put('a.py','def first(): pass\ndef after(): pass\n')
        def query(_):
            return self.ws.search(path='a.py',pattern='after',mode='definition')
        with patch.object(self.a, 'open', wraps=open, create=True) as opened:
            with ThreadPoolExecutor(4) as pool:
                self.assertTrue(all('a.py:2:' in s for s in pool.map(query,range(12))))
            self.assertEqual(opened.call_count,1)
            self.assertIn('no matches',self.ws.search(path='a.py',pattern='after',mode='definition',end_line=1))
            self.assertEqual(opened.call_count,1)
            self.put('other.py','def first(): pass\ndef newer(): pass\n')
            os.replace(self.root/'other.py',self.root/'a.py')
            self.assertIn('no matches',query(0))
            self.assertEqual(opened.call_count,2)
            self.assertIn('a.py:2:',self.ws.search(path='a.py',pattern='newer',mode='definition'))

    def test_index_timing(self):
        self.put('large.py',''.join('def func%d(): return %d\n'%(i,i) for i in range(1000)))
        timings=[]
        for _ in range(5):
            start=time.perf_counter()
            out=self.ws.search(pattern='func999',path='large.py',mode='definition')
            timings.append(round((time.perf_counter()-start)*1000,2))
            self.assertIn('large.py:1000:',out)
        print('1000 个定义定位，首次/后续耗时(ms)：',timings)


if __name__=='__main__':
    unittest.main()
