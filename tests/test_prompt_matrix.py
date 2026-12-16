"""Offline regression matrix for runtime capabilities and serialized prompts."""
import importlib.util
import io
import itertools
import json
import tempfile
from pathlib import Path
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('prompt_matrix', Path(__file__).resolve().parents[1] / 'benben-agent.py')
a = importlib.util.module_from_spec(spec)
spec.loader.exec_module(a)

with tempfile.TemporaryDirectory() as root:
    w = a.Workspace(root)
    client = a.ChatClient('https://offline.invalid/v1', '', 'offline')
    for plan, readonly, shell, confirm, scheduled in itertools.product([False, True], repeat=5):
        w.plan_mode, w.read_only, w.allow_shell = plan, readonly, shell
        w.confirm, w.scheduled_run = confirm, scheduled
        mode = 'scheduled' if scheduled else 'web'
        system = a._runtime_system_message(w, mode)
        response = io.BytesIO(b'{"choices":[{"message":{"role":"assistant","content":"ok"},"finish_reason":"stop"}]}')
        with patch('urllib.request.urlopen', return_value=response) as send:
            client.chat([system, {'role': 'user', 'content': '测试'}], a.tool_schemas(w))
        wire = json.loads(send.call_args.args[0].data)
        prompt = wire['messages'][0]['content']
        names = {tool['function']['name'] for tool in wire['tools']}
        assert prompt.startswith(a.SYSTEM_PROMPT)
        assert ('## Commands' in prompt) == ('run_command' in names)
        assert ('## Editing' in prompt) == ('edit_file' in names)
        assert ('## Public lookup' in prompt) == ('http_request' in names)
        assert ('Plan mode:' in prompt) == plan
        assert ('Execute clear' in prompt) == (not plan and not readonly)
        assert ('runtime approval enabled' in prompt) == (confirm and not scheduled)
        assert ('Delegate independent' in prompt) == ('spawn_task' in names)
        for name in ('create_goal', 'submit_plan', 'request_side_effect', 'list_shells'):
            if name in prompt:
                assert name in names, name
    print('32 serialized mode combinations passed')
    w = a.Workspace(root)
    for status in ('active', 'paused', 'blocked', 'reviewing', 'completed', 'cancelled'):
        w.goal_result = {'status': status, 'objective': '保留目标', 'revision': 1}
        text = a._runtime_system_message(w, 'interactive')['content']
        assert ('保留目标' in text) == (status not in ('completed', 'cancelled'))
        assert ('complete_goal' in text) == (status == 'active')
        assert ('Execute clear' in text) == (status in ('active', 'completed', 'cancelled'))
    w.goal_result = None
    profile = {'name': '测试', 'read_only': True, 'persona': '## Mode\n自定义'}
    before = a.tool_schemas(w)
    preview = a._runtime_system_message(w, 'web', profile, preview=True)['content']
    assert '### Mode' in preview and '## Editing' not in preview
    assert a.tool_schemas(w) is before and '## Editing' in a._runtime_system_message(w, 'web')['content']
    w.memory_only = True
    empty = a._runtime_system_message(w, 'scheduled')['content']
    assert all(x not in empty for x in ('## Commands', '## Editing', 'create_goal', 'Public reads'))
    for label, baseline, flags in [('web', 7628, {}), ('plan', 8852, {'plan_mode': True}),
                                   ('read-only', 6528, dict(read_only=True, shell_enabled=False, write_enabled=False))]:
        text = a.build_system_prompt('/workspace', {}, w.shell_state, 'web', **flags)
        size = len(text.encode())
        print(label, baseline, '->', size, 'UTF-8 bytes')
        assert size < baseline
