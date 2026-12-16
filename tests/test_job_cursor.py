"""真实前台读页、后台等待、游标失效与滚动缓冲测试。"""
import sys
import time
import unittest
from unittest.mock import patch
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent))
import test_tool_extensions as base


class Cursor(unittest.TestCase):
    setUpClass = classmethod(base.Extensions.setUpClass.__func__)
    setUp = base.Extensions.setUp

    def test_rollover(self):
        job = self.a._BackgroundJob('sample', '', 'sh')
        with patch.object(self.a, 'BACKGROUND_JOB_OUTPUT_CHARS', 8):
            job.append('0123456789')
            self.assertEqual(job.page(0, 3), ('234',5,2,10))
            job.append('甲乙')
            self.assertEqual(job.page(5, 8), ('56789甲乙',12,0,12))
            self.assertEqual(job.page(12,8), ('',12,0,12))
            with self.assertRaises(self.a.ToolError):
                job.page(13,8)

    def test_wait_includes_delayed_final_output(self):
        original = self.a._BackgroundJob.append

        def delayed(job, text):
            time.sleep(0.15)
            original(job, text)

        with patch.object(self.a._BackgroundJob, 'append', delayed):
            for cursor in (None, 0):
                start = self.ws.run_command('printf final-line', timeout_seconds=5, background=True)
                result = self.ws.job_output(id=start.split()[1], cursor=cursor, wait_seconds=2)
                self.assertIn('exited', result.splitlines()[0])
                self.assertIn('final-line', result.split('\n---\n', 1)[-1])

    def test_live(self):
        start = self.ws.run_command('printf first; sleep 0.2; printf second',timeout_seconds=10, background=True)
        job_id = start.split()[1]
        cursor = 0
        data = ''
        deadline = time.monotonic()+5
        while time.monotonic()<deadline and len(data)<11:
            result = self.ws.dispatch('job_output',dict(id=job_id,cursor=cursor,wait_seconds=1))
            head, body = result.split('\n---\n',1)
            self.assertIn('dropped=0',head)
            cursor = int(head.split('next_cursor=')[1].split()[0])
            data += body
        self.assertEqual(data, 'firstsecond')
        self.assertEqual(cursor,11)
        self.assertIn('exited',self.ws.job_output(id=job_id,wait_seconds=2))


if __name__ == '__main__':
    unittest.main()
