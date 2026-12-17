"""离线 Chrome 验证内嵌 Web UI；使用临时用户目录和合成消息。"""
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
CHECK = r'''
(async () => {
  const check = (ok, name) => { if (!ok) throw Error(name); };
  const visit = key => { currentSession = key; switchToPane(key); };
  const el = id => document.getElementById(id);
  const tick = () => new Promise(resolve => setTimeout(resolve, 40));
  const sent = [];
  loadSessions = loadRuntimeSettings = loadSessionPicker = async () => {};
  window.fetch = async (path, opts) => {
    if (path !== '/api/chat/stream') throw Error('离线');
    sent.push(JSON.parse(opts.body));
    return new Response('data: '+JSON.stringify({type:'done',ok:true,session:'a'})+'\n\n');
  };
  const savedApi = api;
  let permission = true;
  let rejectSave = false;
  const submitted=[], builtin={max_steps:50,ssh_timeout:60,stream:true,budget:{max_seconds:0},command_timeout:60,max_command_timeout:600};
  const saved={...builtin,max_steps:80,budget:{max_seconds:10}};
  let failPage=false,compactLoads=0;
  api = async (url, body) => {
    if(url==='/api/compact/config'){compactLoads++;return {presets:{normal:{}},compact_raw:{}};}
    if (url !== '/api/settings') return {};
    if (body) {
      if (rejectSave) throw Error('模拟失败');
      const patch=body.defaults;
      if (patch.create_bot !== undefined) {
        check(Object.keys(patch).join() === 'create_bot', '开关只能提交自身');
        permission=patch.create_bot;
      } else {
        submitted.push(patch);
        if(failPage)throw Error('模拟提交失败');
        for(const [key,value] of Object.entries(patch)) {
          if(typeof value==='object' && value)Object.assign(saved[key],value);else saved[key]=value;
        }
      }
    }
    return {defaults:{...saved,create_bot:permission},builtin,live_keys:['stream']};
  };
  const toggle = el('set-create-bot');
  await loadSettings();
  check(toggle.checked && !toggle.disabled, '已开启配置回填');
  toggle.click(); await tick(); await loadSettings();
  check(permission===false && !toggle.checked, '关闭并重新打开设置');
  rejectSave = true; toggle.click(); await tick();
  check(!toggle.checked && el('create-bot-status').textContent.includes('保存失败'), '失败回滚');
  rejectSave = false; toggle.click(); await tick(); await loadSettings();
  check(permission===true && toggle.checked, '重新开启并回填');
  await openSettingsModal('defaults');
  const change=(id,v)=>{const field=el(id);field.value=v;field.dispatchEvent(new Event('input',{bubbles:true}));};
  check(settingsSaveEl.disabled && !settingsFooterEl.hidden,'未编辑禁用保存');
  check(prefsScroll.clientWidth>220 && prefsScroll.clientHeight>90,'设置页可见空间 '+prefsScroll.clientWidth+'x'+prefsScroll.clientHeight);
  for(const page of prefsPages)for(const field of prefsFields(page)){
    let obj=collectSettings(); for(const key of prefsKey(field.id.slice(4)).split('.')){check(Object.hasOwn(obj,key),'配置映射 '+field.id);obj=obj[key];}
  }
  change('set-max-steps','85'); switchSettingsTab('ssh');change('set-ssh-timeout','90');
  await prefsSavePage();
  check(JSON.stringify(submitted.pop())==='{"ssh_timeout":90}' && el('set-max-steps').value==='85','SSH 不提交其他页面且保留草稿');
  switchSettingsTab('defaults');change('set-max-steps',''); await prefsSavePage();
  check(!submitted.length && el('set-max-steps').getAttribute('aria-invalid')==='true','空值阻止提交');
  change('set-max-steps','95');failPage=true;await prefsSavePage();
  check(prefsCount('defaults')===1 && el('set-max-steps').value==='95','失败保留草稿');
  failPage=false;prefsById('prefs-cancel').click();change('set-budget-seconds','20');
  await prefsSavePage();check(JSON.stringify(submitted.pop())==='{"budget":{"max_seconds":20}}','只提交变化的嵌套字段');
  prefsLaunch.click();
  check(prefsPalette.open && document.activeElement===prefsSearch,'打开搜索');
  check(prefsLaunch.querySelector('svg').clientWidth>0 && (getComputedStyle(prefsLaunch.querySelector('span')).display==='none')===(innerWidth<=760),'响应式搜索入口');
  change('prefs-search','ssh_timeout');
  check(prefsResults.querySelector('mark') && prefsResults.querySelector('strong'),'分组和高亮');
  const press=key=>document.activeElement.dispatchEvent(new KeyboardEvent('keydown',{key,bubbles:true,cancelable:true}));
  press('ArrowDown');check(document.activeElement===prefsResults.querySelector('button'),'向下选择');
  press('ArrowUp');press('Enter');await tick();
  check(prefsPage==='ssh' && document.activeElement===el('set-ssh-timeout'),'搜索跳转');
  document.activeElement.dispatchEvent(new KeyboardEvent('keydown',{key:'k',ctrlKey:true,bubbles:true}));
  check(prefsPalette.open,'快捷搜索');press('Escape');await tick();
  check(!prefsPalette.open&&!settingsModalEl.hidden,'Esc只关闭搜索');
  prefsRows.get(el('set-ssh-timeout')).reset.click();check(el('set-ssh-timeout').value==='60' && toggle.checked,'单项恢复隔离');
  switchSettingsTab('compact'); await tick(); change('cc-idle-minutes','31'); switchSettingsTab('bots');switchSettingsTab('compact');
  check(compactLoads===1 && el('cc-idle-minutes').value==='31','压缩草稿保留');
  const realDialog=openNewSessionDialog;
  let picked='';openNewSessionDialog=(_,id)=>{picked=id;};
  switchSettingsTab('bots');botEditingId='test';chatWithBot();
  check(!settingsModalEl.hidden && settingsModalEl.querySelector('dialog[open]'),'未保存提醒');
  settingsModalEl.querySelector('dialog[open] button').click();await tick();
  check(!picked && !settingsModalEl.hidden,'取消开聊保留修改');
  chatWithBot();settingsModalEl.querySelectorAll('dialog[open] button')[1].click();
  check(settingsModalEl.hidden && picked==='test','放弃修改后开聊');openNewSessionDialog=realDialog;
  await openSettingsModal('defaults');change('set-max-steps','123');
  el('set-max-steps').dispatchEvent(new KeyboardEvent('keydown',{key:'s',ctrlKey:true,bubbles:true}));await tick();
  check(submitted.pop().max_steps===123 && !prefsCount('defaults'),'键盘保存');
  change('set-max-steps','124');switchSettingsTab('ssh');change('set-ssh-timeout','125');
  closeSettingsModal();settingsModalEl.querySelectorAll('dialog[open] button')[2].click();await tick();
  check(settingsModalEl.hidden && saved.max_steps===124 && saved.ssh_timeout===125,'多页保存关闭');
  const mockSettings=api;
  let releaseOld;
  api=()=>new Promise(resolve=>{releaseOld=resolve;});
  const oldOpen=openSettingsModal('defaults');closeSettingsModal();
  api=async()=>{throw Error('读取失败');};await openSettingsModal('defaults');
  check(!prefsReady && settingsSaveEl.disabled && !prefsAlert.hidden,'读取失败禁止提交');
  api=mockSettings;prefsAlert.querySelector('button').click();await tick();
  change('set-max-steps','133');releaseOld({defaults:{max_steps:11}});await oldOpen;
  check(prefsReady && el('set-max-steps').value==='133','旧响应不能覆盖重试后的草稿');
  prefsById('prefs-cancel').click();prefsFilter.value='custom';prefsFind();
  check(prefsResults.querySelector('button') && !prefsResults.hidden,'非默认值筛选');prefsResults.hidden=true;
  let modelCalls=0,releaseModels;
  api=async url=>{modelCalls++;return new Promise(resolve=>{releaseModels=resolve;});};
  const visionRequest=loadImageToolModels('vision','demo','old');
  const imageRequest=loadImageToolModels('image_gen','demo','old');
  await loadImageToolModels('vision','','');
  releaseModels({models:['old']});await Promise.all([visionRequest,imageRequest]);
  check(modelCalls===1 && !itVisionModelEl.value && itImageModelEl.value==='old','共享模型请求并忽略过期结果');
  switchSettingsTab('tasks');api=async()=>{throw Error('模拟写入失败');};
  await autoTask('sample',{description:'保留输入'});
  check(prefsCount('tasks')===1 && taskStatusEl.querySelector('button'),'预设失败保留并可重试');
  api=async(url,body)=>({task_profiles:{sample:body}});taskStatusEl.querySelector('button').click();await tick();
  check(!prefsCount('tasks') && taskProfiles.sample.description==='保留输入','预设重试成功');
  closeSettingsModal();
  api = savedApi;
  visit('a');
  inputEl.value = '测试草稿';
  inputEl.setSelectionRange(1,2);
  inputEl.dispatchEvent(new KeyboardEvent('keydown',{key:'Enter',isComposing:true}));
  check(sent.length===0 && inputEl.value==='测试草稿','输入法');
  readImages([new File(['a'],'test.png',{type:'image/png'})]);
  visit('b');
  await tick();
  check(!inputEl.value && !uploads.length && !reading,'切换隔离');
  visit('a');
  check(inputEl.value==='测试草稿' && inputEl.selectionStart===1 && uploads.length===1,'恢复草稿和图片');
  previewsEl.querySelector('button').click();
  check(!uploads.length,'删除图片');
  for(let i=0;i<4;i++) {
    addToolDetail('参数','id'+i,'read_file',{});
    addToolResult(i===3?'error: failure':'成功','id'+i, 100);
  }
  check(logEl.querySelectorAll('.tool-group .tool-detail').length===3 && logEl.lastElementChild.open,'工具分组或失败显示');
  const oldApi = api;
  const oldDetails = [lastToolDetail, toolDetailIndex, liveOut];
  toolDetailIndex = new Map(); liveOut = {}; lastToolDetail = null;
  const longHistory = [];
  for (let i=0; i<1200; i++) {
    const name = i<600 ? 'read_file' : i<1000 ? 'multi_edit' : 'run_command';
    longHistory.push({role:'tool_call',name,arguments:'{}',call_id:'long'+i},
      {role:'tool_result',tool_call_id:'long'+i,text:'x'.repeat(2000)});
  }
  const replay = historyChunk(longHistory, false, null);
  check(!toolDetailIndex.size && replay.querySelectorAll('.tool-detail').length===1200, '长历史工具索引释放');
  check(!replay.querySelector('pre') && replay.querySelectorAll('.tool-group').length===30, '长历史延迟展开和分组');
  check(replay.querySelectorAll('[data-category="编辑"].tool-group').length===10, '按编辑类别分组');
  [lastToolDetail, toolDetailIndex, liveOut] = oldDetails;
  api = async url => {
    check(url.includes('part=summary'), '变化面板只读取汇总');
    return {summary:{task_state:{files:[{path:'<img>',version:'abc',status:'syntax_ok',command_exit:0}]},
      jobs:[{id:'job-9',state:'running',seconds:2}],activity:[{kind:'observed',path:'a',before:'a',after:'b'}]}};
  };
  openContextModal('a','activity'); await tick();
  check(contextViewEl.textContent.includes('语法通过') && contextViewEl.textContent.includes('job-9') &&
    contextViewEl.textContent.includes('observed') && !contextViewEl.querySelector('img'), '任务与变化面板');
  closeContextModal();
  api = async (_path, args) => ({patch:'--- a/f\n+++ b/f\n@@ -1 +1 @@\n-旧\n'+ '+<新>\n'.repeat(4000)});
  addToolDetail('参数','d1','edit_file',{});
  addToolResult('摘要','d1',5,null,'diff-test');
  const diff = logEl.querySelector('.patch-view');
  diff.parentNode.open = diff.open = true;
  await tick();
  check(diff.querySelector('.patch-add')?.textContent.includes('<新>') && diff.querySelector('.patch-del'), '完整补丁');
  check(diff.querySelectorAll('.patch-add').length===1 && diff.querySelector('summary').textContent.includes('+4000'), '大补丁节点合并');
  api = oldApi;
  beginStreamBubble();
  for (const text of ['第一段\n\n','```js\n','x=1;\n\n','x++;\n```\n\n','| 列 |\n|---|\n| 值 |']) {
    appendStreamDelta(text); flushStreamRender();
    const ref = document.createElement('div'); ref.innerHTML = renderMarkdown(streamText);
    check(streamBubble.innerHTML === ref.innerHTML, '分段解析不一致');
  }
  check(streamBubble._md.start > 6, '冻结已完成块');
  finishStreamBubble();
  setSessionStatus('后台状态','b');
  check(el('status').textContent !== '后台状态','状态串会话');
  const pane=sessionPanes.get('a');
  pane.busy=true; syncSessionControls();
  el('queue-send').click();
  el('queue-edit').click();
  check(inputEl.value==='测试草稿' && !pane.queued,'队列编辑');
  el('queue-send').click();
  visit('b'); visit('a');
  pane.busy=false; syncSessionControls(); finishQueuedTurn(pane,true);
  check(!sent.length && pane.queued.paused,'暂停');
  el('queue-cancel').click();
  pane.busy=true; syncSessionControls(); inputEl.value='下一条'; el('queue-send').click();
  for (const text of ['移除我','第三条','第四条']) { inputEl.value=text; el('queue-send').click(); }
  el('queue-index').value = '1'; el('queue-index').dispatchEvent(new Event('change'));
  el('queue-cancel').click();
  inputEl.value='不要发送'; uploads.push({name:'留在草稿'});
  pane.busy=false; syncSessionControls(); finishQueuedTurn(pane,true);
  await tick();
  check(sent.map(s=>s.message).join(',')==='下一条,第三条,第四条' && sent.every(s=>s.session==='a' && !s.images.length) && inputEl.value==='不要发送','实际排队请求体 '+JSON.stringify(sent));
  let complete;
  api = () => new Promise(resolve => { complete=resolve; });
  const compacting = compactContext(2);
  visit('b');
  complete({session:'a',messages:[],summary:'摘要'});
  await compacting;
  check(currentSession==='b' && logEl===sessionPanes.get('b').el && pane.statusNote.includes('已压缩'),'后台压缩');
  const makePage = end => ({page:{end,start:end-60,total:180,version:'0'}, messages:Array.from({length:60},(_,i)=>({role:'assistant',text:'历史消息'+(end-60+i),message_index:end-60+i}))});
  api = async (_,args) => makePage(args.before);
  const nativeObserver = window.IntersectionObserver;
  let visibility;
  window.IntersectionObserver = class {
    constructor(callback) { visibility = callback; }
    observe() {}
    disconnect() {}
  };
  const latest = makePage(180);
  renderHistory(latest.messages,true,null,latest.page);
  const more = logEl.querySelector('.history-more');
  more.click(); await tick(); more.click(); await tick();
  check(logEl.querySelectorAll('.history-page').length===3 && more.hidden, '历史游标');
  check(logEl.textContent.includes('历史消息179'), '最新页');
  const first = logEl.querySelector('.history-page');
  visibility([{target:first,isIntersecting:false}]);
  check(first.childElementCount===0 && first.offsetHeight>0,'卸载并保留占位高度');
  visibility([{target:first,isIntersecting:true}]);
  await tick();
  check(first.textContent.includes('历史消息0') && first.querySelectorAll('.msg').length===60,'回滚恢复');
  const staleVisibility = visibility;
  const slots = Array.from(logEl.querySelectorAll('.history-page'));
  const pending = [];
  api = async (_,args) => new Promise(resolve => pending.push({args,resolve}));
  const running = sessionPanes.get('b');
  running.controller = new AbortController();
  addUserMessage('当前问题', []);
  logEl._turnStart = logEl.lastElementChild;
  beginStreamBubble(); appendStreamDelta('正在回答'); flushStreamRender();
  const liveBubble = streamBubble;
  for (const slot of slots.slice(0,2)) {
    staleVisibility([{target:slot,isIntersecting:false}]);
    staleVisibility([{target:slot,isIntersecting:true}]);
  }
  check(pending.length===2 && pending.every(p=>p.args.live_tail), '并发回填标记');
  pending[1].resolve({page:{start:0,end:2,version:'new',reset:true},messages:[{role:'assistant',text:'新摘要'}]});
  await tick();
  pending[0].resolve(makePage(60)); await tick();
  appendStreamDelta('继续'); flushStreamRender();
  check(streamBubble===liveBubble && logEl.contains(liveBubble) && liveBubble.textContent.includes('正在回答继续'), '恢复不打断流');
  check(logEl.textContent.includes('新摘要') && logEl.textContent.includes('当前问题') && !logEl.textContent.includes('历史消息') && !logEl.textContent.includes('失败'), '忽略过期响应');
  finishStreamBubble(); running.controller=null;
  window.IntersectionObserver = nativeObserver;
  // 固定帧顺序：上次贴底的 scroll 事件在最后一大块 Markdown 写入后才送达。
  const nativeFrame = window.requestAnimationFrame, nativeCancel = window.cancelAnimationFrame;
  const frames = new Map(); let seq = 0;
  window.requestAnimationFrame = cb => { frames.set(++seq,cb); return seq; };
  window.cancelAnimationFrame = id => frames.delete(id);
  const paint = () => { for (const [id, cb] of [...frames]) { frames.delete(id); cb(); } };
  const gap = () => logEl.scrollHeight-logEl.clientHeight-logEl.scrollTop;
  const scrolled = () => logEl.dispatchEvent(new Event('scroll'));
  visit('scroll-race');
  const longText = '长回答 **正文**\n\n'.repeat(100);
  beginStreamBubble(); appendStreamDelta(longText); flushStreamRender(); paint();
  check(logEl.scrollTop>0 && gap()<=1,'长回复首帧未贴底 '+gap());
  finishStreamBubble(longText+'```text\n'+'最后一行\n'.repeat(80)+'```');
  check(gap()>80,'未构造收尾高度突增');
  scrolled(); paint();
  check(autoScroll && gap()<=1 && scrollBottomEl.hidden,'收尾滚动事件误判 '+gap());
  beginStreamBubble(); finishStreamBubble(longText);
  logEl.scrollTop-=300; scrolled(); const readingTop = logEl.scrollTop; paint();
  check(!autoScroll && logEl.scrollTop===readingTop && !scrollBottomEl.hidden,'上翻不应被拉回');
  scrollBottomEl.click(); scrolled();
  check(autoScroll && gap()<=1,'回到最新');
  scrollLog(); // 旧会话仍有一帧排队，不能阻塞新会话。
  visit('scroll-other');
  beginStreamBubble(); finishStreamBubble(longText); paint();
  check(gap()<=1 && logEl.scrollTop>0,'切换会话后未贴底');
  window.requestAnimationFrame=nativeFrame; window.cancelAnimationFrame=nativeCancel;
  setSidebarCollapsed(true,false);
  await new Promise(resolve => setTimeout(resolve, 250));
  check(document.documentElement.scrollWidth<=innerWidth+1 && sendEl.getBoundingClientRect().right<=innerWidth+1,'窄屏溢出');
  document.body.textContent='UI_OK';
})().catch(e=>document.body.textContent='UI_FAIL '+e.stack);
'''


