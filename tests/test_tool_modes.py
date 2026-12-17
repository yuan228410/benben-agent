"""编辑工具占位参数回归；隔离工作区。"""
import unittest
import test_tool_extensions as base


class ToolModes(unittest.TestCase):
    setUpClass = classmethod(base.Extensions.setUpClass.__func__)
    setUp = base.Extensions.setUp
    put = base.Extensions.put
    call = base.Extensions.call

    def test_exact(self):
        self.put('x', 'a')
        self.call('edit_file', path='x', old_string='a', new_string='b', version='', start_line=0, end_line=0)
        self.assertEqual((self.root/'x').read_text(), 'b')

    def test_line(self):
        self.put('x', 'a\nb\n')
        version = self.call('read_file', path='x', with_version=True).splitlines()[0].split(': ')[1]
        args = dict(path='x', old_string='', new_string='', version=version, start_line=1, end_line=1)
        self.call('edit_file', **args)
        with self.assertRaisesRegex(self.a.ToolError, 'stale'):
            self.call('edit_file', **args)
        self.assertEqual((self.root/'x').read_text(), 'b\n')

    def test_exact_conflict(self):
        self.put('x', 'a')
        for field in (dict(version='real'), dict(start_line=1), dict(end_line=1), dict(start_line=False)):
            with self.assertRaises(self.a.ToolError):
                self.call('edit_file', path='x', old_string='a', new_string='', **field)
        self.assertEqual((self.root/'x').read_text(), 'a')

    def test_batch(self):
        self.put('x', 'a')
        edits = [dict(index=1, old_string='a', new_string='b'), dict(index=0, old_string='b', new_string='c')]
        self.call('multi_edit', path='x', batch_id='', edits=edits)
        self.assertEqual(edits[0]['index'], 1)
        self.assertEqual((self.root/'x').read_text(), 'c')

    def test_wrong_index(self):
        self.put('x', 'a')
        for index in (2, -1, True, False, '1'):
            with self.assertRaises(self.a.ToolError):
                self.call('multi_edit', path='x', edits=[dict(index=index, old_string='a', new_string='')])
        self.assertEqual((self.root/'x').read_text(), 'a')

    def test_retry(self):
        self.put('x', 'a')
        failure = self.ws.run_tool('multi_edit', dict(path='x', edits=[dict(index=1, old_string='z', new_string='b')]))
        token = failure.data['batch_id']
        item = dict(index=1, old_string='a', new_string='', replace_all=False, path='')
        for change in (dict(new_string='other'), dict(replace_all=True), dict(path='other')):
            with self.assertRaises(self.a.ToolError):
                self.call('multi_edit', batch_id=token, edits=[dict(item, **change)])
        self.call('multi_edit', batch_id=token, path='', edits=[item])
        self.assertEqual((self.root/'x').read_text(), 'b')


if __name__ == '__main__':
    unittest.main()
