"""默认离线比较三个协议的实际请求字节。显式 --profile 才调用选定的内网连接。"""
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
    args.add_argument('--profile', help='仅指定已授权的内网连接；不传则不联网')
    args.add_argument('--repeat', type=int, default=1, choices=range(1,11))
    options = args.parse_args()
    root = Path(__file__).resolve().parents[1]
    a = runpy.run_path(str(root/'benben-agent.py'))
    if options.profile:
        conn = a['resolve_connection'](options,a['load_config'](),use_env=False)
        protocols = [(a['build_client'](conn, timeout=40,max_retries=0,max_tokens=120),None)]
    else:
        protocols = [(a[name]('https://mock.invalid/v1','','synthetic',max_retries=0),payload) for name,payload in [
            ('ChatClient',dict(choices=[dict(message=dict(role='assistant',content='731'),finish_reason='stop')])),
            ('ResponsesClient',dict(status='completed',output=[dict(type='message',role='assistant',content=[dict(type='output_text',text='731')])])),
            ('AnthropicClient',dict(type='message',content=[dict(type='text',text='731')],stop_reason='end_turn'))]]
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        ws = a['Workspace'](tmp)
        lines = ['def task%d(): return %d'%(i,i) for i in range(1000)]
        Path(tmp,'synthetic.py').write_text('\n'.join(lines),encoding='utf8')
        variants = [('full',ws.read_file('synthetic.py')),('symbol',ws.read_symbol('synthetic.py',['task731']))]
        for client, mock in protocols:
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
