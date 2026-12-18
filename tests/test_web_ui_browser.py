"""离线 Chrome 验证内嵌 Web UI；使用临时用户目录和合成消息。"""
import os
from pathlib import Path
import threading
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
  const initialApi=api;
  {
    const c='C:\\',d='D:\\',sub=c+'项目',created=d+'新目录';
    const dir=path=>({name:path,path});
    const calls=[];
    api=async (url,b)=>{
      calls.push([url,b]);
      if(url==='/api/workspace/mkdir' && b.path===d && b.name==='新目录') return {path:created};
      if(url!=='/api/workspace/browse') throw Error(url);
      if(b.drives) return {drives:true,dirs:[dir(c),dir(d)]};
      if(b.path===sub) return {path:sub,parent:c};
      if(b.path===created) return {path:created,parent:d};
      if(b.path===d) return {path:d,parent_drives:true};
      if(b.path==='' || b.path===c) return {path:c,parent_drives:true,dirs:[dir(sub)]};
      throw Error(b.path);
    };
    el('workspace-new').click(); wsAddBrowseEl.click(); await tick();
    const enter=async i=>{
      const btn=wsBrowserListEl.children[i],r=btn.getBoundingClientRect();
      check(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2)===btn,'子目录按钮不可点击');
      btn.click();await tick();
    };
    await enter(0);check(wsAddPathEl.value===sub,'进入子目录');
    wsBrowserUpEl.click();await tick();check(wsAddPathEl.value===c,'返回盘根');
    wsBrowserUpEl.click();await tick();
    check(wsBrowserListEl.children.length===2 && wsFolderNew.disabled && wsBrowserPickEl.disabled && wsAddOkEl.disabled,'此电脑只可切换盘符');
    await enter(1);check(wsAddPathEl.value===d,'进入另一个盘');
    wsFolderNew.click();wsFolderName.value='新目录';wsFolderForm.requestSubmit();await tick();
    check(wsAddPathEl.value===created && wsAddNameEl.value==='新目录' && calls.length===7,'创建并进入新目录');
    wsBrowserPickEl.click();check(wsBrowserEl.hidden && wsAddPathEl.value===created,'选择目录回填');
    wsAddCancelEl.click();
  }
  const restored={session:'restored',messages:[],connection:'session',model:'B18-Standard-6.3',context:{tokens:333,window:8192},model_info:{context_window:8192},reasoning:{label:'high',supported:true}};
  const displayName=()=>el('ctx-meter').querySelector('.ctx-model')?.textContent;
  const selectedName=()=>parseSessionChoiceKey(sessionModelEl.value).model;
  api=async url=>url.startsWith('/api/models')?{current:'Qwen-35B',models:['Qwen-35B'],info:{context_window:4096}}:url.startsWith('/api/session/models')?{current:restored,models:[]}:restored;
  rememberSession('restored');
  {
    const oldFetch=window.fetch, oldApi=api;
    let channel,connect,attachUrl;
    const emit=event=>channel.enqueue(new TextEncoder().encode('data: '+JSON.stringify(event)+'\n\n'));
    window.fetch=url=>new Promise(resolve=>{
      attachUrl=url;
      connect=()=>resolve(new Response(new ReadableStream({start(c){channel=c;}}),{headers:{'Content-Type':'text/event-stream'}}));
    });
    const text='长回答内容\n\n'.repeat(60)+'刷新前正文';
    const snapshot={type:'turn_snapshot',cursor:'turn:3',events:[{type:'thinking_delta',text:'已有思考'},{type:'content_start'},{type:'content_delta',text}]};
    api=async (url,body)=>{
      if(url==='/api/open')return {...restored,messages:[{role:'user',text:'用户提问'}],running:'running',turn_snapshot:body.include_turn?snapshot:null};
      return oldApi(url);
    };
    await runStartupForTest();
    await new Promise(done=>requestAnimationFrame(()=>requestAnimationFrame(done)));
    check(logEl.textContent.includes('用户提问') && logEl.innerText.includes('刷新前正文'),'订阅未连上时不能仅停在用户输入');
    check(logEl.scrollTop>0 && atLogBottom(),'没有新输出时应显示回答末尾');
    check(streamBubble?.isConnected && streamText===text && streamThinkingBody?.textContent==='已有思考','启动收尾丢失已回放的正文或思考状态');
    check(attachUrl.includes('cursor=turn%3A3'),'订阅未携带回放游标');
    connect();await tick();
    emit({...snapshot,cursor:'turn:4',events:[...snapshot.events,{type:'content_delta',text:'补齐'}]});await tick();
    emit({type:'content_delta',text:'接续'});await tick();flushStreamRender();
    check(logEl.querySelectorAll('.msg.assistant').length===1 && streamText===text+'补齐接续' && streamBubble.textContent.includes('刷新前正文补齐接续'),'续流应在同一个气泡中');
    api=oldApi;emit({type:'done',ok:true});await tick();window.fetch=oldFetch;
  }
  check(activeSessionId()==='restored' && reasoningEl.value==='high','启动时恢复原会话与思考等级');
  rememberSession(null);
  check(displayName()===restored.model && selectedName()===restored.model && modelEl.value==='Qwen-35B','重启恢复模型不一致 '+displayName()+' / '+selectedName());
  const alternate={...restored,connection:'other',model:'Other',context:{tokens:28,window:2048},reasoning:{label:'low',supported:true}};
  let deliverRuntime,deliverPicker;
  api=url=>url.startsWith('/api/session/models')?new Promise(done=>{deliverPicker=done;}):url.includes('?')?Promise.resolve(restored):new Promise(done=>{deliverRuntime=done;});
  const oldRuntime=loadRuntimeSettings(),oldPicker=loadSessionPicker();
  visit('other');check(ctxMeterEl.hidden && !selectedName(),'切换时清除已过期的会话信息');
  applyRuntimeSettings(alternate);
  deliverRuntime(restored);deliverPicker({current:restored,models:[]});await Promise.all([oldRuntime,oldPicker]);
  check(displayName()==='Other' && selectedName()==='Other' && reasoningEl.value==='low','旧会话回包不覆盖新会话');
  const otherLabel=ctxMeterEl.textContent;
  dispatchStreamEvent({type:'usage_live',data:{tokens:999,window:8192}},'restored');
  check(ctxMeterEl.textContent===otherLabel,'后台用量不得污染当前会话');
  api=async ()=>restored;
  await applySessionModel(restored.connection,restored.model);
  check(displayName()===restored.model && selectedName()===restored.model && reasoningEl.value==='high','手动切换模型同步用量和思考等级');
  visit(null);await applySessionModel('other','Other');await loadSessionPicker();
  check(selectedName()==='Other' && ctxMeterEl.hidden,'未建会话预选不被默认模型替换');
  pendingModelChoice=null;
  api=initialApi;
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
  populateTaskProfiles({task_profiles:{sample:{read_only:true,tools:['read_file']}},task_tool_catalog:{available:['read_file','write_file','search'],readonly:['read_file','search'],defaults:['search']}});
  const picker=el('task-profile-detail').querySelector('details');picker.open=true;
  const toolInput=name=>picker.querySelector(`input[value="${name}"]`);
  check(toolInput('write_file').disabled && toolInput('read_file').checked,'只读工具过滤');
  toolInput('read_file').click();await tick();
  check(taskProfiles.sample.tools.length===0 && picker.querySelector('summary').textContent.includes('0 项'),'取消全部工具');
  toolInput('search').click();await tick();
  check(taskProfiles.sample.tools.join(',')==='search','勾选工具保存');
  taskToolCatalog.sets={'阅读':['search','read_file'],'无工具':[]};
  let creates=0, bodySent;
  api=async(url,body)=>{if(!url.endsWith('/save'))return {};creates++;bodySent=body;if(creates===1)throw Error('模拟失败');return {task_profiles:{...taskProfiles,[body.name]:body}};};
  taskProfileAddEl.click();await tick();
  const dlg=el('task-create'), formNew=dlg.querySelector('form'),fields=formNew.elements;
  check(dlg.open && dlg.querySelector('details').open && !creates,'打开可视化新建');
  check(dlg.scrollWidth<=dlg.clientWidth+1,'创建窗口无横向溢出');
  fields.key.value='sample';formNew.requestSubmit();check(!creates && dlg.querySelector('[role=alert]').textContent.includes('已存在'),'防止重名');
  fields.key.value='my-test';fields.template.value='sample';fields.template.dispatchEvent(new Event('change'));
  dlg.querySelector('.task-sets button').click();
  const findTool=dlg.querySelector('.task-tool-search');findTool.value='读取';findTool.dispatchEvent(new Event('input'));
  check(dlg.querySelector('input[value=read_file]').checked && dlg.querySelector('input[value=search]').parentElement.style.display==='none','工具包和用途搜索');
  dlg.querySelector('input[value=read_file]').click();formNew.requestSubmit();await tick();
  check(dlg.open && fields.key.value==='my-test' && creates===1,'失败保留创建内容');
  formNew.requestSubmit();await tick();
  check(creates===2 && bodySent.create_only && bodySent.tools.join(',')==='search' && taskSelectedProfile==='my-test','重试并选中新建预设');
  el('task-profile-detail').querySelector('.detail-actions button').click();await tick();
  check(el('task-create').querySelector('[name=key]').value==='my-test-copy','复制先预览');
  el('task-create').querySelector('footer button').click();await tick();check(creates===2,'取消不落盘');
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
  const example=(name,args,id,display={ok:true})=>{
    addToolDetail('参数',id,name,args);addToolResult('error: 文件原文',id,10,null,null,display);
  };
  example('todo',{changes:[{},{}]},'todo1');
  example('spawn_task',{profile:'review'},'agent1');
  example('http_request',{},'net1');
  check(!logEl.lastElementChild.classList.contains('tool-group'),'跨语义误合并');
  example('read_files',{paths:['a','b']},'query1');
  example('search',{},'query0');
  appendStreamThinking('中间思考');finishStreamThinking(5);endStreamThinking();
  const thought=logEl.lastElementChild, beforeThought=thought.previousElementSibling;
  example('search',{},'query2');example('get_changes',{},'query3');
  const q=logEl.lastElementChild;
  check(thought.parentNode===logEl && thought.previousElementSibling===beforeThought && thought.nextElementSibling===q,'折叠的思考被工具组吞入');
  check(beforeThought.firstElementChild.textContent.includes('读取 2 个文件 · 搜索 1 次') && q.querySelectorAll('.tool-detail').length===2,'思考两侧分别统计');
  thought.firstElementChild.click();
  check(thought.open && !beforeThought.open && !q.open && thought.lastElementChild.getBoundingClientRect().height>0,'思考不能独立展开');
  q.firstElementChild.click();thought.firstElementChild.click();
  check(!thought.open && q.open && !beforeThought.open,'折叠思考影响工具组');
  q.firstElementChild.click();
  example('edit_file',{},'edit1',{ok:true,stats:[['a.py',2,1]]});
  example('multi_edit',{},'edit2',{ok:true,stats:[['a.py',1,1],['b.py',5,0]]});
  check(logEl.lastElementChild.firstElementChild.textContent.includes('2 个文件 · +8 -2 · a.py、b.py'),'编辑去重与行数');
  for(let i=0;i<5;i++)addToolDetail('参数','unordered'+i,'diagnostics',{});
  for(const i of [0,1,3,4,2])addToolResult('OK','unordered'+i,1,null,null,{ok:true,state:'checked'});
  check(logEl.lastElementChild.querySelectorAll('.tool-detail').length===5,'乱序合并');
  addToolDetail('参数','failed','diagnostics',{});addToolResult('OK','failed',1,null,null,{ok:false});
  check(logEl.lastElementChild.open&&logEl.lastElementChild.dataset.state==='error','结构化失败优先');
  const oldDetails = [lastToolDetail, toolDetailIndex, liveOut];
  toolDetailIndex = new Map(); liveOut = {}; lastToolDetail = null;
  const longHistory = [];
  for (let i=0; i<1200; i++) {
    const name = i<600 ? 'read_file' : i<1000 ? 'multi_edit' : 'run_command';
    longHistory.push({role:'tool_call',name,arguments:'{}',call_id:'long'+i},
      {role:'tool_result',tool_call_id:'long'+i,text:'x'.repeat(2000)});
  }
  const mixed=historyChunk([ ...longHistory.slice(0,4), {role:'thinking',text:'历史思考'}, ...longHistory.slice(4,8) ],false,null);
  check(mixed.children.length===3 && mixed.children[1].matches('.thinking-block') && mixed.querySelectorAll('.tool-group').length===2,'历史回放思考与工具组未分开');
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
  const checkInlineTime = (bubble,label) => {
    const time=bubble.querySelector('.msg-time');
    check(time && time.title && time.dateTime,'缺少消息时间 '+label);
    const range=document.createRange();range.selectNodeContents(time.previousSibling);
    const rects=range.getClientRects(), last=rects[rects.length-1], stamp=time.getBoundingClientRect();
    check(stamp.left>last.right && stamp.top<last.bottom && stamp.bottom>last.top,'时间单独占行 '+label);
  };
  beginStreamBubble();appendStreamDelta('第一段\n\n回复完成');flushStreamRender();finishStreamBubble();
  checkInlineTime(logEl.lastElementChild,'流式回复');
  addMarkdown('- 第一项\n- 第二项');checkInlineTime(logEl.lastElementChild,'列表');
  addUserMessage('问题\n第二行',[]);checkInlineTime(logEl.lastElementChild,'用户多行');
  addMarkdown('```js\nx++\n```');
  check(logEl.lastElementChild.querySelector('code').textContent==='x++' && logEl.lastElementChild.querySelector(':scope > time'),'时间混入代码');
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
  const priorFetch=window.fetch, priorRows=sessionRows;
  sessionRows=[{uuid:'a',pinned:true},{uuid:'b',pinned:true}];
  const dot=()=>sessionsEl.querySelector('.session-row .running-dot');
  let channel;
  window.fetch=async(path,opts)=>{
    if(path!=='/api/chat/stream' && !path.startsWith('/api/chat/attach?'))return priorFetch(path,opts);
    return new Response(new ReadableStream({start(c){channel=c;}}),{headers:{'Content-Type':'text/event-stream'}});
  };
  const emit=event=>channel.enqueue(new TextEncoder().encode('data: '+JSON.stringify(event)+'\n\n'));
  {
    const originalApi=api, failures=[];
    const verify=(ok,label)=>{if(!ok) failures.push(label);};
    let resolve;
    const hold=()=>new Promise(done=>{resolve=done;});
    const b=sessionPanes.get('b');
    api=hold;
    pane.busy=true;pane.controller=new AbortController();syncSessionControls();
    const stopping=stopEl.onclick();
    b.controller=new AbortController();b.busy=true;visit('b');
    resolve({stopping:true});await stopping;
    verify(!b.controller.signal.aborted && b.busy && pane.controller.signal.aborted,'停止 A 的响应中断 B');
    pane.controller=null;
    b.controller=null;b.busy=false;visit('a');
    pane.busy=true;markPaneWaiting(true,'a');showApproval({id:'one'});
    const answering=respondApproval(true);
    visit('b');markPaneWaiting(true,'b');showApproval({id:'two'});
    resolve({});await answering;
    verify(currentApprovalId==='two' && b.waiting && !pane.waiting && !pane.approval,'审批 A 的回包清掉 B 的弹窗');
    for(const item of [pane,b]) {item.busy=false;item.waiting=false;closeApprovalModal(item.key);}
    syncSessionControls();setSessionStatus('前台状态');
    inStreamPane(pane,()=>dispatchStreamEvent({type:'goal_completed',data:{}},'a'));
    verify(statusEl.textContent==='前台状态','后台 Goal 覆盖前台状态');
    visit('a');
    const stale=reconcileBusy('a');
    const active=send('新回合');await tick();
    resolve({busy:false});await stale;
    verify(pane.busy && sendEl.disabled,'旧状态请求解除新回合的发送锁');
    emit({type:'done',session:'a',ok:true});await active;
    const opening=openSession('a');
    const writing=send('早于历史回包');await tick();
    emit({type:'content_delta',text:'正在输出的正文'});await tick();
    resolve({session:'a',messages:[{role:'assistant',text:'旧历史'}],running:'idle'});await opening;
    verify(pane.busy && logEl.textContent.includes('正在输出的正文'),'旧历史覆盖新回合');
    emit({type:'done',session:'a',ok:true});await writing;
    const lateOpen=openSession('a');
    const fastTurn=send('先完成的新回合');await tick();
    emit({type:'content_delta',text:'已完成的正文'});emit({type:'done',session:'a',ok:true});await fastTurn;
    resolve({session:'a',messages:[],running:'idle'});await lateOpen;
    verify(logEl.textContent.includes('已完成的正文'),'旧历史覆盖已完成的新回合');
    const earlyOpen=openSession('b');const resolveOld=resolve;
    const fresh=newSession('');resolve({session:'fresh'});await fresh;
    resolveOld({session:'b',messages:[],running:'idle'});await earlyOpen;
    verify(currentSession==='fresh' && curPaneKey==='fresh','旧打开请求抢回新会话');
    visit(null);let creates=0;
    api=()=>{creates++;return hold();};
    const preparing=send('首发');send('重复首发');
    visit('b');resolve({session:'orphan'});await tick();
    verify(creates===1 && currentSession==='b' && !sessionPanes.has('orphan'),'首发双击或延迟建会话抢焦点');
    await preparing;
    visit('a');
    const fetchChat=window.fetch, imageRequests=[];
    window.fetch=async url=>{imageRequests.push(url);return new Response('离线',{status:404});};
    inStreamPane(b,()=>renderHistory([{role:'user',text:'带图',images:[{id:'1:0'}]},{role:'assistant',text:'生成图',images:[{id:'2:0'}]}]));
    visit('b');b.el.querySelector('button.lazy-image').click();visit('a');await tick();
    verify(imageRequests.length===2 && imageRequests.every(url=>url.includes('session=b')),'历史或后台图片请求会话不正确');
    let streams=0,attaches=0;
    window.fetch=(url,opts)=>{if(url==='/api/chat/stream') streams++;else if(url.startsWith('/api/chat/attach?')) attaches++;return fetchChat(url,opts);};
    const broken=send('重连测试');await tick();
    emit({type:'content_delta',text:'断线前'});await tick();
    api=async()=>({session:'a',running:'running',messages:[{role:'user',text:'重连测试'}],turn_snapshot:{cursor:'new:1',events:[{type:'content_delta',text:'断线前'}]}});
    channel.close();await broken;await tick();
    verify(pane.busy && pane.attached && streams===1 && attaches===1 && streamText==='断线前','主流断线未恢复或重发了消息');
    emit({type:'content_delta',text:'继续'});await tick();flushStreamRender();
    verify(streamText==='断线前继续' && logEl.querySelectorAll('.msg.assistant').length===1,'断线恢复正文重复或丢失');
    api=async()=>({running:'idle',messages:[{role:'assistant',text:'最终历史'}]});
    emit({type:'done',session:'a',ok:true});await tick();
    verify(!pane.busy && !pane.attached && !sendEl.disabled && logEl.textContent.includes('最终历史'),'重连完成状态');
    // 两条真实 ReadableStream 交错送达，不能共用气泡、计时器或命令预览。
    const firstRun=send('并行 A');await tick();const aStream=channel;
    emit({type:'thinking_delta',text:'思考 A',data:{thinking_active:true}});await tick();
    visit('b');verify(pane.streamThinkingTimer===null,'隐藏会话保留前台思考计时器');
    const secondRun=send('并行 B');await tick();const bStream=channel;
    emit({type:'content_delta',text:'正文 B'});await tick();
    channel=aStream;
    emit({type:'thinking_delta',text:' 继续'});
    emit({type:'tool',text:'运行命令',data:{call_id:'cmd',name:'run_command'}});
    for(const text of ['半','行\r','\n下一','行'])emit({type:'command_output',text});
    emit({type:'content_delta',text:'正文 A'});await tick();
    verify(pane.el.querySelector('.tool-live')?.textContent==='半行\n下一行','命令按分片错误换行');
    verify(streamText==='正文 B' && !logEl.textContent.includes('正文 A'),'后台正文串入前台');
    visit('a');verify(streamText==='正文 A' && logEl.textContent.includes('思考 A 继续'),'切回时缺少后台输出');
    channel=bStream;emit({type:'done',session:'b',ok:true});await secondRun;
    verify(!b.busy && pane.busy && sendEl.disabled && !stopEl.hidden,'B 结束解锁 A');
    channel=aStream;emit({type:'done',session:'a',ok:true});await firstRun;
    visit('b');visit('a');
    window.fetch=fetchChat;api=originalApi;
    check(!failures.length,failures.join('；'));
  }
  const background=send('后台任务');await tick();
  visit('b');check(dot()?.dataset.state==='running','切走后运行标记缺失');
  showApproval({id:'front'});
  emit({type:'done',session:'a',ok:true});await tick();
  check(dot()?.dataset.state==='unread' && !pane.busy,'收到 done 后仍等待流关闭才更新后台圆点');
  check(currentApprovalId==='front' && curPaneKey==='b' && !sendEl.disabled,'后台结束影响前台会话');
  await background;closeApprovalModal();visit('a');
  check(!dot(),'切回后仍显示未读');
  pane.busy=true;syncSessionControls();const attached=attachToTurn('a');await tick();visit('b');
  emit({type:'approval',text:JSON.stringify({id:'back'})});await tick();
  check(dot()?.dataset.state==='waiting' && !sessionPanes.get('b').busy && !currentApprovalId,'后台审批状态串到前台');
  emit({type:'approval_closed',text:'expired'});await tick();
  check(pane.waiting && pane.approval.id==='back','过期审批事件影响新审批');
  emit({type:'approval_closed',text:'back'});await tick();
  check(!pane.waiting && !pane.approval && pane.busy,'其他页面处理审批后未恢复运行状态');
  emit({type:'error',text:'模拟失败'});emit({type:'done',ok:false});await attached;
  check(dot()?.dataset.state==='error' && !sessionRows[1].dotError && !pane.waiting,'后台失败圆点定位');
  visit('a');window.fetch=priorFetch;sessionRows=priorRows;renderSessionRows();
  let complete;
  api = () => new Promise(resolve => { complete=resolve; });
  const compacting = compactContext(2);
  visit('b');
  latencyState={request_ms:234};
  complete({session:'a',messages:[],summary:'摘要'});
  await compacting;
  check(latencyState.request_ms===234,'后台历史重绘清空前台计时');
  check(currentSession==='b' && logEl===sessionPanes.get('b').el && pane.statusNote.includes('已压缩'),'后台压缩');
  const makePage = end => {
    const length=150, start=end-length;
    return {page:{end,start,total:450,version:'0'}, messages:Array.from({length},(_,i)=>({role:i===0?'user':'assistant',text:'历史消息'+(start+i),message_index:start+i}))};
  };
  function checkSides(parent,label){
    const user=parent.querySelector(':scope > .msg.user'), model=parent.querySelector(':scope > .msg.assistant');
    check(getComputedStyle(user).maxWidth===(innerWidth<=760?'98%':'92%') && getComputedStyle(model).maxWidth===(innerWidth<=760?'98%':'95%'),label+' 气泡最大宽度');
    const u=user.getBoundingClientRect(), m=model.getBoundingClientRect(), box=parent.getBoundingClientRect();
    const composerLeft=inputEl.closest('.composer-box').getBoundingClientRect().left;
    const track=parent.classList.contains('session-log')?parent:parent.closest('.session-log');
    const right=box.left+parent.clientWidth-parseFloat(getComputedStyle(parent).paddingRight);
    check(Math.abs(u.right-right)<1 && u.left>box.left+5 && u.width<parent.clientWidth/2,label+' 用户气泡未靠右 '+[u.left,u.right,right]);
    check(Math.abs(m.left-composerLeft)<1 && m.width<parent.clientWidth/2,label+' 模型气泡左缘未对齐输入框 '+[m.left,composerLeft,box.left,parseFloat(getComputedStyle(track).paddingLeft)]);
    check(Math.abs(m.left-track.getBoundingClientRect().left-4)<1 && parseFloat(getComputedStyle(track).paddingLeft)===4,label+' 消息区左边距未对齐输入框');
  }
  // 真实观察器触发预加载，响应到达前用户继续上翻。测屏幕位置而非 scrollTop。
  const initialPage = makePage(450);
  let respondEarlier;
  api = (_,args) => new Promise(resolve => { respondEarlier=()=>resolve(makePage(args.before)); });
  renderHistory(initialPage.messages,true,null,initialPage.page);
  await tick();
  logEl.scrollTop=420;
  for(let i=0;i<10 && !respondEarlier;i++) await tick();
  check(respondEarlier && !autoScroll,'上翻未触发历史预加载');
  logEl.scrollTop=190;
  await tick();
  const screenY=node=>node.getBoundingClientRect().top-logEl.getBoundingClientRect().top;
  const readingMsg=Array.from(logEl.querySelectorAll('.history-page > .msg')).find(node=>screenY(node)>=0);
  const beforeY=screenY(readingMsg);
  respondEarlier();await tick();await tick();
  check(logEl.querySelectorAll('.history-page').length===2 && Math.abs(screenY(readingMsg)-beforeY)<=1 && !autoScroll,'上翻加载后消息跳动 '+[beforeY,screenY(readingMsg)]);
  api = async (_,args) => makePage(args.before);
  const nativeObserver = window.IntersectionObserver;
  let visibility;
  window.IntersectionObserver = class {
    constructor(callback) { visibility = callback; }
    observe() {}
    disconnect() {}
  };
  const latest = makePage(450);
  renderHistory(latest.messages,true,null,latest.page);
  const more = logEl.querySelector('.history-more');
  // 禁用原生锚定，覆盖末页隐藏按钮及离屏页重新排版后高度变化。
  logEl.style.overflowAnchor='none';
  logEl.scrollTop=260;await tick();
  const lastPage=logEl.querySelector('.history-page');
  const pageY=screenY(lastPage);
  more.click();await tick();
  check(Math.abs(screenY(lastPage)-pageY)<=1,'加载上一页后位置偏移 '+[pageY,screenY(lastPage)]);
  const middlePage=logEl.querySelector('.history-page');
  const middleY=screenY(middlePage);
  more.click();await tick();
  check(Math.abs(screenY(middlePage)-middleY)<=1,'加载最后一页后位置偏移 '+[middleY,screenY(middlePage)]);
  check(logEl.querySelectorAll('.history-page').length===3 && more.hidden, '历史游标');
  check(logEl.textContent.includes('历史消息449'), '最新页');
  visibility([{target:lastPage,isIntersecting:false}]);
  visibility([{target:lastPage,isIntersecting:true}]);await tick();
  check(lastPage.querySelectorAll('.msg').length===150 && lastPage.textContent.includes('历史消息300'),'首屏回填缺少消息');
  const first = logEl.querySelector('.history-page');
  checkSides(first,'历史分页');
  visibility([{target:first,isIntersecting:false}]);
  check(first.childElementCount===0 && first.offsetHeight>0,'卸载并保留占位高度');
  first.style.height=(first.offsetHeight+350)+'px';
  const restoreY=screenY(lastPage);
  visibility([{target:first,isIntersecting:true}]);
  await tick();
  check(Math.abs(screenY(lastPage)-restoreY)<=1,'回填上方历史页改变阅读位置 '+[restoreY,screenY(lastPage)]);
  logEl.style.overflowAnchor='';
  check(first.textContent.includes('历史消息0') && first.querySelectorAll('.msg').length===150,'回滚恢复');
  checkSides(first,'回滚恢复');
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
  pending[0].resolve(makePage(150)); await tick();
  appendStreamDelta('继续'); flushStreamRender();
  check(streamBubble===liveBubble && logEl.contains(liveBubble) && liveBubble.textContent.includes('正在回答继续'), '恢复不打断流');
  check(logEl.textContent.includes('新摘要') && logEl.textContent.includes('当前问题') && !logEl.textContent.includes('历史消息') && !logEl.textContent.includes('失败'), '忽略过期响应');
  await tick();
  checkSides(logEl,'实时消息');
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
  // ResizeObserver 在真实布局阶段交付，虚拟时间的 setTimeout 不能代替绘制帧。
  const settle = () => new Promise(resolve => nativeFrame(() => nativeFrame(() => nativeFrame(resolve))));
  await settle();
  const late = document.createElement('div');
  late.style.height='380px';
  logEl.lastElementChild.appendChild(late);
  await settle();
  check(autoScroll && gap()<=1,'收尾后气泡二次增高未跟随 '+gap());
  logEl.style.flex='0 0 140px';
  await settle();
  check(autoScroll && gap()<=1,'可视区变矮未贴底 '+gap());
  logEl.scrollTop-=240; scrolled();
  const stoppedAt=logEl.scrollTop;
  late.style.height='620px';
  await settle();
  check(!autoScroll && logEl.scrollTop===stoppedAt,'上翻后异步排版抢滚动');
  scrollBottomEl.click(); scrolled();
  logEl.style.flex='';
  setSidebarCollapsed(true,false);
  await new Promise(resolve => setTimeout(resolve, 250));
  check(document.documentElement.scrollWidth<=innerWidth+1 && sendEl.getBoundingClientRect().right<=innerWidth+1,'窄屏溢出');
  const fixture={session:'abcd5678',todo:{version:3,items:[{id:'t28',status:'in_progress',title:'<img src=x>排版'}]},
    run:{turn:'r1',seq:4,live:true,start:Date.now()/1000,last:Date.now()/1000,agents:[{id:'a1',batch:'b1',task:'检查',status:'running',steps:3}],timeline:[],files:[{path:'app.py',current:'changed'}]},
    plan:{id:'p',status:'submitted',steps:[{id:'s',title:'确认步骤'}]},goal:null};
  fixture.todo.items.push(...['completed','blocked','pending','cancelled'].map((status,i)=>({id:'t'+(i+2),status,title:'状态示例'})));
  fixture.todo.history=[{id:'t18',batch:2,status:'completed',title:'另一批'},{id:'t9',batch:1,status:'completed',title:'已归档测试',files:[{path:'test.py',status:'syntax_ok'}]}];
  fixture.run.agents.push({id:'a2',batch:'b1',task:'失败样例',status:'failed',end:1,steps:2});
  fixture.run.agents[0].trace=[
    {kind:'thinking',step:1,at:1,text:'先确认文件内容'},
    {kind:'tool',id:'c1',step:1,name:'read_file',args:'{\n  "path": "app.py"\n}',status:'running',start:1},
  ];
  fixture.run.agents[1].trace=[
    {kind:'tool',id:'c2',step:2,name:'run_command',args:'{"command":"false"}',result:'error: exit code: 1',status:'error',duration_ms:120,start:1},
  ];
  fixture.run.checks=[{name:'run_command',state:'exited',code:1},{name:'run_command',state:'exited',code:0}];
  fixture.agents_history=[
    {id:'aold1',run:'r0',batch:'b0',task:'旧批次任务',status:'completed',end:1,steps:1,usage:{total_tokens:5},trace:[{kind:'tool',id:'c0',step:1,name:'read_file',args:'{"path":"old.py"}',result:'旧内容',status:'ok',duration_ms:10,start:1}]},
    {id:'aold2',run:'r1',batch:'b1',task:'旧批次二',status:'failed',end:1,steps:1,usage:{},trace:[]}
  ];
  const mutations=[];
  api=async(path,args)=>{
    if(path!=='/api/tasks') throw Error(path);
    if(args.action==='pause'){ mutations.push(args); fixture.run.paused=true; }
    if(args.action==='todo'){
      mutations.push(args);
      if(args.value?.[0]?.delete_history){const ids=new Set(args.value[0].delete_history);fixture.todo.history=fixture.todo.history.filter(r=>!ids.has(r.id));}
      else if(!args.value?.[0]?.clear) Object.assign(fixture.todo.items[0],args.value[0]);
      fixture.todo.version++;
    }
    if(args.action==='agents_history'){
      mutations.push(args);
      if(args.value?.delete){const ids=new Set(args.value.delete);fixture.agents_history=fixture.agents_history.filter(a=>!ids.has(a.id));}
      else if(args.value?.clear==='confirm') fixture.agents_history=[];
    }
    const copy=JSON.parse(JSON.stringify(fixture));
    if(!args.history){copy.todo.archived=copy.todo.history.length;delete copy.todo.history;}
    copy.run.agents_archived=fixture.agents_history.length;
    if(args.agents_history || args.action==='agents_history') copy.agents_history=fixture.agents_history;
    else delete copy.agents_history;
    return copy;
  };
  visit('abcd5678');await tick();
  if(!tcPanel.hidden)tc('open').click();
  {
  const toggle=tc('open');
  tc('open').textContent='任务中心 · '+'超长任务名称'.repeat(30);
  renderContextMeter({window:128000,tokens:32000,percent:25,input:28000,cached:24000,hit:86,reasoning_level:'high'});
  const bar=tc('bar').getBoundingClientRect(),meter=ctxMeterEl.getBoundingClientRect(),btn=toggle.getBoundingClientRect();
  const inputBox=inputEl.closest('.composer-box').getBoundingClientRect();
  check(Math.abs(btn.left-inputBox.left)<1 && Math.abs(meter.right-inputBox.right)<1,'任务中心和用量未对齐输入框两侧');
  check(!ctxMeterEl.hidden && Math.abs(bar.right-meter.right)<1 && btn.right<meter.left && Math.abs(btn.top+btn.height/2-meter.top-meter.height/2)<1,'用量未与任务中心同行靠右');
  toggle.click();await tick();check(!tcPanel.hidden && toggle.getAttribute('aria-expanded')==='true','按钮未展开');
  toggle.click();await tick();check(tcPanel.hidden && toggle.getAttribute('aria-expanded')==='false','再次点击未收起');
  toggle.click();await tick();
  }
  check(!tcPanel.hidden && tc('items').textContent.includes('排版')&&!tc('items').querySelector('img'),'任务清单缺失或未转义');
  check(tc('plan').textContent.includes('确认步骤'),'计划未迁移');
  tcData.run.live=false;
  tcData.run.budget={elapsed:200,max_seconds:0,tool_calls:3,max_tool_calls:1000,model_calls:2,max_model_calls:0};
  tcRender();
  check(tc('live').textContent.startsWith('200s/∞ · 模型调用 '),'预算行应标注模型调用 '+tc('live').textContent);
  tcData.run.budget={...tcData.run.budget,max_seconds:1000};
  tcRender();
  check(tc('live').textContent.startsWith('200s/1000s ·'),'有上限的耗时显示 '+tc('live').textContent);
  tcHistory(tcData.run,'abcd5678');
  check(tc('history').textContent.includes('本轮耗时 200s/1000s'),'运行页耗时应带上限 '+tc('history').textContent.slice(0,200));
  fixture.run.live=true;
  delete fixture.run.budget;
  tcRender();
  tc('tabs').children[0].click();await tick();
  const todoNumber=id=>tc('items').querySelector(`[data-id="${id}"] > summary`).lastChild.textContent.split(' · ')[0];
  check(todoNumber('t28')==='1' && todoNumber('t2')==='2' && todoNumber('t3')==='3','当前批次序号未重置或状态分区重复编号');
  const originalTheme=document.documentElement.dataset.theme;
  for(const theme of ['light','dark']) {
    document.documentElement.dataset.theme=theme;
    await new Promise(r=>setTimeout(r,250));
    const badges=[...tc('items').querySelectorAll('.tc-badge')];
    check(badges.map(b=>b.dataset.tone).join(',')==='active,ok,warn,neutral,off','待办原序及状态映射');
    const list=tc('items').querySelector('progress').parentElement;
    check([...list.querySelectorAll(':scope > details[data-id]')].map(d=>d.dataset.id).join(',')==='t28,t2,t3,t4,cancelled' && list.querySelector('[data-id="t2"] > summary').getClientRects().length,'已完成项未在原位显示');
    check(list.querySelector('progress').max===4 && list.querySelector('progress').value===1 && !list.querySelector('[data-id="cancelled"]').open,'取消项折叠并排除在进度外');
    check(new Set(badges.slice(0,4).map(b=>getComputedStyle(b).color)).size===4,'主题状态色未区分 '+theme);
    check(tc('plan').querySelector('.plan-status').dataset.tone==='warn','待批准提示色');
  }
  if(originalTheme) document.documentElement.dataset.theme=originalTheme;else delete document.documentElement.dataset.theme;
  tc('controls').querySelector('button').click();await tick();
  check(mutations[0].turn==='r1' && tc('controls').textContent.includes('恢复'),'暂停请求未绑定回合');
  const priority=[...tc('items').querySelectorAll('button')].find(b=>b.textContent.includes('优先级'));
  priority.click();await tick();check(mutations[1].version===3&&fixture.todo.items[0].priority==='high','增量编辑');
  check(!tc('items').textContent.includes('test.py'),'历史按需加载');
  tc('items').querySelector('[data-id="history"]').open=true;
  await new Promise(r=>setTimeout(r,80));
  check(tc('items').textContent.includes('test.py'),'展开历史读取证据');
  await tcSlash('todo','history');await tick();
  const hist=tc('items').querySelector('[data-id="history"]');
  check(hist.open&&hist.textContent.includes('test.py'),'历史证据');
  check(todoNumber('t9')==='1' && todoNumber('t18')==='1' && mutations[1].value[0].id==='t28','各历史批次独立编号及当前操作定位');
  hist.querySelector('[data-id="t9"] button').click();await tick();
  check(mutations[2].value[0].restore&&mutations[2].value[0].id==='t9','恢复历史任务');
  const originalConfirm=askConfirm;
  askConfirm=async()=>false;await tcSlash('todo','clear');check(mutations.length===3,'取消清理');
  askConfirm=async()=>true;await tcSlash('todo','clear');check(mutations[3].value[0].clear==='confirm','确认清理');
  askConfirm=originalConfirm;
  await tcSlash('todo','archive');check(mutations[4].value[0].archive,'手动归档');
  {
    const beforeTodo=tc('items').querySelector('[data-id="history"]');
    check(!!beforeTodo,'历史任务折叠缺失');
    beforeTodo.open=true;
    await new Promise(r=>setTimeout(r,80));
    const histFold=tc('items').querySelector('[data-id="history"]');
    const todoPick=()=>[...tc('items').querySelectorAll('[data-id="history"] input[data-batch]')];
    const todoBtn=(label)=>[...tc('items').querySelectorAll('[data-id="history"] button')].find(b=>b.textContent.includes(label));
    const picks=todoPick();
    check(picks.length===2 && picks.every(b=>b.dataset.batch && b.closest('details').dataset.id.startsWith('batch')),'历史任务应按批次提供选择框');
    check(!tc('items').querySelector('[data-id="history"] [data-id="batch1"] input[data-select]'),'历史任务不应有逐项复选框');
    const batchFold=()=>todoPick().find(b=>b.dataset.batch==='1').closest('details');
    check(picks.every(b=>b.getBoundingClientRect().width>0) && !batchFold().open,'历史任务批次复选框应在折叠标题行可见');
    todoPick().find(b=>b.dataset.batch==='1').click();await tick();
    check(todoPick().find(b=>b.dataset.batch==='1').checked && !batchFold().open,'历史任务单击批次复选框误展开或未选中');
    check(todoBtn('删除所选') && !todoBtn('删除所选').disabled && todoBtn('删除所选').textContent.includes('(1 批)'),'历史任务批次选择计数 '+todoBtn('删除所选')?.textContent);
    todoBtn('全选').click();await tick();
    check(todoBtn('取消全选') && todoPick().every(b=>b.checked) && todoBtn('删除所选').textContent.includes('(2 批)'),'历史任务按批次全选');
    todoBtn('取消全选').click();await tick();
    check(todoPick().every(b=>!b.checked) && todoBtn('全选') && todoBtn('删除所选').disabled,'历史任务取消全选');
    todoPick().find(b=>b.dataset.batch==='1').click();await tick();
    askConfirm=async()=>false; todoBtn('删除所选').click(); await tick();
    check(mutations.filter(m=>m.action==='todo'&&m.value?.[0]?.delete_history).length===0,'取消批量删除历史任务');
    askConfirm=async()=>true; todoBtn('删除所选').click(); await tick();
    const delTodo=mutations.find(m=>m.action==='todo'&&m.value?.[0]?.delete_history);
    check(delTodo && delTodo.value[0].delete_history.length===1 && delTodo.value[0].delete_history[0]==='t9','历史任务按批次删除请求');
    check(fixture.todo.history.length===1 && fixture.todo.history[0].id==='t18','历史任务只删除所选批次');
    askConfirm=originalConfirm;
  }
  tc('tabs').children[1].click();await tick();check(tc('agents').textContent.includes('停止'),'代理详情');
  check(tc('agents').querySelector('[data-id="a2"] .tc-badge').dataset.tone==='fail','失败代理');
  const traceFolds=()=>[...tc('agents').querySelectorAll('.tc-trace details')];
  check(traceFolds().length===3 && traceFolds().every(n=>!n.open && !n.closest('[data-id]').open),'子代理工具和思考应全部默认折叠');
  const toolFold=traceFolds().find(n=>n.dataset.fold.startsWith('u:a1:'));
  check(toolFold.querySelector('summary').textContent.includes('read_file') && toolFold.querySelector('.tc-trace-args').textContent.includes('app.py') && !toolFold.querySelector('.tc-trace-result'),'运行中工具只显示参数');
  const failFold=traceFolds().find(n=>n.dataset.fold.startsWith('u:a2:'));
  check(failFold.dataset.tone==='fail' && failFold.querySelector('.tc-trace-result').textContent.includes('exit code: 1'),'工具失败结果和状态缺失');
  const thinkFold=traceFolds().find(n=>n.dataset.fold.startsWith('t:a1:'));
  check(thinkFold.querySelector('summary').textContent.includes('思考') && thinkFold.querySelector('.tc-trace-text').textContent.includes('先确认文件内容'),'思考内容缺失');
  toolFold.open=thinkFold.open=true;tcRender();
  const kept=traceFolds();
  check(kept.find(n=>n.dataset.fold===toolFold.dataset.fold)?.open && kept.find(n=>n.dataset.fold===thinkFold.dataset.fold)?.open,'重绘后丢失已展开状态');
  tc('tabs').children[2].click();await tick();check(tc('files').textContent.includes('验证已过期'),'验证状态');
  check([...tc('files').querySelectorAll('.tc-badge')].map(b=>b.dataset.tone).join(',')==='warn,fail,ok','过期、失败、正常退出颜色');
  tc('tabs').children[3].click();await tick();
  const event={turn:'r1',seq:5,start:fixture.run.start,live:true,phase:'request',entry:{kind:'request',at:Date.now()/1000,detail:'首字等待'}};
  tcEvent('abcd5678',event);tcEvent('abcd5678',event);tcEvent('abcd9999',{...event,seq:6});
  await new Promise(r=>setTimeout(r,125));
  check(tcData.run.timeline.length===1&&tc('history').textContent.includes('首字等待'),'事件去重与会话隔离');
  const liveTrace={kind:'tool',id:'c9',step:2,name:'search',args:'{"pattern":"needle"}',result:'3 hits',status:'ok',duration_ms:60,start:2};
  fixture.run.agents[0].trace.push(liveTrace);
  tcEvent('abcd5678',{turn:'r1',seq:6,start:fixture.run.start,live:true,phase:'tool_result',entry:{kind:'tool_result',at:Date.now()/1000,detail:'[search] 完成',agent:'a1'},agent:{...fixture.run.agents[0]}});
  await tick();tc('tabs').children[1].click();await tick();
  const liveFold=traceFolds().find(n=>n.dataset.fold.startsWith('u:a1:c9:'));
  check(liveFold && !liveFold.open && liveFold.querySelector('.tc-trace-result').textContent==='3 hits' && liveFold.querySelector('.tc-trace-args').textContent.includes('needle'),'实时工具明细未接入或未折叠');
  tcData.run.timeline.push(
    {kind:'request',agent:'a1',detail:'等待模型响应'},
    {kind:'response',agent:'a1',detail:'收到响应'},
    {kind:'agent_ready',agent:'a1',detail:'代理就绪'},
    {kind:'warning',agent:'a1',detail:'工具调用被限制'}
  );
  tcRender();
  const agentNotes=[...tc('agents').querySelectorAll('[data-id="a1"] .tc-trace-note')].map(n=>n.textContent);
  check(!agentNotes.some(t=>t.includes('等待模型响应')||t.includes('收到响应')||t.includes('代理就绪')),'代理详情仍显示例行阶段事件');
  check(agentNotes.some(t=>t.includes('工具调用被限制')),'代理详情过滤掉有效提示');
  {
    const beforeArchive=tc('agents').querySelector('[data-id="agents-history"]');
    check(!!beforeArchive && beforeArchive.querySelector('summary').textContent.includes('2'),'历史子代理折叠缺失');
    beforeArchive.open=true;
    await new Promise(r=>setTimeout(r,80));
    const archive=tc('agents').querySelector('[data-id="agents-history"]');
    check(archive.open && archive.textContent.includes('旧批次任务') && archive.textContent.includes('旧批次二'),'历史子代理内容缺失');
    const oldTrace=archive.querySelector('[data-id="h:aold1"] .tc-trace details[data-fold^="h:u:aold1"]');
    check(oldTrace && !oldTrace.open && oldTrace.querySelector('.tc-trace-args').textContent.includes('old.py') && oldTrace.querySelector('.tc-trace-result').textContent==='旧内容','历史子代理明细未折叠或丢失');
    const agentPick=()=>[...tc('agents').querySelectorAll('[data-id="agents-history"] input[data-batch]')];
    const agentBtn=(label)=>[...tc('agents').querySelectorAll('[data-id="agents-history"] button')].find(b=>b.textContent.includes(label));
    const picks=agentPick();
    check(picks.length===2 && picks.every(b=>!b.checked),'历史子代理应按批次提供默认未选的选择框');
    check(!tc('agents').querySelector('[data-id="agents-history"] input[data-select]'),'历史子代理不应有逐项复选框');
    const oldBatchFold=()=>agentPick().find(b=>b.dataset.batch==='r0/b0').closest('details');
    check(picks.every(b=>b.getBoundingClientRect().width>0) && !oldBatchFold().open,'历史子代理批次复选框应在折叠标题行可见');
    agentPick().find(b=>b.dataset.batch==='r0/b0').click();await tick();
    check(agentPick().find(b=>b.dataset.batch==='r0/b0').checked && !oldBatchFold().open,'历史子代理单击批次复选框误展开或未选中');
    check(agentBtn('删除所选') && !agentBtn('删除所选').disabled && agentBtn('删除所选').textContent.includes('(1 批)'),'历史子代理批次选择计数 '+agentBtn('删除所选')?.textContent);
    agentBtn('全选').click();await tick();
    check(agentBtn('取消全选') && agentPick().every(b=>b.checked) && agentBtn('删除所选').textContent.includes('(2 批)'),'历史子代理按批次全选');
    agentBtn('取消全选').click();await tick();
    check(agentPick().every(b=>!b.checked) && agentBtn('全选') && agentBtn('删除所选').disabled,'历史子代理取消全选');
    agentPick().find(b=>b.dataset.batch==='r0/b0').click();await tick();
    askConfirm=async()=>false; agentBtn('删除所选').click(); await tick();
    check(!mutations.some(m=>m.action==='agents_history'),'取消批量删除历史子代理');
    askConfirm=async()=>true; agentBtn('删除所选').click(); await tick();
    const delAgent=mutations.find(m=>m.action==='agents_history');
    check(delAgent && delAgent.value.delete?.length===1 && delAgent.value.delete[0]==='aold1','历史子代理按批次删除请求');
    check(fixture.agents_history.length===1 && fixture.agents_history[0].id==='aold2','历史子代理只删除所选批次');
    const afterArchive=tc('agents').querySelector('[data-id="agents-history"]');
    check(afterArchive && afterArchive.textContent.includes('旧批次二') && !afterArchive.textContent.includes('旧批次任务'),'历史子代理删除后未刷新');
    const clearBtn=[...afterArchive.querySelectorAll('button')].find(b=>b.textContent.includes('清空历史子代理'));
    clearBtn.click(); await tick();
    check(fixture.agents_history.length===0,'清空历史子代理请求未生效');
    check(!tc('agents').querySelector('[data-id="agents-history"]'),'清空历史子代理后折叠未刷新');
    askConfirm=originalConfirm;
  }
  check(tcPanel.getBoundingClientRect().right<=innerWidth+1&&document.documentElement.scrollWidth<=innerWidth+1,'任务面板溢出');
  tc('hide').click();await tcLoad('abcd5678');check(tcPanel.hidden,'手动收起没有保留');
  const guidedPane=sessionPanes.get('abcd5678');guidedPane.busy=true;syncSessionControls();
  const guideCalls=[];
  api=async(path,args)=>{guideCalls.push(args);if(args.value==='拒绝')throw Error('stale');return fixture;};
  for(const [id,action] of [['guide-send','instruction'],['guide-interrupt','interrupt_instruction']]){
    check(!el(id).hidden && el(id).getBoundingClientRect().right<=innerWidth+1,'引导按钮溢出');
    inputEl.value='纠正方向';el(id).click();await tick();const req=guideCalls.pop();
    check(req.action===action&&req.turn==='r1'&&req.session==='abcd5678'&&req.value==='纠正方向'&&!inputEl.value&&!guidedPane.queued,'引导请求与队列隔离');
  }
  inputEl.value='拒绝';el('guide-send').click();await tick();check(inputEl.value==='拒绝','失败保留草稿');
  guidedPane.busy=false;syncSessionControls();check(el('guide-send').hidden&&el('guide-interrupt').hidden,'空闲隐藏引导');
  console.log('BENBEN_UI_OK');
})().catch(e=>console.error('BENBEN_UI_FAIL '+e.stack));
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
    end = html.index('\n})();', start)
    # 保留真实启动逻辑，只隔离模型显示以外的网络和轮询。
    startup = html[start+len('\n(async () => {'):end]
    isolated = ('loadSessions,refreshConnections,loadBots,refreshMCPStatus,refreshSkillStatus,'
                'loadSSH,refreshSchedules,setInterval').split(',')
    html = (html[:start] + '\nasync function runStartupForTest(){\n' +
            ''.join('const '+name+'=async()=>{};\n' for name in isolated) +
            'const defaultConnectionName=()=>"defaults";\n' + startup + '\n}' + html[end+6:])
    prefix, script = html.rsplit('\n<script>\n', 1)
    script, suffix = script.split('\n</script>', 1)
    assert 'function restoreComposer(' in script and 'function switchToPane(' in script
    html = prefix + '\n<script>\n' + script + '\n</script><script src="check.js"></script>' + suffix
    with tempfile.TemporaryDirectory(dir=ROOT) as tmp:
        page = Path(tmp)/'ui.html'
        (Path(tmp)/'check.js').write_text(CHECK)
        page.write_text(html)
        for width in (1280, 390):
            # 等待页面主动报告结果，不用虚拟时间跳过动画帧。
            args = [chrome, '--headless', '--disable-background-networking', '--no-first-run',
                    '--user-data-dir='+tmp+'/profile', '--window-size=%s,850'%width,
                    '--enable-logging=stderr', page.as_uri()]
            env = dict(PATH=os.environ['PATH'], HOME=tmp, TMPDIR=tmp, LANG='C.UTF-8')
            with subprocess.Popen(args, env=env, stderr=subprocess.PIPE, text=True, errors='replace') as browser:
                timer = threading.Timer(20, browser.kill)
                timer.start()
                try:
                    for line in browser.stderr:
                        if 'BENBEN_UI_FAIL' in line:
                            raise AssertionError(line)
                        if 'BENBEN_UI_OK' in line:
                            break
                    else:
                        raise AssertionError('Chrome exited or timed out before UI checks completed')
                finally:
                    timer.cancel()
                    browser.terminate()
                    browser.communicate(timeout=5)
            print(width, 'UI_OK')


if __name__ == '__main__':
    main()
