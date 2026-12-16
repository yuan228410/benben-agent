"""本地资源回落检查：python3 -B tests/manual_session_resources.py [批次数]。"""
import gc
import importlib.util
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import tracemalloc
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch


class LocalClient:
    last_usage = {}

    def chat(self, messages, tools, cancel_event):
        assert not cancel_event.is_set()
        return {'content': messages[-1]['content'], 'tool_calls': []}


def resources():
    gc.collect()
    status = Path('/proc/self/status').read_text().splitlines()
    rss = next(int(line.split()[1]) for line in status if line.startswith('VmRSS:'))
    return (threading.active_count(), len(os.listdir('/proc/self/fd')), rss,
            tracemalloc.get_traced_memory()[0] // 1024)


def exercise(a, home, batches):
    class LocalRunner(a.TaskSubagentRunner):
        def _resolve_client(self, model, connection_name):
            return LocalClient()

    workspace = a.Workspace(home)
    registry = a.SessionRegistry(lambda key: a.WebSession(
        key, {'role': 'system', 'content': 's'}, conn_resolver=lambda _: None,
        client_factory=lambda _: None, timeout_applier=lambda _: None,
        default_workspace=workspace))
    keys = []
    for i in range(8):
        disk = a.create_session('local', home)
        disk.log([{'role': 'system'}, {'role': 'user', 'content': str(i) * 8192}])
        keys.append(disk.uuid)

    def cycle(key):
        session = registry.start_turn(key)
        assert session is not None and session.session_uuid == key
        turn = session.cancel
        events = []
        viewer = session.subscribe(events.append, turn=turn)
        assert viewer is not None
        try:
            runner = LocalRunner(workspace, lambda _: LocalClient())
            result = runner.run(key, parent_connection='local', parent_cancel=turn)
            assert result.ok and result.text == key
            session.publish({'type': 'delta', 'text': result.text})
            assert session.request_stop()
            assert runner.run(key, parent_connection='local', parent_cancel=turn).cancelled
        finally:
            session.end_turn(turn)
            viewer.thread.join(3)
        assert not viewer.thread.is_alive()
        assert [e['type'] for e in events] == ['delta', 'done']
        assert events[0]['text'] == key and events[1]['stopped']

    def batch():
        with ThreadPoolExecutor(max_workers=len(keys)) as pool:
            for _ in range(5):
                list(pool.map(cycle, keys))
                assert registry.evict_idle(0) == len(keys)
                assert registry.count() == 0

    tracemalloc.start()
    batch()
    baseline = resources()
    print('批次 线程 文件描述符 RSS_KiB Python存活分配_KiB', flush=True)
    print('预热', *baseline, flush=True)
    start = time.monotonic()
    for i in range(1, batches + 1):
        batch()
        current = resources()
        if i % max(1, batches // 5) == 0 or i == batches:
            print(i, *current, flush=True)
        assert current[:2] == baseline[:2], (baseline, current)
    print('完成', batches * 5 * len(keys), '轮，耗时秒', round(time.monotonic() - start, 2))
    tracemalloc.stop()


if __name__ == '__main__':
    if not sys.platform.startswith('linux') or not __debug__:
        raise SystemExit('请在 Linux 上运行且不要禁用断言')
    with tempfile.TemporaryDirectory(dir=Path.cwd()) as home, patch.dict(os.environ, {
            'HOME': home, 'TMPDIR': home, 'PATH': os.environ['PATH'],
            'BENBEN_CONFIG': str(Path(home) / 'config.json')}, clear=True):
        path = Path(__file__).resolve().parents[1] / 'benben-agent.py'
        spec = importlib.util.spec_from_file_location('resource_agent', path)
        agent = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = agent
        spec.loader.exec_module(agent)
        exercise(agent, home, int(sys.argv[1]) if len(sys.argv) > 1 else 25)