def main():
    chrome = shutil.which('google-chrome') or shutil.which('chromium')
    if not chrome:
        print('SKIP: 未安装 Chrome')
        return
    src = (ROOT/'benben-agent.py').read_text()
    html = src.split('WEB_HTML = r"""', 1)[1].split('"""', 1)[0]
    html = html.replace('<head>', '<head><script>window.fetch=async()=>{throw Error("离线")};window.onerror=m=>document.title="UI_FAIL "+m;</script>', 1)
    start = html.index('\n(async () => {\n', html.index('async function send(explicitText)'))
    html = html[:start] + html[html.index('\n})();', start)+6:]
    prefix, script = html.rsplit('\n<script>\n', 1)
    script, suffix = script.split('\n</script>', 1)
    assert 'function restoreComposer(' in script and 'function switchToPane(' in script
    html = prefix + '\n<script>\n' + script + '\n</script><script src="check.js"></script>' + suffix
    with tempfile.TemporaryDirectory(dir=ROOT) as tmp:
        page = Path(tmp)/'ui.html'
        (Path(tmp)/'check.js').write_text(CHECK)
        page.write_text(html)
        for width in (1280, 390):
            result = subprocess.run([chrome, '--headless', '--disable-background-networking', '--no-first-run',
                                     '--user-data-dir='+tmp+'/profile', '--window-size=%s,850'%width,
                                     '--virtual-time-budget=3000', '--dump-dom', page.as_uri()],
                                    env=dict(PATH=os.environ['PATH'], HOME=tmp, TMPDIR=tmp, LANG='C.UTF-8'),
                                    capture_output=True, text=True, timeout=20)
            if result.returncode or not re.search(r'<body[^>]*>UI_OK</body>', result.stdout):
                raise AssertionError((result.returncode, re.findall(r'(?:<body[^>]*>|<title>)UI_FAIL[^<]{0,350}',result.stdout),result.stderr[-400:]))
            print(width, 'UI_OK')


if __name__ == '__main__':
    main()
