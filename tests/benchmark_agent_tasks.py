"""默认离线比较四个协议的实际请求字节。显式 --profile 才调用选定的内网连接。"""
import argparse
import io
import json
import runpy
import tempfile
import time
from pathlib import Path
from unittest.mock import patch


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
