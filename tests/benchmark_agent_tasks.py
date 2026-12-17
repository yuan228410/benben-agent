"""默认离线比较四个协议的实际请求字节。显式 --profile 才调用选定的内网连接。"""
import argparse
import io
import json
import runpy
import tempfile
import time
from pathlib import Path
from unittest.mock import patch


def workflow(a, client, tmp):
    """Script the model only; use actual request serializers, turn loop, tools and files."""
    root = Path(tmp, type(client).__name__)
    root.mkdir()
    ws = a['Workspace'](str(root))
    ws.session_uuid = 'b00bf001'
    ws.checkpoint_store = a['CheckpointStore'](str(root/'checkpoints'))
    source = 'def value(): return 7\n'
    (root/'calc.py').write_text(source, encoding='utf8')
    (root/'expect.txt').write_text('7', encoding='utf8')
    history = [dict(role='user',content='把 value 和预期值改为 8，验证后整批还原。')]
    sizes = []
    def reply(messages, tools, **kwargs):
        body = client._build_payload(messages,tools)
        sizes.append(len(json.dumps(body,ensure_ascii=False).encode()))
        step = len(sizes)
        last = messages[-1]['content']
        if step == 1:
            name, params = 'read_symbol', dict(path='calc.py', symbols=['value'],with_version=True)
        elif step == 2:
            version = last.split()[1]
            name, params = 'multi_edit', dict(edits=[dict(path='calc.py',symbol='value',version=version,new_string='def value(): return 8'),
                                                    dict(path='expect.txt',old_string='missing',new_string='8')])
        elif step == 3:
            assert (root/'calc.py').read_text()==source and 'batch_id=' in last
            name, params = 'multi_edit', dict(batch_id=last.split('batch_id=')[1].split()[0], edits=[dict(index=2,old_string='7')])
        elif step == 4:
            assert (root/'calc.py').read_text()==source.replace('7','8') and (root/'expect.txt').read_text()=='8', last
            name, params = 'diagnostics',dict(paths=['calc.py'])
        elif step == 5:
            assert 'syntax OK' in last
            name, params = 'undo',dict(batch=True)
        else:
            assert 'undid batch' in last
            return dict(role='assistant',content='done')
        call = dict(id='c'+str(step), type='function',function=dict(name=name,arguments=json.dumps(params)))
        return dict(role='assistant',content='',tool_calls=[call])
    started=time.monotonic()
    with patch.object(client,'chat',side_effect=reply):
        assert a['run_turn'](client,ws,history,8)
    assert (root/'calc.py').read_text()==source and (root/'expect.txt').read_text()=='7'
    stats=a['_tool_quality'](history)
    assert sum(r['attempts'] for r in stats)==5 and sum(r['retries'] for r in stats)==1
    ws.close()
    print('离线任务通过：5 次工具，1 次局部重试，6 轮请求字节',sum(sizes),'耗时 ms',round((time.monotonic()-started)*1000,1))


def main():
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument('--profile', action='append', help='仅指定已授权的连接；可重复传参比较多个模型，不传则不联网')
    args.add_argument('--repeat', type=int, default=1, choices=range(1,11))
    options = args.parse_args()
    root = Path(__file__).resolve().parents[1]
    a = runpy.run_path(str(root/'benben-agent.py'))
    if options.profile:
        protocols = []
        for profile in options.profile:
            selected = argparse.Namespace(**vars(options))
            selected.profile = profile
            conn = a['resolve_connection'](selected, a['load_config'](), use_env=False)
            protocols.append((a['build_client'](conn, timeout=40, max_retries=0, max_tokens=120), None))
    else:
        protocols = [(a[name]('https://mock.invalid/v1','','synthetic',max_retries=0),payload) for name,payload in [
            ('ChatClient',dict(choices=[dict(message=dict(role='assistant',content='731'),finish_reason='stop')])),
            ('ResponsesClient',dict(status='completed',output=[dict(type='message',role='assistant',content=[dict(type='output_text',text='731')])])),
            ('GeminiClient',dict(candidates=[dict(content=dict(role='model',parts=[dict(text='731')]),finishReason='STOP')])),
            ('AnthropicClient',dict(type='message',content=[dict(type='text',text='731')],stop_reason='end_turn'))]]
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        ws = a['Workspace'](tmp)
        lines = ['def task%d(): return %d'%(i,i) for i in range(1000)]
        Path(tmp,'synthetic.py').write_text('\n'.join(lines),encoding='utf8')
        variants = [('full',ws.read_file('synthetic.py')),('symbol',ws.read_symbol('synthetic.py',['task731']))]
        for client, mock in protocols:
            print(type(client).__name__, client.model)
            if mock is not None:
                workflow(a, client, tmp)
                # Compare serialized tool history before/after outbound reuse, same model and schema.
                history = [dict(role='user', content='Read the same file twice.')]
                body = variants[0][1]
                for ident in ('c1','c2'):
                    call = dict(id=ident, type='function', function=dict(name='read_file', arguments='{"path":"synthetic.py"}'))
                    history.extend([dict(role='assistant',content='',tool_calls=[call]),
                                    dict(role='tool',tool_call_id=ident,content=body,
                                         _tool_status=dict(ok=True,name='read_file',source_chars=len(body),request_hash='same'))])
                tools = [t for t in a['tool_schemas'](ws) if t['function']['name'] == 'read_file']
                payloads = [json.dumps(client._build_payload(h,tools),ensure_ascii=False).encode()
                            for h in (history,a['_reuse_visible_reads'](history))]
                assert payloads[0].count(b'task731') == 2 and payloads[1].count(b'task731') == 1
                print('重复读取请求字节', len(payloads[0]), '->', len(payloads[1]))
            for run in range(options.repeat):
                sizes=[]
                for kind, body in (variants if run%2==0 else variants[::-1]):
                    messages = [dict(role='user',content='Return only the integer returned by task731.\n'+body)]
                    before=time.monotonic()
                    if mock is not None:
                        def capture(req,*args,**kw):
                            sizes.append(len(req.data))
                            assert b'task731' in req.data
                            response=io.BytesIO(json.dumps(mock).encode())
                            response.status=200
                            response.headers={}
                            return response
                        with patch('urllib.request.urlopen',capture):
                            reply=client.chat(messages,[])
                        print(type(client).__name__,kind,'请求字节',sizes[-1])
                    else:
                        reply=client.chat(messages,[])
                        usage=a['normalize_usage'](client.last_usage)
                        print(type(client).__name__, kind,'正确',reply.get('content','').strip()=='731',
                              '耗时秒',round(time.monotonic()-before,3),'用量',usage)
                if mock is not None:
                    assert len(sizes)==2 and (sizes[0]>sizes[1])==(run%2==0)


if __name__=='__main__':
    main()
