"""离线 Chrome 验证内嵌 Web UI；使用临时用户目录和合成消息。"""
import os
import re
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
  {
    // 添加工作区：不同目录末级同名（/tmp/a/yzx、/tmp/b/yzx）时默认名自动
    // 带上上级目录，并且没被用户改过的默认名不当成「用户填的名字」发出去
    // —— 发过去就会被服务端的重名查重整次拒掉。
    const priorList=workspaceList, priorApi=api, priorLoad=loadSessions;
    workspaceList=[{workspace:'/tmp/a/yzx',name:'yzx',dir:'yzx',pinned:false}];
    const addBodies=[];
    loadSessions=async()=>{};
    api=async(path,body)=>{addBodies.push([path,body]);
      if(path==='/api/workspace/register')return {ok:true,name:body.name||'yzx（b）',workspace:body.workspace};
      throw Error(path);};
    openWorkspaceAddDialog();
    wsAddPathEl.value='/tmp/b/yzx';
    wsAddPathEl.dispatchEvent(new Event('input'));
    check(wsAddNameEl.value==='yzx（b）','同名默认名没带上上级目录：'+wsAddNameEl.value);
    check(wsAddStatusEl.textContent.includes('已自动区分'),'没说明默认名为什么变了：'+wsAddStatusEl.textContent);
    await submitWorkspaceAdd();
    const defaultBody=addBodies.find(c=>c[0]==='/api/workspace/register');
    check(defaultBody && defaultBody[1].name==='',
      '默认名被当成用户填的名字发出去：'+JSON.stringify(defaultBody));
    check(wsAddModalEl.hidden,'添加成功后弹窗该关上');
    // 用户自己改过名字：照常发过去（重名由服务端严格拒绝并说清原因）
    addBodies.length=0;
    openWorkspaceAddDialog();
    wsAddPathEl.value='/tmp/c/yzx';
    wsAddPathEl.dispatchEvent(new Event('input'));
    wsAddNameEl.value='我的名字';
    wsAddNameEl.dispatchEvent(new Event('input'));
    await submitWorkspaceAdd();
    const typedBody=addBodies.find(c=>c[0]==='/api/workspace/register');
    check(typedBody && typedBody[1].name==='我的名字','用户手填的名字没发出去：'+JSON.stringify(typedBody));
    // 不冲突时默认名就是目录名，也不出提示
    openWorkspaceAddDialog();
    wsAddPathEl.value='/tmp/b/其它';
    wsAddPathEl.dispatchEvent(new Event('input'));
    check(wsAddNameEl.value==='其它','不冲突时默认名就是目录名：'+wsAddNameEl.value);
    check(wsAddStatusEl.textContent==='','不冲突时不该有提示：'+wsAddStatusEl.textContent);
    closeWorkspaceAddDialog();
    api=priorApi;workspaceList=priorList;loadSessions=priorLoad;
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
  const submitted=[], builtin={ssh_timeout:60,stream:true,budget:{max_seconds:0,max_model_calls:0},command_timeout:60,max_command_timeout:600};
  const saved={...builtin,command_timeout:80,budget:{max_seconds:10,max_model_calls:0}};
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
  // 待办强制开关在设置页可配：默认关，勾上后随保存提交
  {
    const strict=el('set-todo-strict');
    check(!!strict && strict.type==='checkbox' && strict.checked===false,'待办强制开关缺失或默认不是关');
    strict.checked=true; strict.dispatchEvent(new Event('change',{bubbles:true}));
    check(prefsDirty(strict) && prefsCount('defaults')===1,'勾选未算作待修改');
    await prefsSavePage();
    check(JSON.stringify(submitted.pop())==='{"todo":{"strict":true}}','待办强制开关未随保存提交');
    strict.checked=false; strict.dispatchEvent(new Event('change',{bubbles:true}));
  }
  change('set-command-timeout','85'); switchSettingsTab('ssh');change('set-ssh-timeout','90');
  await prefsSavePage();
  check(JSON.stringify(submitted.pop())==='{"ssh_timeout":90}' && el('set-command-timeout').value==='85','SSH 不提交其他页面且保留草稿');
  switchSettingsTab('defaults');change('set-command-timeout',''); await prefsSavePage();
  check(!submitted.length && el('set-command-timeout').getAttribute('aria-invalid')==='true','空值阻止提交');
  change('set-command-timeout','95');failPage=true;await prefsSavePage();
  check(prefsCount('defaults')===1 && el('set-command-timeout').value==='95','失败保留草稿');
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
  await openSettingsModal('defaults');change('set-command-timeout','123');
  el('set-command-timeout').dispatchEvent(new KeyboardEvent('keydown',{key:'s',ctrlKey:true,bubbles:true}));await tick();
  check(submitted.pop().command_timeout===123 && !prefsCount('defaults'),'键盘保存');
  change('set-command-timeout','124');switchSettingsTab('ssh');change('set-ssh-timeout','125');
  closeSettingsModal();settingsModalEl.querySelectorAll('dialog[open] button')[2].click();await tick();
  check(settingsModalEl.hidden && saved.command_timeout===124 && saved.ssh_timeout===125,'多页保存关闭');
  const mockSettings=api;
  let releaseOld;
  api=()=>new Promise(resolve=>{releaseOld=resolve;});
  const oldOpen=openSettingsModal('defaults');closeSettingsModal();
  api=async()=>{throw Error('读取失败');};await openSettingsModal('defaults');
  check(!prefsReady && settingsSaveEl.disabled && !prefsAlert.hidden,'读取失败禁止提交');
  api=mockSettings;prefsAlert.querySelector('button').click();await tick();
  change('set-command-timeout','133');releaseOld({defaults:{command_timeout:11}});await oldOpen;
  check(prefsReady && el('set-command-timeout').value==='133','旧响应不能覆盖重试后的草稿');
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
  // 连续的不同类型工具也并成一组（不再要求同类型），标题按类型计数
  example('todo',{changes:[{},{}]},'todo1');
  example('spawn_task',{profile:'review'},'agent1');
  example('http_request',{},'net1');
  {
    const mixed=logEl.lastElementChild;
    check(mixed.classList.contains('tool-group') && mixed.dataset.category==='mixed'
      && mixed.querySelectorAll('.tool-detail').length===3,'连续的不同类型工具未合并');
    const title=mixed.firstElementChild.textContent;
    check(title.includes('待办 1') && title.includes('子代理 1') && title.includes('网络请求 1'),
      '混合组标题缺类型计数 '+title);
  }
  example('read_files',{paths:['a','b']},'query1');
  example('search',{},'query0');
  // 中间夹着思考：两侧各自成组，思考本身不被并入
  appendStreamThinking('中间思考');finishStreamThinking(5);endStreamThinking();
  const thought=logEl.lastElementChild, beforeThought=thought.previousElementSibling;
  example('search',{},'query2');example('get_changes',{},'query3');
  const q=logEl.lastElementChild;
  check(thought.parentNode===logEl && thought.previousElementSibling===beforeThought && thought.nextElementSibling===q,'折叠的思考被工具组吞入');
  check(beforeThought.querySelectorAll('.tool-detail').length===5 && q.querySelectorAll('.tool-detail').length===2,'思考两侧分别成组');
  thought.firstElementChild.click();
  check(thought.open && !beforeThought.open && !q.open && thought.lastElementChild.getBoundingClientRect().height>0,'思考不能独立展开');
  q.firstElementChild.click();thought.firstElementChild.click();
  check(!thought.open && q.open && !beforeThought.open,'折叠思考影响工具组');
  q.firstElementChild.click();
  appendStreamThinking('分段');finishStreamThinking(5);endStreamThinking();
  example('edit_file',{},'edit1',{ok:true,stats:[['a.py',2,1]]});
  example('multi_edit',{},'edit2',{ok:true,stats:[['a.py',1,1],['b.py',5,0]]});
  check(logEl.lastElementChild.firstElementChild.textContent.includes('2 个文件 · +8 -2 · a.py、b.py'),'编辑去重与行数');
  appendStreamThinking('分段2');finishStreamThinking(5);endStreamThinking();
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
  {
    // 回合结局显示：状态文案来自服务端 outcome，而不是 ok/stopped 两个布尔拼出来的。
    const lastStatus = () => (document.getElementById('status').textContent || '');
    setSessionStatus('背景'); applyDoneStatus({ok:false, stopped:false, outcome:'budget'});
    check(lastStatus().includes('预算'), '预算耗尽应显示预算，而不是最大步数：' + lastStatus());
    applyDoneStatus({ok:false, stopped:false, outcome:'blocked'});
    check(lastStatus().includes('未给出最终回答'), '模型拒答应有独立文案：' + lastStatus());
    applyDoneStatus({ok:false, stopped:true, outcome:'stopped'});
    check(lastStatus() === '已停止', '用户停止应显示已停止：' + lastStatus());
    applyDoneStatus({ok:true, outcome:'completed'});
    check(lastStatus() === '', '正常完成应清空状态：' + lastStatus());
  }
  addMarkdown('- 第一项\n- 第二项');checkInlineTime(logEl.lastElementChild,'列表');
  addUserMessage('问题\n第二行',[]);checkInlineTime(logEl.lastElementChild,'用户多行');
  {
    // 历史里的计划消息（重开/刷新）也要按 markdown 渲染
    renderHistory([
      {role:'user', text:'## 历史目标\n\n- 历史步骤', markdown:true},
      {role:'assistant', text:'收到'},
    ]);
    const histPlan=logEl.querySelector('.msg.user.markdown');
    check(!!histPlan && !!histPlan.querySelector('h2') && histPlan.querySelectorAll('li').length===1,
      '历史计划消息未渲染 markdown：'+(histPlan?histPlan.outerHTML.slice(0,120):'missing'));
    check(!logEl.textContent.includes('## 历史目标'),'历史计划消息仍显示原文');
    // 普通历史用户消息保持纯文本
    renderHistory([{role:'user', text:'## 普通历史问题'}]);
    const plainHist=logEl.querySelector('.msg.user');
    check(!!plainHist && !plainHist.classList.contains('markdown') && plainHist.textContent.includes('## 普通历史问题'),
      '历史普通用户消息被误渲染');
    renderHistory([]);
  }
  {
    // 批准后的计划按用户消息发出，但要按 markdown 显示（普通用户消息仍是纯文本）
    const planText='## 目标\n\n| 键 | 值 |\n| --- | --- |\n| a | 1 |\n\n- 步骤一\n- 步骤二';
    addUserMessage(planText, [], undefined, undefined, true);
    const bubble=logEl.lastElementChild;
    check(bubble.classList.contains('user') && bubble.classList.contains('markdown'),'计划消息缺少 markdown 标记');
    check(!!bubble.querySelector('h2') && bubble.querySelectorAll('li').length===2,'计划标题/列表未渲染成 markdown');
    check(!!bubble.querySelector('table th'),'计划表格未渲染');
    check(!bubble.textContent.includes('## 目标'),'计划仍显示 markdown 原文');
    checkInlineTime(bubble,'计划消息');
    const plain=document.createElement('div');
    addUserMessage('## 不是 markdown', []);
    const plainBubble=logEl.lastElementChild;
    check(!plainBubble.classList.contains('markdown') && !plainBubble.querySelector('h2')
      && plainBubble.textContent.includes('## 不是 markdown'),'普通用户消息被当成 markdown 渲染');
    plain.remove();
  }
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
    // 气泡宽度上限有两种布局：默认「铺满」（用户 92% / 模型 95%，窄屏都 98%）与
    // 「居中阅读」（两侧都等于同一条阅读列 min(100%, Npx)，窄屏 98%）。
    const centered=document.documentElement.dataset.layout==='centered';
    const userMax=getComputedStyle(user).maxWidth, modelMax=getComputedStyle(model).maxWidth;
    const narrow=innerWidth<=760;
    if(centered){
      check(modelMax===userMax && (narrow ? modelMax==='98%' : modelMax.startsWith('min(100%,')),
        label+' 阅读列两侧气泡上限应一致: user='+userMax+' model='+modelMax);
      if(!narrow){
        const measure=parseFloat(modelMax.replace(/min\(100%,\s*/, ''));
        // 上限是 84rem（1344px），下限 46rem（736px）；拖过之后才会落在两者之间。
        check(measure>=600 && measure<=1360, label+' 阅读列宽度不合理：'+measure+'px');
      }
    }else{
      check(userMax===(narrow?'98%':'92%') && modelMax===(narrow?'98%':'95%'),
        label+' 铺满模式气泡最大宽度: user='+userMax+' model='+modelMax);
    }
    const u=user.getBoundingClientRect(), m=model.getBoundingClientRect(), box=parent.getBoundingClientRect();
    const composerLeft=inputEl.closest('.composer-box').getBoundingClientRect().left;
    const track=parent.classList.contains('session-log')?parent:parent.closest('.session-log');
    const right=box.left+parent.clientWidth-parseFloat(getComputedStyle(parent).paddingRight);
    check(Math.abs(u.right-right)<1 && u.left>box.left+5 && u.width<parent.clientWidth/2,label+' 用户气泡未靠右 '+[u.left,u.right,right]);
    check(Math.abs(m.left-composerLeft)<1 && m.width<parent.clientWidth/2,label+' 模型气泡左缘未对齐输入框 '+[m.left,composerLeft,box.left,parseFloat(getComputedStyle(track).paddingLeft)]);
    // 阅读列居中之后，左缘不再是固定 4px 而是「列线」：padding-left 等于
    // (轨道宽 - 列宽)/2（窄到装不下列时退到 4px），且必须和输入框左缘是同一条线。
    const trackCS=getComputedStyle(track);
    const padLeft=parseFloat(trackCS.paddingLeft), padRight=parseFloat(trackCS.paddingRight);
    const trackW=track.getBoundingClientRect().width;
    // 居中阅读：左右 padding 必须相等（列正好居中）且大于 4px；铺满：就是原来的
    // 左 4 / 右 14（老几何，不能被改动）。
    if(centered) check(Math.abs(padLeft-padRight)<1, label+' 消息区左右 padding 不对称（列没居中）：'+padLeft+'/'+padRight);
    else check(Math.abs(padLeft-4)<1 && Math.abs(padRight-14)<1, label+' 铺满模式的 padding 不是左4右14：'+padLeft+'/'+padRight);
    check(Math.abs(m.left-track.getBoundingClientRect().left-padLeft)<1,
      label+' 消息块不在列线上 '+[m.left,track.getBoundingClientRect().left,padLeft]);
    check(padLeft>=4 && padLeft<trackW/2, label+' 左侧边距异常：'+padLeft);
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
  // 最早那页只剩系统提示时后端给 messages=[]：不能为它建空的分页节点，
  // 也不能因为页节点为空在定位锚点上出错。
  visit('empty-earliest-page');
  const tailOnly = {page:{start:150,end:151,total:151,version:'0'},
    messages:Array.from({length:150},(_,i)=>({role:'assistant',text:'历史消息'+i,message_index:i+1}))};
  api = async (_,args) => ({page:{start:0,end:args.before,version:'0',reset:false},messages:[]});
  renderHistory(tailOnly.messages,true,null,tailOnly.page);
  const moreEmpty = logEl.querySelector('.history-more');
  moreEmpty.click(); await tick();
  check(logEl.querySelectorAll('.history-page').length===1 && moreEmpty.hidden,'空的最早页不应建分页节点');
  check(!logEl.textContent.includes('加载失败'),'空页加载不应报错');
  // 压缩前的历史（归档区）：当前区翻到最前面之后，按钮变成「加载压缩前的
  // 消息」，点击后按时间顺序接在摘要块之前，且带自己的 version。
  visit('archive-paging');
  const archiveCalls = [];
  const currentArea = {page:{start:0,end:3,total:3,version:'base',archive:{total:4,version:'archive:0'}},
    messages:[
      {role:'notice',text:'上下文已压缩',summary:'摘要正文',message_index:1},
      {role:'user',text:'保留的问题',message_index:2},
      {role:'assistant',text:'保留的回答',message_index:3},
    ]};
  api = async (_,args) => {
    archiveCalls.push(args);
    return {page:{start:0,end:args.before,version:'archive:0',reset:false},
      messages:[
        {role:'user',text:'压缩前的问题',message_index:1},
        {role:'assistant',text:'压缩前的回答',message_index:2},
      ]};
  };
  renderHistory(currentArea.messages,true,null,currentArea.page);
  const archiveMore = logEl.querySelector('.history-more');
  check(!archiveMore.hidden && archiveMore.textContent.includes('压缩前'),'归档入口应出现');
  check(archiveCalls.length===0,'打开会话不应自动拉归档');
  archiveMore.click(); await tick();
  check(archiveCalls.length===1 && archiveCalls[0].archive===true && archiveCalls[0].version==='archive:0' && archiveCalls[0].before===4,
    '归档请求参数 '+JSON.stringify(archiveCalls[0]));
  const archiveOrder = logEl.textContent;
  check(archiveOrder.includes('压缩前的问题') && archiveOrder.indexOf('压缩前的问题')<archiveOrder.indexOf('上下文已压缩'),
    '归档消息应排在摘要块之前');
  check(logEl.querySelectorAll('.history-page').length===2 && archiveMore.hidden,'归档加载完按钮隐藏');
  const archiveSlot = logEl.querySelector('.history-page');
  check(archiveSlot.dataset.archive==='1','归档页应带标记');
  visibility([{target:archiveSlot,isIntersecting:false}]);
  check(archiveSlot.childElementCount===0 && !archiveSlot.dataset.loaded,'归档页离屏卸载');
  visibility([{target:archiveSlot,isIntersecting:true}]); await tick();
  check(archiveCalls.length===2 && archiveCalls[1].archive===true && archiveCalls[1].before===4,
    '归档页回填仍带 archive 标记 '+JSON.stringify(archiveCalls[1]));
  // 用户自己往上滚到顶时自动加载归档（程序性滚动不算）。
  visit('archive-scroll');
  const scrollCalls = [];
  api = async (_,args) => {
    scrollCalls.push(args);
    return {page:{start:0,end:args.before,version:'archive:1',reset:false},
      messages:[{role:'user',text:'滚到顶才加载的消息',message_index:1}]};
  };
  const tallArea = {page:{start:0,end:2,total:2,version:'base',archive:{total:1,version:'archive:1'}},
    messages:[
      {role:'notice',text:'上下文已压缩',summary:'摘要',message_index:1},
      {role:'user',text:('很长的问题内容\n\n').repeat(120),message_index:2},
    ]};
  renderHistory(tallArea.messages,true,null,tallArea.page);
  await tick(); await tick();
  check(scrollCalls.length===0 && logEl.scrollTop>0,'挂载后不应自动拉归档');
  logEl.scrollTop = 0;
  await tick(); await tick();
  check(scrollCalls.length===1 && scrollCalls[0].archive===true,'滚到顶自动加载归档 '+JSON.stringify(scrollCalls));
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
  const fixture={session:'abcd5678',todo:{version:3,items:[{id:'t28',status:'in_progress',title:'<img src=x>排版',
      details:'第一步的细节\n第二行',evidence:'pytest 3 passed'}],summary:'本批全部跑完，覆盖通过'},
    run:{turn:'r1',seq:4,live:true,start:Date.now()/1000,last:Date.now()/1000,agents:[{id:'a1',batch:'b1',task:'检查',status:'running',steps:3}],timeline:[]},
    plan:{id:'p',status:'submitted',steps:[{id:'s',title:'确认步骤'}]},goal:null};
  fixture.todo.items.push(...['completed','blocked','pending','cancelled'].map((status,i)=>({id:'t'+(i+2),status,title:'状态示例'})));
  fixture.todo.history=[{id:'t18',batch:2,status:'completed',title:'另一批'},{id:'t9',batch:1,status:'completed',title:'已归档测试',files:[{path:'test.py',status:'syntax_ok'}]}];
  fixture.todo.batch_summaries={'1':'第一批总结：替换完成','2':'第二批总结'};
  fixture.run.agents.push({id:'a2',batch:'b1',task:'失败样例',status:'failed',end:1,steps:2});
  fixture.run.agents[0].trace=[
    {kind:'thinking',step:1,at:1,text:'先确认文件内容'},
    {kind:'tool',id:'c1',step:1,name:'read_file',args:'{\n  "path": "app.py"\n}',status:'running',start:1},
  ];
  fixture.run.agents[1].trace=[
    {kind:'tool',id:'c2',step:2,name:'run_command',args:'{"command":"false"}',result:'error: exit code: 1',status:'error',duration_ms:120,start:1},
  ];
  fixture.agents_history=[
    {id:'aold1',run:'r0',batch:'b0',task:'旧批次任务',status:'completed',end:1,steps:1,usage:{total_tokens:5},trace:[{kind:'tool',id:'c0',step:1,name:'read_file',args:'{"path":"old.py"}',result:'旧内容',status:'ok',duration_ms:10,start:1}]},
    {id:'aold2',run:'r1',batch:'b1',task:'旧批次二',status:'failed',end:1,steps:1,usage:{},trace:[]}
  ];
  const mutations=[], resumes=[];
  api=async(path,args)=>{
    if(path!=='/api/tasks') throw Error(path);
    if(args.action==='pause'){ mutations.push(args); fixture.run.paused=true; }
    if(args.action==='resume'){ resumes.push(args); fixture.run.paused=false; }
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
  // 每轮结束落进对话流的那行用量：应该是小字，不是 .tool 卡片（深底 + 边框 +
  // 粗竖线比正文还抢眼）。信息不能丢，只是不再占焦点。
  {
    const savedKids=[...logEl.children];
    const usageNode=addUsageLine('[usage] in:9494 | cached:9472 | new:22 | hit:99% | think:301ms/39ms ttft:341ms | ctx:0%(9601/1000000)');
    check(usageNode && usageNode.classList.contains('usage-line'),'用量行应是小字行而不是 .tool 卡片');
    check(logEl.lastElementChild===usageNode,'用量行没进对话流');
    check(!usageNode.textContent.includes('[usage]') && !usageNode.textContent.includes('|')
      && usageNode.textContent.includes('in:9494') && usageNode.textContent.includes('ttft:341ms')
      && usageNode.textContent.includes('ctx:0%(9601/1000000)'),'用量行文本变形：'+usageNode.textContent);
    const usageStyle=getComputedStyle(usageNode);
    check(parseFloat(usageStyle.fontSize)<=10.5,'用量行字号不是最小的：'+usageStyle.fontSize);
    check(parseFloat(usageStyle.borderLeftWidth)===0 && (usageStyle.backgroundColor==='rgba(0, 0, 0, 0)'||usageStyle.backgroundColor==='transparent'),
      '用量行不该有卡片边框/底色：'+usageStyle.borderLeftWidth+' '+usageStyle.backgroundColor);
    usageNode.remove();
    check(logEl.children.length===savedKids.length,'用量行没清理干净');
  }
  toggle.click();await tick();check(!tcPanel.hidden && toggle.getAttribute('aria-expanded')==='true','按钮未展开');
  toggle.click();await tick();check(tcPanel.hidden && toggle.getAttribute('aria-expanded')==='false','再次点击未收起');
  toggle.click();await tick();
  // 面板能拖多宽：上限放宽到 70vw（以前 42vw 在 1280 上只到 537px，代理用量挤爆），
  // 下限仍是 300px，且拖宽后不许把整页撑出横向滚动条。
  // 再宽也不能把主区挤没：现在主区有 480px 保底，任务中心参与收缩
  // （以前它 flex:none，1440 下拖到 1200 时主区只剩 182px，底栏 266px 高）。
  {
    const saved=innerWidth>1020?tcPanel.style.getPropertyValue('--tc-width'):'';
    if(innerWidth>1020){
      tcPanel.style.setProperty('--tc-width','5000px');
      const wide=tcPanel.getBoundingClientRect().width;
      const mainEl=document.querySelector('main');
      const mainW=mainEl.getBoundingClientRect().width;
      check(wide<=innerWidth*0.7+1,'面板最大宽度不应超过 70vw：'+wide+' / '+innerWidth);
      check(mainW>=479,'任务中心把主区挤到了 '+mainW+'px（保底 480）');
      check(wide+mainW<=innerWidth-document.querySelector('aside').getBoundingClientRect().width+1,
        '主区 + 任务中心超出了视口：'+wide+'+'+mainW);
      check(document.documentElement.scrollWidth<=innerWidth+1,'面板拖到最宽把页面撑出了横向滚动条');
      // 挤窄后底栏不能每个控件各占一行：忙态五个按钮一组、左侧控件一组，各自一行。
      const pane=paneFor(curPaneKey);
      pane.busy=true;pane.controller=new AbortController();syncSessionControls();
      const bar=document.querySelector('.composer-bar');
      // 用垂直中点判断同一行：各控件高度不同，top 本身会差几像素。
      const rowsOf=node=>new Set([...node.children]
        .filter(k=>k.getBoundingClientRect().height>0)
        .map(k=>{const r=k.getBoundingClientRect();return Math.round((r.top+r.height/2)/6);})).size;
      check(rowsOf(document.querySelector('.composer-left'))===1,
        '主区变窄后左侧控件折成了多行：'+rowsOf(document.querySelector('.composer-left')));
      check(rowsOf(document.querySelector('.composer-right'))===1,
        '主区变窄后右侧按钮折成了多行：'+rowsOf(document.querySelector('.composer-right')));
      // 以前这里能到 266px。现在最多两行（实测 75px；测试页控件文案不同，留点余量）。
      check(bar.getBoundingClientRect().height<=100,
        '底栏被挤到 '+bar.getBoundingClientRect().height+'px 高');
      pane.busy=false;pane.controller=null;syncSessionControls();
      tcPanel.style.setProperty('--tc-width','100px');
      check(Math.abs(tcPanel.getBoundingClientRect().width-300)<2,'面板最小宽度应仍是 300px');
      tcPanel.style.setProperty('--tc-width',saved);
    }
  }
  // 底部「高级 / 目标」两个向上展开的浮层挂在 .composer-left 里，而它在窄屏
  // 和主区被任务中心挤窄时会变成可横滑容器（overflow-x:auto 连 overflow-y
  // 一起算成 auto）——以前浮层是 absolute，被裁得干干净净，点开只看到一条
  // 横向滚动条。现在改成 fixed 由 JS 按锚点摆位。
  {
    // 前提：.composer-left 是可横滑容器（≤760 由媒体查询，宽屏由下面把任务
    // 中心拉宽、主区挤到 <900 触发 container query）。
    const strip = document.querySelector('.composer-left');
    // 上面那段把任务中心留在了打开状态；窄屏（≤1020）它是盖住主区的浮层，
    // 不先收起来的话下面 elementFromPoint 命中到的是它。
    const tcWasOpen = !tcPanel.hidden;
    if (tcWasOpen) { document.getElementById('tc-open').click(); await tick(); }
    let savedTcW = null;
    if (getComputedStyle(strip).overflowX !== 'auto') {
      savedTcW = tcPanel.style.getPropertyValue('--tc-width');
      document.getElementById('tc-open').click();
      tcPanel.style.setProperty('--tc-width', '5000px');
      await tick();
    }
    check(getComputedStyle(strip).overflowX === 'auto',
      '前提没成立：.composer-left 应该可横滑，实际 ' + getComputedStyle(strip).overflowX
      + ' iw=' + innerWidth + ' leftW=' + Math.round(strip.getBoundingClientRect().width)
      + ' scrollW=' + strip.scrollWidth);
    document.querySelector('#composer-more > summary').click();
    await tick();
    const pop = document.querySelector('.composer-more-body');
    const anchor = document.querySelector('#composer-more > summary');
    check(el('composer-more').open, '高级浮层没展开');
    const pr = pop.getBoundingClientRect(), ar = anchor.getBoundingClientRect();
    const hit = document.elementFromPoint(pr.left + pr.width / 2, pr.top + 12);
    check(pr.width > 0 && pr.height > 0 && pr.top >= 0 && pr.bottom <= innerHeight + 1
      && pr.left >= 0 && pr.right <= innerWidth + 1,
      '高级浮层不在视口里：' + JSON.stringify({t: Math.round(pr.top), b: Math.round(pr.bottom),
        l: Math.round(pr.left), r: Math.round(pr.right), ih: innerHeight, iw: innerWidth}));
    check(!!(hit && hit.closest('.composer-more-body')),
      '高级浮层被裁掉了（命中不到内容）：hit=' + (hit ? hit.tagName + '#' + hit.id + '.' + hit.className : 'null')
      + ' iw=' + innerWidth
      + ' stack=' + JSON.stringify(document.elementsFromPoint(pr.left + pr.width / 2, pr.top + 12).slice(0, 5).map(
          e => e.tagName + '#' + e.id + '.' + e.className + ':' + getComputedStyle(e).position + ':' + getComputedStyle(e).zIndex)));
    check(pr.bottom <= ar.top + 1, '高级浮层没在按钮上方');
    el('composer-more').open = false;
    await tick();
    // 「目标」浮层同一个坑
    el('goal-quick').click();
    await tick();
    const gp = el('goal-popover');
    const gr = gp.getBoundingClientRect();
    const ghit = document.elementFromPoint(gr.left + gr.width / 2, gr.top + 12);
    check(!gp.hidden && gr.top >= 0 && gr.bottom <= innerHeight + 1 && gr.left >= 0 && gr.right <= innerWidth + 1,
      '目标浮层不在视口里：' + JSON.stringify({t: Math.round(gr.top), b: Math.round(gr.bottom),
        l: Math.round(gr.left), r: Math.round(gr.right)}));
    check(!!(ghit && ghit.closest('.goal-popover')), '目标浮层被裁掉了');
    el('goal-cancel')?.click();
    await tick();
    if (savedTcW !== null) { document.getElementById('tc-open').click(); tcPanel.style.setProperty('--tc-width', savedTcW); }
    if (tcWasOpen) { document.getElementById('tc-open').click(); }
    await tick();
  }
  }
  // 任务中心有三个标签页（待办/计划/代理），待批准的计划会把面板自动
  // 切到「计划」（索引 1），所以这里先回「待办」（索引 0）再校对清单。
  tc('tabs').children[0].click();await tick();
  // 「变更」页签已整页移除：只剩三个页签，面板里也不再渲染那一块。
  check(tc('tabs').children.length===3 && [...tc('tabs').children].every(b=>b.textContent!=='变更'),
    '任务中心页签数不对：'+[...tc('tabs').children].map(b=>b.textContent).join(','));
  check(!tc('files') && !document.getElementById('tc-files'),'变更面板还在');
  check(!tcPanel.hidden && tc('items').textContent.includes('排版')&&!tc('items').querySelector('img'),'任务清单缺失或未转义');
  check(tc('plan').textContent.includes('确认步骤'),'计划未迁移');
  {
    // 计划区段折叠：确认前全部展开，确认后默认收起，标题带进度。
    const planRecord = {
      id:'p1', revision:1, status:'approved', objective:'把计划折叠起来',
      plan:'## 正文\n- 细节', approval:{mode:'all', step_ids:['s1','s2','s3']},
      steps:[{id:'s1', title:'第一步', status:'done'},
             {id:'s2', title:'第二步', status:'running'},
             {id:'s3', title:'第三步', status:'pending', details:'这一条说明很长'}],
      acceptance_commands:['pytest -q'],
      execution:{status:'running', checks:[{command:'pytest -q', ok:true, returncode:0}]},
      questions:[{id:'q1', text:'用哪个库?', answer:''}],
    };
    tcPlan(planRecord);
    const planBox = tc('plan');
    check(planBox.textContent.includes('1/3') && planBox.textContent.includes('进行中 2. 第二步'),
      '标题没显示进度与当前步骤：' + planBox.querySelector('summary').textContent);
    const secs = [...planBox.querySelectorAll('details.plan-sec')];
    check(secs.length >= 4 && secs.every(s => !s.open), '确认后区段应默认收起');
    check(secs.some(s => s.dataset.id === 'steps' && s.querySelector('summary').textContent.includes('步骤 · 1/3')),
      '步骤区段摘要缺进度：' + secs.map(s => s.querySelector('summary').textContent).join(' | '));
    check(secs.some(s => s.dataset.id === 'commands' && s.querySelector('summary').textContent.includes('1 条')), '验收命令摘要缺计数');
    check(secs.some(s => s.dataset.id === 'checks' && s.querySelector('summary').textContent.includes('1✓ 0✗')), '验收结果摘要缺计数');
    check(secs.some(s => s.dataset.id === 'questions' && s.querySelector('summary').textContent.includes('1 未答')), '待确认摘要缺计数');
    // 计划完成后的总结区段
    tcPlan({...planRecord, status:'completed', summary:'两步都验证过了，测试 12 项通过',
            execution:{status:'completed', checks:[]}});
    const sumSec = tc('plan').querySelector('details.plan-sec[data-id="summary"]');
    check(!!sumSec && sumSec.querySelector('summary').textContent.includes('总结')
      && sumSec.textContent.includes('测试 12 项通过'), '计划总结区段未显示 '+(sumSec&&sumSec.textContent));
    check(sumSec.textContent.includes('测试 12 项通过'), '计划总结区段未显示 '+(sumSec&&sumSec.textContent));
    check(!sumSec.open, '总结区段也应默认收起');
    tcPlan(planRecord);
    const stepFolds = [...planBox.querySelectorAll('details.plan-step-body')];
    check(stepFolds.length === 3 && stepFolds.every(d => !d.open), '确认后步骤应折叠成标题行');
    check(stepFolds[1].querySelector('summary').textContent.includes('2. 第二步'), '步骤标题缺失');
    // 步骤行里里外外都不该再有框：外面的「步骤 · N/M」区段已经是那层框，
    // 每行再套一层（.plan-step 的边框，或 #tc-body details 给内层 details 加的
    // 边框 + 内边距）就是框里套框，白占空间。
    {
      const row = stepFolds[0].closest('.plan-step');
      const outer = getComputedStyle(row), inner = getComputedStyle(stepFolds[0]);
      check(parseFloat(outer.borderTopWidth) === 0 && parseFloat(outer.paddingTop) <= 3,
        '步骤行又套了一层框：border=' + outer.borderTopWidth + ' pad=' + outer.paddingTop);
      check(outer.backgroundColor === 'rgba(0, 0, 0, 0)', '步骤行又带上了底色块：' + outer.backgroundColor);
      check(parseFloat(inner.borderTopWidth) === 0 && parseFloat(inner.paddingTop) === 0
        && parseFloat(inner.marginTop) === 0,
        '步骤里又套了一层框：border=' + inner.borderTopWidth + ' pad=' + inner.paddingTop
        + ' margin=' + inner.marginTop);
    }
    // 待批准：整份摊开 —— 折叠着看不到步骤，也点不到批准按钮
    const pendingRecord = {...planRecord, status:'submitted', approval:null, execution:null};
    tcPlan(pendingRecord);
    const pendSecs = [...tc('plan').querySelectorAll('details.plan-sec')];
    check(pendSecs.length >= 4 && pendSecs.every(s => s.open), '待批准计划应整份展开');
    const pendSteps = [...tc('plan').querySelectorAll('details.plan-step-body')];
    check(pendSteps.every(d => d.open), '待批准计划的步骤也应展开');
    check(tc('plan').querySelectorAll('input[data-step-id]').length === 3, '确认前应有步骤勾选框');
    check(!tc('plan').querySelector('summary').textContent.includes('2/3'),
      '未批准不该显示完成进度：' + tc('plan').querySelector('summary').textContent);
    // 用户收起两段：同一份计划重渲染（例如答了一个问题）要保留用户的选择，
    // 只有"换了一份待批准的计划"才会再摊开。
    const secById = id => tc('plan').querySelector('details.plan-sec[data-id="'+id+'"]');
    const userToggle = (el, open) => { el.open = open; el.dispatchEvent(new Event('toggle')); };
    userToggle(secById('overview'), false);
    userToggle(secById('questions'), false);
    check([...tc('plan').querySelectorAll('details.plan-sec')]
          .filter(s => (s.dataset.id==='overview'||s.dataset.id==='questions') ? s.open : !s.open).length === 0,
      '测试前置状态不对：'+[...tc('plan').querySelectorAll('details.plan-sec[open]')].map(d=>d.dataset.id).join(','));
    tcPlan({...pendingRecord, objective:'第二轮'});
    const again = [...tc('plan').querySelectorAll('details.plan-sec')];
    const state = Object.fromEntries(again.map(s => [s.dataset.id, s.open]));
    check(state.overview === false && state.questions === false && state.steps === true,
      '同一份待批准计划重渲染后丢了用户的选择 ' + JSON.stringify(state));
    // 换成一份新的待批准计划（修订号变了）：重新摊开
    tcPlan({...pendingRecord, revision:2});
    check([...tc('plan').querySelectorAll('details.plan-sec')].every(s => s.open),
      '新的待批准计划没有重新摊开');
    // 面板折叠着时，新的待批准计划要把面板打开并跳到「计划」页
    // （窄屏抽屉不自动弹，沿用原有的桌面端限定）
    if (innerWidth > 1020) {
      const savedTab = tcTab;
      tcPanel.hidden = true; tcPref = 'open';
      tcPlan({...pendingRecord, revision:5});
      check(!tcPanel.hidden && tcTab === 1,
        '待批准计划未展开面板或未跳到计划页 tab=' + tcTab + ' hidden=' + tcPanel.hidden);
      tcPanel.hidden = false; tcTab = savedTab;
    }
    tcPlan(pendingRecord);
    // 批准之后收回摘要行：不再需要逐段看
    tcPlan(planRecord);
    const afterApprove = Object.fromEntries([...tc('plan').querySelectorAll('details.plan-sec')]
      .map(s => [s.dataset.id, s.open]));
    check(Object.values(afterApprove).every(v => v === false),
      '批准后应收回摘要行 ' + JSON.stringify(afterApprove));
    // 收尾：恢复成用户收起的状态，不影响后续断言
    tcPlan(pendingRecord);
    userToggle(secById('overview'), false);
    userToggle(secById('questions'), false);
    tcPlan(planRecord);
    // 推荐答案：显示 + 预填输入框，未答时批准按钮也不禁用
    const recRecord = {...pendingRecord,
      questions:[{id:'q1', text:'用哪个库?', answer:'', recommended:'用标准库'},
                 {id:'q2', text:'要测试吗?', answer:''}]};
    tcPlan(recRecord);
    const qBox = tc('plan').querySelector('[data-id="questions"]');
    check(!!qBox && qBox.textContent.includes('推荐：用标准库'), '未显示推荐答案 '+ (qBox&&qBox.textContent.slice(0,120)));
    const inputs = [...qBox.querySelectorAll('.plan-answer-row input')];
    check(inputs.length === 2 && inputs[0].value === '用标准库' && inputs[1].value === '',
      '推荐答案未预填 '+inputs.map(i=>i.value).join('|'));
    check(inputs[1].placeholder.includes('回答这个问题'), '无推荐的输入框提示不对：'+inputs[1].placeholder);
    // 留空按推荐：placeholder 是这么写的，保存时就得提交推荐值，而不是报「先填写回答」。
    {
      const priorApi = api, answers = [];
      api = async (url, body) => { answers.push([url, body]); return {plan: {...recRecord,
        questions: recRecord.questions.map(q => q.id === 'q1' ? {...q, answer: '用标准库'} : q)}}; };
      inputs[0].value = '';
      const saveBtn = [...inputs[0].closest('.plan-answer-row').querySelectorAll('button')]
        .find(b => b.textContent === '保存回答');
      saveBtn.click();
      await tick();
      const posted = answers.find(([url]) => url === '/api/plan/answer');
      check(posted && posted[1].answer === '用标准库',
        '留空未按推荐提交：' + JSON.stringify(answers));
      api = priorApi;
      tcPlan(recRecord);
    }
    const approveBtn = [...tc('plan').querySelectorAll('.plan-actions button')].find(b=>b.textContent==='批准全部');
    const approveSel = [...tc('plan').querySelectorAll('.plan-actions button')].find(b=>b.textContent==='批准选中');
    check(approveBtn && !approveBtn.disabled && approveSel && !approveSel.disabled, '未答问题不该禁用批准按钮');
    check(tc('plan').textContent.includes('还有 2 个问题没回答'), '缺少未答提示');
    check(tc('plan').textContent.includes('其中 1 个有推荐答案'), '未答提示未区分推荐答案数量');
    // 其他要求：留空不提交；有内容则先退回再让模型复核出最终方案
    {
      const extraBox = tc('plan').querySelector('.plan-extra textarea')?.closest('.plan-extra');
      check(!!extraBox, '确认面板缺少其他要求输入框');
      const extraBtn = [...extraBox.querySelectorAll('button')].find(b=>b.textContent.includes('按此要求复核'));
      check(!!extraBtn, '确认面板缺少按其他要求复核按钮');
      const sentBack = [];
      const originalSend = send;
      const priorApi = api;
      send = async (text) => { sentBack.push(text); return null; };
      const calls = [];
      api = async (path, body) => {
        calls.push([path, body]);
        if (path === '/api/plan/reject') return {plan:{...recRecord, status:'rejected'}};
        throw Error(path);
      };
      extraBtn.click(); await tick();
      check(sentBack.length === 0 && calls.length === 0, '空的其他要求不该提交');
      extraBox.querySelector('textarea').value = '不要动 app.py';
      extraBtn.click(); await tick();
      const rejectCall = calls.find(c=>c[0]==='/api/plan/reject');
      check(!!rejectCall && rejectCall[1].feedback === '不要动 app.py', '其他要求未随退回一起发送 '+JSON.stringify(rejectCall));
      check(sentBack.length === 1 && sentBack[0].includes('不要动 app.py')
        && sentBack[0].includes('最终方案'), '复核请求未带上其他要求 '+JSON.stringify(sentBack));
      send = originalSend;
      api = priorApi;
    }
    // 执行中给计划补说明、约束，加/删步骤
    {
      const editCalls = [];
      const priorApi2 = api;
      api = async (path, body) => {
        editCalls.push([path, body]);
        if (path === '/api/plan/edit') return {plan: {...planRecord, constraints:['不要改 app.py']}};
        throw Error(path);
      };
      tcPlan({...planRecord,
        constraints:['不要改 app.py'],
        steps:[{id:'s1', title:'第一步', status:'done', user_note:'注意别动 app.py'},
               {id:'s2', title:'第二步', status:'running'},
               {id:'s3', title:'第三步', status:'pending'}]});
      const box = tc('plan');
      const cons = box.querySelector('[data-id="constraints"]');
      check(!!cons && cons.textContent.includes('不要改 app.py'), '约束区段未显示');
      check(!!cons.querySelector('input') && !!cons.querySelector('button'), '约束区段缺少追加输入');
      const stepEditRows = box.querySelectorAll('.plan-step-edit');
      check(stepEditRows.length === 2, '只有非 running 步骤该给编辑行 '+stepEditRows.length);
      check(box.querySelector('.plan-step-usernote')?.textContent.includes('注意别动 app.py'), '用户说明未显示');
      const addInputs = [...box.querySelectorAll('.plan-extra input')].map(i=>i.placeholder);
      check(addInputs.some(p=>p.includes('追加一条约束')) && addInputs.some(p=>p.includes('加一步待办')),
        '缺少加约束/加步骤输入：'+addInputs.join('|'));
      const noteRow = stepEditRows[0];
      noteRow.querySelector('input').value = '写细一点';
      [...noteRow.querySelectorAll('button')].find(b=>b.textContent.includes('保存说明')).click();
      await tick();
      const noteCall = editCalls.find(c=>c[0]==='/api/plan/edit' && c[1].step_note === '写细一点');
      check(!!noteCall && noteCall[1].step_id === 's1', '保存说明未调用 /api/plan/edit '+JSON.stringify(editCalls));
      const consRow = cons.querySelector('.plan-extra');
      consRow.querySelector('input').value = '只改前端';
      [...consRow.querySelectorAll('button')].find(b=>b.textContent.includes('添加约束')).click();
      await tick();
      check(editCalls.some(c=>c[0]==='/api/plan/edit' && c[1].add_constraint === '只改前端'), '追加约束未发送');
      const stepAddRow = [...box.querySelectorAll('.plan-extra')].find(r=>r.querySelector('input')?.placeholder.includes('加一步待办'));
      stepAddRow.querySelector('input').value = '新的待办';
      [...stepAddRow.querySelectorAll('button')].find(b=>b.textContent.includes('添加步骤')).click();
      await tick();
      check(editCalls.some(c=>c[0]==='/api/plan/edit' && c[1].add_step?.title === '新的待办'), '添加步骤未发送');
      api = priorApi2;
    }
    // 归档按钮 + 历史计划区（默认折叠，展开才拉详情，按批次删）
    {
      const arcCalls = [];
      const priorApi3 = api;
      const completedRecord = {...planRecord, status:'completed',
        execution:{status:'completed', checks:[]}};
      api = async (path, body) => {
        arcCalls.push([path, body]);
        if (path === '/api/plan/archive') return {ok:true, archived:2};
        throw Error(path);
      };
      tcPlan(completedRecord);
      const arcBtn = [...tc('plan').querySelectorAll('.plan-actions button')].find(b=>b.textContent==='归档计划');
      check(!!arcBtn, '完成的计划缺少归档按钮');
      arcBtn.click(); await tick();
      check(arcCalls.some(c=>c[0]==='/api/plan/archive' && c[1].archive === true), '归档未调用接口');
      // 历史计划区：默认折叠，标题带条数
      tcPlanArchive(2, null);
      const arcBox = tc('plan-archive');
      check(!arcBox.hidden && arcBox.querySelector('summary').textContent.includes('历史计划 · 2 份'),
        '历史计划区标题不对 '+arcBox.textContent.slice(0,60));
      check(arcBox.querySelector('details')?.open === false, '历史计划区应默认折叠');
      // 展开才有详情：带批次的条目能按批次删
      tcPlanArchive(2, [
        {id:'p1', revision:1, objective:'旧计划一', archive_batch:1, archived_reason:'superseded',
         plan:'## 正文\n- 细节要点', summary:'这一步都做完了，测试通过',
         acceptance_commands:['pytest -q'],
         steps:[{id:'s1', title:'做', status:'done', note:'跑过了', evidence:'12 passed'}]},
        {id:'p2', revision:2, objective:'旧计划二', archive_batch:2, archived_reason:'user', steps:[]},
      ]);
      const arcFold = tc('plan-archive').querySelector('details');
      check(arcFold.textContent.includes('旧计划一') && arcFold.textContent.includes('批次 1'),
        '历史计划详情缺失 '+arcFold.textContent.slice(0,120));
      check(arcFold.textContent.includes('被新计划替代') && arcFold.textContent.includes('手动归档'),
        '归档原因未区分');
      // 归档条目自己就是可展开的详情块（以前只有一行概述，展开看不到内容）
      const entryFold = [...arcFold.querySelectorAll('details')]
        .find(d => (d.dataset.id || '').startsWith('plan-entry-p1'));
      check(!!entryFold,
        '归档条目不是可展开块：' + [...arcFold.querySelectorAll('details')].map(d=>d.dataset.id).join(','));
      check(!entryFold.open, '归档条目应默认收起');
      check(entryFold.textContent.includes('细节要点') && entryFold.textContent.includes('测试通过')
        && entryFold.textContent.includes('12 passed') && entryFold.textContent.includes('pytest -q'),
        '归档条目的详情不全：' + entryFold.textContent.slice(0, 200));
      const pick = arcFold.querySelector('input[data-batch="2"]');
      check(!!pick, '缺少批次勾选框');
      pick.checked = true; pick.onchange();
      const originalConfirm2 = askConfirm;
      askConfirm = async () => true;
      [...arcFold.querySelectorAll('button')].find(b=>b.textContent.includes('删除所选')).click();
      await tick();
      const delCall = arcCalls.find(c=>c[0]==='/api/plan/archive' && c[1].delete);
      check(!!delCall && delCall[1].delete.batches?.[0] === '2', '按批次删除未发送 '+JSON.stringify(arcCalls));
      askConfirm = originalConfirm2;
      tcPlanArchive(0, null);
      check(tc('plan-archive').hidden, '没有归档时历史区应隐藏');
      api = priorApi3;
    }
    // 展开历史计划后，后续刷新不能把详情冲掉（tcLoad 要一直带 plan_archive）
    {
      const priorApi4 = api;
      const archiveEntries = [{id:'p1', revision:1, objective:'旧计划一', archive_batch:1,
        archived_reason:'superseded', steps:[{id:'s1', title:'做', status:'done'}]}];
      const taskBodies = [];
      api = async (path, body) => {
        if (path !== '/api/tasks') throw Error(path);
        taskBodies.push(body);
        const data = {session:'abcd5678', todo:fixture.todo, run:{...fixture.run}, plan:null,
          plan_archived:1, plan_pending:false, plan_mode:false, goal:null};
        if (body.plan_archive === true) data.plan_archive = archiveEntries;
        return data;
      };
      tcPlanArchive(1, null);
      const arcFold1 = tc('plan-archive').querySelector('details');
      check(arcFold1 && !arcFold1.open, '历史计划默认应收起');
      arcFold1.open = true; arcFold1.dispatchEvent(new Event('toggle'));
      await tick();
      check(tc('plan-archive').textContent.includes('旧计划一'), '展开后应加载归档详情');
      await tcLoad('abcd5678'); await tick();
      check(tc('plan-archive').textContent.includes('旧计划一'),
        '刷新后历史计划详情丢失：'+tc('plan-archive').textContent.slice(0,160));
      check(taskBodies.some(b=>b.plan_archive===true), 'tcLoad 未继续请求 plan_archive '+JSON.stringify(taskBodies));
      api = priorApi4;
      tcPlanArchive(0, null);
    }
    tcPlan(planRecord);
  }
  tcData.run.live=false;
  tcData.run.budget={elapsed:200,max_seconds:0,tool_calls:3,max_tool_calls:1000,model_calls:2,max_model_calls:0};
  tcRender();
  check(tc('live').children[0].querySelector('.tc-live-text').textContent.startsWith('本轮耗时 3 分 20 秒/∞ · 模型调用 '),
    '预算行应标注模型调用 '+tc('live').textContent);
  // 耗时口径：不到一分钟写秒，往上转成分/秒、小时/分（以前本轮耗时一直是纯秒数）
  {
    const cases=[[0,'0s'],[45,'45s'],[59,'59s'],[60,'1 分钟'],[90,'1 分 30 秒'],
                 [200,'3 分 20 秒'],[3599,'59 分 59 秒'],[3600,'1 小时'],
                 [3900,'1 小时 5 分'],[7199,'2 小时'],[7180,'2 小时'],[36000,'10 小时']];
    for (const [sec,want] of cases)
      check(fmtSpan(sec)===want, `fmtSpan(${sec}) 应为 ${want}，实际 ${fmtSpan(sec)}`);
    // 上限也走同一口径：1000s 不该写成 1000s
    check(fmtSpan(1000)==='16 分 40 秒' && fmtSpan(900)==='15 分钟',
      '上限换算不对 '+fmtSpan(1000)+' / '+fmtSpan(900));
  }
  // 第一行自带小徽标（耗时/预算）+ 上下文占用（原来只在折叠摘要里）
  {
    const savedCtx = tcData.run.context;
    tcData.run.context = {tokens: 4200, window: 8192, estimated: false};
    tcLive();
    const row = tc('live').children[0].textContent;
    check(row.includes('◆') && row.includes('上下文 4.2k/8.2k'), '预算行缺徽标或上下文占用：'+row);
    // 上下文占用排最前：面板默认 350px 时这行会省略末尾，最有用的一节不能被切掉。
    check(row.indexOf('上下文') < row.indexOf('本轮耗时') && row.indexOf('本轮耗时') < row.indexOf('模型调用'),
      '第一行顺序应为 上下文 → 本轮耗时 → 模型调用：'+row);
    {
      const savedBudget = tcData.run.budget, savedCtx2 = tcData.run.context;
      tcData.run.budget = {elapsed: 312, max_seconds: 600, model_calls: 12, max_model_calls: 100,
                           tool_calls: 10, max_tool_calls: 100};
      tcData.run.context = {tokens: 12300, window: 128000, estimated: false};
      tcLive();
      const longRow = tc('live').children[0];
      // 即使整行被省略，开头这段（上下文）也必须在可视区内。
      check(longRow.textContent.startsWith('◆上下文 12.3k/128k'),
        '长数字时上下文没排在最前：'+longRow.textContent);
      tcData.run.budget = savedBudget; tcData.run.context = savedCtx2;
      tcLive();
    }
    tcData.run.context = {tokens: 1000, window: 128000, estimated: true};
    tcLive();
    check(tc('live').children[0].textContent.includes('上下文 约1k/128k'),
      '上下文缩写/估算标记不对：'+tc('live').children[0].textContent);
    tcData.run.context = savedCtx;
    tcLive();
  }
  // 最新活动那一行：彩色阶段徽章 + 详情 + Ns（只写秒数，不带「前」字）
  {
    const savedTimeline = tcData.run.timeline, savedLive = tcData.run.live, savedPhase = tcData.run.phase;
    tcData.run.live = true;
    tcData.run.phase = 'tool';
    tcData.run.timeline = [{kind:'tool', detail:'运行命令', at: Date.now()/1000 - 5}];
    tcLive();
    const live = tc('live').textContent;
    check(!live.includes('s 前') && /执行工具 · 运行命令 · \d+s\b/.test(live), '活动行时间戳格式不对：'+live);
    // 第一行的小徽标 + 第二行的阶段徽章都是常驻子节点：连刷两次不能丢，行数不变
    const budgetRow = () => tc('live').children[0];
    const actRow = () => tc('live').children[1];
    const icon = () => budgetRow().querySelector('.tc-live-icon');
    const badge = () => actRow().querySelector('.tc-badge');
    check(icon() && budgetRow().firstElementChild === icon() && icon().title === '本轮耗时与预算',
      '第一行最前面缺少徽标 '+(icon()&&icon().outerHTML));
    check(badge() && !badge().hidden && badge().dataset.tone === 'active'
      && badge().textContent.includes('执行工具'),
      '第二行缺少阶段徽章或颜色不对 '+(badge()&&badge().outerHTML));
    check(actRow().firstElementChild === badge(), '阶段徽章不在第二行最前面');
    check(budgetRow().scrollWidth <= budgetRow().clientWidth + 1,
      '第一行被截断了：'+budgetRow().textContent);
    const firstBudget = budgetRow().textContent, firstAct = actRow().textContent;
    tcLive(); tcLive();
    check(budgetRow().textContent === firstBudget && actRow().textContent === firstAct
      && tc('live').children.length === 3,
      '刷新后徽标/徽章丢失或行数变了 '+firstBudget+' -> '+budgetRow().textContent);
    // 子代理的事件混在同一条时间线里：活动行只认主任务的，否则它会在
    // 「等待模型响应」和子代理的「执行工具」之间来回跳。
    tcData.run.timeline = [{kind:'request', detail:'', at: Date.now()/1000},
                           {kind:'tool', detail:'search', at: Date.now()/1000, agent:'b1'}];
    tcData.run.phase = 'request';
    tcLive();
    check(tc('live').textContent.includes('等待模型响应') && !tc('live').textContent.includes('search'),
      '子代理事件污染了主任务活动行：'+tc('live').textContent);
    // 第一行文字不来回变：连继刷新两次完全一致（徽章被冲掉就是之前那个"一闪一闪"）
    tcData.run.timeline = [{kind:'request', detail:'', at: Date.now()/1000}];
    tcData.run.phase = 'request';
    tcLive();
    const first = budgetRow().textContent;
    tcLive();
    check(budgetRow().textContent === first, '预算行文字来回变：'+first+' -> '+budgetRow().textContent);
    tcData.run.timeline = savedTimeline;
    tcData.run.live = savedLive;
    tcData.run.phase = savedPhase;
    tcLive();
  }
  // 阶段每变一次（思考中/执行工具）都不许改入口按钮文字，也不许改变活动行的
  // 数量：按钮一改宽度，旁边用量条就被挤得重新折行，底栏跟着上下跳。
  {
    const savedPhase = tcData.run.phase, savedLive = tcData.run.live, savedTimeline = tcData.run.timeline;
    const savedTodo = tcData.todo;
    // 没有进行中的待办时才会走到阶段名那一条（有 cur 时按钮显示的是待办标题）。
    tcData.todo = {...savedTodo, items: []};
    tcData.run.live = true;
    tcData.run.phase = 'thinking';
    tcData.run.timeline = [{kind:'thinking', detail:'', at: Date.now()/1000}];
    tcLive();
    const openBefore = tc('open').textContent, rowsBefore = tc('live').children.length;
    tcData.run.phase = 'tool';
    tcData.run.timeline = [{kind:'tool', detail:'search', at: Date.now()/1000}];
    tcLive();
    check(tc('open').textContent === openBefore,
      '阶段变化改动了入口按钮文字：' + openBefore + ' -> ' + tc('open').textContent);
    check(tc('live').children.length === rowsBefore && rowsBefore === 3,
      '活动区行数不固定：' + rowsBefore + ' -> ' + tc('live').children.length);
    check(tc('live').textContent.includes('执行工具 · search'),
      '工具名未带阶段名：' + tc('live').textContent);
    // 三行的分工是固定的：预算 / 最新活动 / 其他临时信息
    const rows3 = () => [...tc('live').children].map(n => n.textContent);
    check(rows3()[0].includes('模型调用') && rows3()[1].includes('执行工具 · search'),
      '前两行不是预算与最新活动：' + JSON.stringify(rows3()));
    // 第三行放待批准、阻塞、在跑的子代理这类临时信息，前面带它自己的菱形徽标
    const infoRow = () => tc('live').children[2];
    tcData.plan = {...(tcData.plan || {id:'p', status:'submitted'})};
    tcData.run.agents = [{id:'a1', status:'running'}];
    tcLive();
    check(rows3()[2].includes('待批准') && rows3()[2].includes('代理 1'),
      '第三行没显示临时信息：' + rows3()[2]);
    check(infoRow().querySelector('.tc-live-icon')?.textContent === '▲'
      && !infoRow().querySelector('.tc-live-icon').hidden
      && infoRow().firstElementChild.classList.contains('tc-live-icon'),
      '第三行缺少三角徽标或它不在最前面 ' + infoRow().innerHTML.slice(0, 120));
    check(tc('live').children[0].querySelector('.tc-live-icon').textContent === '◆',
      '第一行徽标应与第三行的三角区分');
    tcData.plan = {...tcData.plan, status:'approved'};
    tcData.run.agents = [];
    tcLive();
    check(infoRow().querySelector('.tc-live-text').textContent === '',
      '第三行没有临时信息时应为空：' + JSON.stringify(rows3()[2]));
    check(infoRow().querySelector('.tc-live-icon').hidden,
      '第三行没有内容时不该摆一个孤零零的徽标');
    check(tc('live').children.length === 3, '徽标隐藏后行数仍应是 3（不能塌行）');
    // 提示类事件（引导待发送 / 时间提醒 / 提示 / 异常 / 文件修改）只进第三行，
    // 不许把第二行正在跑的工具调用顶掉；第三行平时就有内容，不再一直空着。
    {
      const saved2 = {phase: tcData.run.phase, timeline: tcData.run.timeline,
                      inputs: tcData.run.inputs, live: tcData.run.live, todo: tcData.todo};
      tcData.run.live = true;
      tcData.run.phase = 'tool';
      tcData.run.timeline = [{kind:'tool', detail:'edit_file', at: Date.now()/1000 - 4}];
      tcData.run.inputs = [];
      tcLive();
      const toolRow = rows3()[1];
      const notes = [
        ['instruction', '', 'user'],
        ['time_reminder', '已运行 300s，已提醒模型检查是否卡住', null],
        ['warning', '上下文估算约 6800 / 8192 tokens', null],
        ['error', 'run_command: exit code 1', null],
        ['changed', 'edit_file', null],
        ['checked', 'diagnostics', null],
      ];
      for (const [kind, detail] of notes) {
        tcData.run.phase = kind;
        tcData.run.timeline = [...saved2.timeline.slice(0, 1),
          {kind:'tool', detail:'edit_file', at: Date.now()/1000 - 4},
          {kind, detail, at: Date.now()/1000}];
        tcLive();
        check(rows3()[1].includes('执行工具 · edit_file') && rows3()[1].includes(tcLabels[kind])
          === false, kind + ' 顶掉了第二行的工具调用：' + rows3()[1]);
        const third = rows3()[2];
        check(third.includes(kind === 'instruction' ? '' : tcLabels[kind]),
          kind + ' 没进第三行：' + JSON.stringify(rows3()));
        if (kind === 'error') check(infoRow().querySelector('.tc-live-icon').dataset.tone === 'fail',
          '异常提示的徽标没变红：' + infoRow().innerHTML.slice(0, 120));
        if (kind === 'time_reminder')
          check(infoRow().querySelector('.tc-live-icon').dataset.tone === 'warn',
            '时间提醒的配色不对：' + third);
        // 第三行不带「过了多久」的秒数：它只说这条提示是什么，不报时。
        check(!/· \d+s$/.test(third), kind + ' 在第三行带了无意义的秒数：' + third);
      }
      // 引导是「还没发出去」的状态：按 r.inputs 显示条数，事件本身不重复占一行。
      tcData.run.phase = 'instruction';
      tcData.run.timeline = [...saved2.timeline.slice(0, 1),
        {kind:'tool', detail:'edit_file', at: Date.now()/1000 - 4},
        {kind:'instruction', detail:'', at: Date.now()/1000}];
      tcData.run.inputs = ['改成中文'];
      tcLive();
      check(rows3()[2].includes('引导待发送 1 条'), '待发引导没显示：' + rows3()[2]);
      check(rows3()[1].includes('执行工具 · edit_file'), '待发引导顶掉了工具调用：' + rows3()[1]);
      tcData.run.inputs = [];
      // 回合结束后不留着「文件修改 · 900s」这种陈旧提示。
      tcData.run.timeline = [...saved2.timeline.slice(0, 1),
        {kind:'changed', detail:'edit_file', at: Date.now()/1000 - 900}];
      tcData.run.live = false;
      tcData.run.phase = 'ended';
      tcLive();
      check(!rows3()[2].includes('文件修改'), '回合结束后第三行还挂着旧提示：' + rows3()[2]);
      tcData.run.phase = saved2.phase; tcData.run.timeline = saved2.timeline;
      tcData.run.inputs = saved2.inputs; tcData.run.live = saved2.live; tcData.todo = saved2.todo;
      tcLive();
    }
    tcRender();
    tcData.run.phase = savedPhase; tcData.run.live = savedLive; tcData.run.timeline = savedTimeline;
    tcData.todo = savedTodo;
    tcLive();
  }
  // 面板收起时，按钮旁边的 #tc-mini 是「在跑什么」唯一看得见的地方：阶段名与秒数
  // 在这里，按钮文字里仍然不带（不然按钮宽度一抖，右边的用量条就要重排）。
  {
    const savedMini = {phase: tcData.run.phase, timeline: tcData.run.timeline,
                       inputs: tcData.run.inputs, live: tcData.run.live};
    const mini = () => document.getElementById('tc-mini');
    check(!!mini(), '缺少折叠态简报节点 #tc-mini');
    const meterBefore = ctxMeterEl.getBoundingClientRect().width;
    const barH = tc('bar').getBoundingClientRect().height;
    if (!tcPanel.hidden) tc('hide').click();
    check(tcPanel.hidden, '任务中心未收起');
    tcData.run.live = true;
    tcData.run.phase = 'tool';
    tcData.run.timeline = [{kind:'tool', detail:'edit_file', at: Date.now()/1000 - 4}];
    tcData.run.inputs = [];
    tcLive();
    check(!mini().hidden && mini().textContent.includes('● 执行工具 · edit_file ·')
      && /· \d+s ·/.test(mini().textContent),
      '折叠态简报没显示在跑的工具：' + JSON.stringify(mini().textContent));
    // 空间够时把本轮预算也写上（就是面板第一行去掉上下文占用那一截）。
    {
      const text=mini().textContent;
      check(text.includes('本轮耗时 ') && text.includes('模型调用') && text.includes('工具 '),
        '折叠态简报缺本轮预算：'+text);
      check(!text.includes('上下文'), '折叠态简报不该重复上下文占用：'+text);
    }
    check(!tc('open').textContent.includes('执行工具'),
      '阶段名又回到按钮文字里了：' + tc('open').textContent);
    // 提示类事件不抢这一行，跟面板里同一套判断
    tcData.run.phase = 'time_reminder';
    tcData.run.timeline.push({kind:'time_reminder', detail:'已运行 300s', at: Date.now()/1000});
    tcLive();
    check(mini().textContent.includes('执行工具') && !mini().textContent.includes('时间提醒'),
      '提示类事件抢了折叠态简报：' + mini().textContent);
    // 还没发出去的引导接在后面
    tcData.run.inputs = ['改成中文'];
    tcLive();
    check(mini().textContent.includes('引导待发送 1 条'),
      '折叠态简报没报待发引导：' + mini().textContent);
    // 秒表在收起状态下也走，不然秒数会冻住
    check(tcTimer !== null, '收起后秒表被停了，折叠态简报的秒数不会走');
    // 简报内容变长变短都不许挪动用量条，也不许改变底栏高度（这就是当初把阶段名
    // 从按钮里拿掉的原因，现在要在这里守住）。
    tcData.run.inputs = [];
    tcLive();
    const meterAfter = ctxMeterEl.getBoundingClientRect().width;
    check(Math.abs(meterAfter - meterBefore) < 1,
      '简报把用量条挤窄了：' + meterBefore + ' -> ' + meterAfter);
    check(tc('bar').getBoundingClientRect().height === barH,
      '简报改变了底栏高度：' + barH + ' -> ' + tc('bar').getBoundingClientRect().height);
    check(mini().getBoundingClientRect().height <= 20, '折叠态简报折行了');
    // 回合结束后简报只说状态（再加预算），秒表停掉
    tcData.run.live = false;
    tcData.run.phase = 'ended';
    tcLive();
    check(mini().textContent.startsWith('○ 回合结束') && tcTimer === null,
      '回合结束后简报或秒表没停：' + JSON.stringify(mini().textContent) + ' timer=' + tcTimer);
    // 展开后不重复显示（面板里已经有那三行）
    tcShow(0, false);
    check(mini().hidden, '面板展开时还在显示折叠态简报');
    tcData.run.phase = savedMini.phase; tcData.run.timeline = savedMini.timeline;
    tcData.run.inputs = savedMini.inputs; tcData.run.live = savedMini.live;
    tcLive();
  }
  tcData.run.budget={...tcData.run.budget,max_seconds:1000};
  tcRender();
  check(tc('live').children[0].querySelector('.tc-live-text').textContent.startsWith('本轮耗时 3 分 20 秒/16 分 40 秒 ·'),
    '有上限的耗时显示 '+tc('live').textContent);
  tcSummary(tcData.run,'abcd5678');
  check(tc('summary').querySelector('details')?.open===false,'全局摘要默认收起');
  // 摘要折叠标题换成「估算 token 构成」，不再和实时状态第一行重复上下文/耗时。
  {
    const run = tcData.run;
    const savedParts = {parts: run.parts, schema: run.schema_tokens, task: run.task_tokens};
    run.parts = {system: 963, user: 4257, assistant: 73448, tool: 169693};
    run.schema_tokens = 6437;
    run.task_tokens = 0;
    tcSummary(run, 'abcd5678');
    const fold = tc('summary').querySelector('details');
    const head = fold.firstElementChild;
    check(head.textContent.startsWith('估算 tokens '), '摘要标题不是估算 token 构成：' + head.textContent);
    check(!head.textContent.includes('上下文') && !head.textContent.includes('耗时'),
      '摘要标题又和第一行重复了：' + head.textContent);
    check(head.textContent.includes('工具结果 169.7k') && head.textContent.includes('回复 73.4k'),
      '摘要标题缺分段构成或没按大小排：' + head.textContent);
    check(!head.textContent.includes('任务 '), '值为 0 的分段不该占地方：' + head.textContent);
    check(head.title.includes('系统 963') && head.title.includes('工具结果 169693'),
      '摘要标题缺精确数字的悬停提示：' + head.title);
    check(!fold.textContent.includes('估算 tokens · 系统'),
      '展开区里还留着一份估算构成：' + fold.textContent.slice(0, 200));
    check(fold.textContent.includes('上下文详情'), '展开区缺上下文详情入口');
    run.parts = savedParts.parts; run.schema_tokens = savedParts.schema; run.task_tokens = savedParts.task;
    tcSummary(run, 'abcd5678');
  }
  // 折叠的摘要那行和上面三行实时状态之间要留出空隙，不能贴着。
  {
    const gap=parseFloat(getComputedStyle(tc('summary')).marginTop)||0;
    check(gap>=6,'摘要与上面实时状态的间距太小：'+gap+'px');
  }
  // 标题行不标异常：那行一秒一变红，异常只在下面的「近期异常及重试」里列。
  {
    const saved = tcData.run.timeline;
    const sumFold = () => tc('summary').querySelector('details');
    tcData.run.timeline = [{kind:'error', detail:'工具调用失败', at: Date.now()/1000}];
    tcSummary(tcData.run,'abcd5678');
    const headText = sumFold().firstElementChild.textContent;
    check(!/异常|失败/.test(headText), '摘要标题行不该出现异常字样：'+headText);
    check(!!sumFold().querySelector('.tc-badge')===false, '摘要标题行仍有徽章');
    check(sumFold().textContent.includes('近期异常及重试 · 1'),
      '异常未列进明细：'+sumFold().textContent.slice(0,200));
    // 用户点开后，耗时刷新不得把折叠块重建/收回，也不得改标题（标题只记估算构成）。
    sumFold().open = true;
    const nodeBefore = sumFold();
    const headBefore = nodeBefore.firstElementChild.textContent;
    tcData.run.budget = {...tcData.run.budget, elapsed: 300};
    tcSummary(tcData.run,'abcd5678');
    const nodeAfter = sumFold();
    check(nodeAfter === nodeBefore && nodeAfter.open,
      '耗时刷新重建或收起了用户展开的摘要');
    check(nodeAfter.firstElementChild.textContent === headBefore,
      '耗时又进了摘要标题：'+headBefore+' -> '+nodeAfter.firstElementChild.textContent);
    nodeAfter.open = false;
    tcData.run.timeline = saved;
    tcSummary(tcData.run,'abcd5678');
  }
  fixture.run.live=true;
  delete fixture.run.budget;
  tcRender();
  tc('tabs').children[0].click();await tick();
  // summary 里最后一个子节点现在是内部 ID 的小字，序号要从它前面那段取。
  const todoNumber=id=>{
    const sum=tc('items').querySelector(`[data-id="${id}"] > summary`);
    const text=[...sum.childNodes]
      .filter(n=>!(n.classList&&(n.classList.contains('todo-id')||n.classList.contains('tc-badge'))))
      .map(n=>n.textContent).join('');
    return text.split(' · ')[0];
  };
  check(todoNumber('t28')==='1' && todoNumber('t2')==='2' && todoNumber('t3')==='3',
    '当前批次序号未重置或状态分区重复编号 '+[todoNumber('t28'),todoNumber('t2'),todoNumber('t3')].join('|'));
  // 待办的 details / 证据 / 总结都在折叠块里；清单本身有力变化时摊开，
  // 逐条待办、总结、历史、约束这些仍按用户的选择（默认收起）。
  {
    const listFold=tc('items').querySelector('[data-id="todo-list"]');
    check(!!listFold && listFold.open, '待办有变化时列表应摊开');
    const openedElse=[...tc('items').querySelectorAll('details[open]')].filter(d=>d.dataset.id!=='todo-list');
    check(openedElse.length===0,
      '除待办列表外不该有别的展开块：' + openedElse.map(d=>d.dataset.id||d.dataset.fold).join(','));
    // 用户收起之后：同一版本重渲染不得再摊开；版本号变了才再摊开
    {
      listFold.open = false; listFold.dispatchEvent(new Event('toggle'));
      check(!listFold.open, '模拟用户收起失败');
      tcRender();
      check(!tc('items').querySelector('[data-id="todo-list"]').open,
        '同版本重渲染把用户收起的待办列表又摊开了');
      const savedVersion = fixture.todo.version;
      fixture.todo.version = savedVersion + 1;
      tcWork({...fixture.todo}, 'abcd5678');
      check(tc('items').querySelector('[data-id="todo-list"]').open,
        '待办版本变化后列表未摊开');
      fixture.todo.version = savedVersion;
      tcWork(fixture.todo, 'abcd5678');
    }
    const row=tc('items').querySelector('[data-id="t28"]');
    check(!row.open, '待办行应默认折叠');
    const details=row.querySelector('.todo-details');
    check(!!details && details.textContent.includes('第一步的细节') && details.textContent.includes('第二行'),
      '待办具体内容未进折叠区 '+(details&&details.textContent));
    const evidence=row.querySelector('.todo-evidence');
    check(!!evidence && evidence.textContent.startsWith('证据：') && evidence.textContent.includes('pytest 3 passed'),
      '待办证据未显示 '+(evidence&&evidence.textContent));
    // 总结直接接在待办后面，不再是一个折叠块（不必先点开才看得到结论）。
    const summaryBox=tc('items').querySelector('[data-id="todo-summary"]');
    check(!!summaryBox && summaryBox.tagName!=='DETAILS' && summaryBox.textContent.includes('本批全部跑完'),
      '待办总结未显示或仍是折叠块 '+(summaryBox&&summaryBox.tagName+' / '+summaryBox.textContent.slice(0,80)));
    check(!tc('items').querySelector('details[data-id="todo-summary"]'),'总结不该再是折叠块');
  }
  // 序号为主、内部 ID 以小字跟在后面（两者都可见，便于对照）
  {
    const sum=tc('items').querySelector('[data-id="t28"] > summary');
    const idTag=sum.querySelector('.todo-id');
    check(!!idTag && idTag.textContent.trim()==='[t28]', '待办行缺少内部 ID 小字 '+(idTag&&idTag.textContent));
    check(sum.textContent.includes('1 · ') && sum.textContent.includes('t28'), '序号与 ID 未同时显示：'+sum.textContent);
  }
  const originalTheme=document.documentElement.dataset.theme;
  for(const theme of ['light','dark']) {
    document.documentElement.dataset.theme=theme;
    await new Promise(r=>setTimeout(r,250));
    const badges=[...tc('items').querySelectorAll('.tc-badge')];
    check(badges.map(b=>b.dataset.tone).join(',')==='active,ok,warn,neutral,off','待办原序及状态映射');
    const list=tc('items').querySelector('progress').parentElement;
    // 已完成项留在原位（只有已取消收进分组），不在额外的「已完成」分组里。
    check([...list.querySelectorAll(':scope > details[data-id]')].map(d=>d.dataset.id).join(',')==='t28,t2,t3,t4,cancelled' && list.querySelector('[data-id="t2"] > summary').getClientRects().length,'已完成项未在原位显示');
    check(list.lastElementChild?.dataset.id==='todo-summary','总结应接在待办后面（最后一个子节点）');
    check(!list.querySelector('[data-id="completed"]'),'已完成项不该另起分组');
    check(list.querySelector('progress').max===4 && list.querySelector('progress').value===1 && !list.querySelector('[data-id="cancelled"]').open,'取消项折叠并排除在进度外');
    check(new Set(badges.slice(0,5).map(b=>getComputedStyle(b).color)).size===5,
      '主题状态色未区分（已取消也要有自己的颜色）'+theme+' '
      +badges.slice(0,5).map(b=>b.dataset.tone+':'+getComputedStyle(b).color).join(' | '));
    check(tc('plan').querySelector('.plan-status').dataset.tone==='warn','待批准提示色');
  }
  if(originalTheme) document.documentElement.dataset.theme=originalTheme;else delete document.documentElement.dataset.theme;
  // 暂停/恢复现在在输入框那一排（任务中心里那三个重复按钮已经删了）：
  // 点一下要发 pause 并带上当前回合号，按钮文案跟着变成「恢复」。
  {
    const pauseBtn = el('pause');
    check(!!pauseBtn && !pauseBtn.hidden, '输入框底部没有暂停按钮，或者有回合在跑时它是隐藏的');
    check(pauseBtn.textContent === '暂停', '暂停按钮初始文案不对：' + pauseBtn.textContent);
    pauseBtn.click(); await tick();
    check(mutations[0].turn === 'r1' && mutations[0].action === 'pause',
      '暂停请求未绑定回合：' + JSON.stringify(mutations[0]));
    check(pauseBtn.textContent === '恢复', '点完暂停后按钮文案没变成恢复：' + pauseBtn.textContent);
    check(!tc('controls').querySelector('button'),
      '任务中心里还会渲染按钮（暂停/停止/追加指令应已迁走）：' + tc('controls').textContent);
    // 再点一下是 resume
    pauseBtn.click(); await tick();
    check(resumes.length === 1 && resumes[0].action === 'resume' && resumes[0].turn === 'r1'
      && pauseBtn.textContent === '暂停',
      '第二次点应该发 resume 并把按钮改回「暂停」：' + JSON.stringify(resumes));
  }
  {
    // 回合结局的徽章：模型请求失败是「失败」（✕），不能和真中断共用「! 中断」。
    // 两种都（连同 stopped/cancelled）给「检查现场并继续」按钮。
    const saved = {live: tcData.run.live, phase: tcData.run.phase};
    tcData.run.live = false;
    tcData.run.phase = 'failed';
    tcRender();
    const badge = () => tc('live').children[1].querySelector('.tc-badge');
    check(badge().textContent.includes('失败') && badge().dataset.tone === 'fail',
      '这句 phase=failed 应显示 ✕ 失败：' + badge().textContent + ' / ' + badge().dataset.tone);
    check(!!tc('controls').querySelector('button'),
      'phase=failed 也该给「检查现场并继续」按钮');
    tcData.run.phase = 'interrupted';
    tcRender();
    check(badge().textContent.includes('中断'), 'interrupted 仍是中断：' + badge().textContent);
    tcData.run.phase = 'ended';
    tcRender();
    check(!tc('controls').querySelector('button'), '正常结束不该给继续按钮');
    tcData.run.live = saved.live; tcData.run.phase = saved.phase;
    tcRender();
  }
  const priority=[...tc('items').querySelectorAll('button')].find(b=>b.textContent.includes('优先级'));
  priority.click();await tick();check(mutations[1].version===3&&fixture.todo.items[0].priority==='high','增量编辑');
  check(!tc('items').textContent.includes('test.py'),'历史按需加载');
  tc('items').querySelector('[data-id="history"]').open=true;
  await new Promise(r=>setTimeout(r,80));
  check(tc('items').textContent.includes('test.py'),'展开历史读取证据');
  await tcSlash('todo','history');await tick();
  const hist=tc('items').querySelector('[data-id="history"]');
  check(hist.open&&hist.textContent.includes('test.py'),'历史证据');
  {
    // 历史批次里的条目也带内部 ID 小字
    const histId=tc('items').querySelector('[data-id="t9"] > summary .todo-id');
    check(!!histId && histId.textContent.trim()==='[t9]', '历史待办缺少 ID 小字 '+(histId&&histId.textContent));
    // 每个批次的总结也跟着归档显示
    const batchSummary=tc('items').querySelector('[data-id="batch-summary1"]');
    check(!!batchSummary && batchSummary.textContent.includes('第一批总结'),
      '历史批次缺少总结 '+(batchSummary&&batchSummary.textContent));
  }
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
    // 用户点开历史（toggle 事件），展开状态要记住并继续加载内容
    beforeTodo.open=true; beforeTodo.dispatchEvent(new Event('toggle'));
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
  // 继续未完成：确认后发一句让模型接着做；计划待批准或本轮仍在跑时不发
  {
    const contBtn=()=>[...tc('items').querySelectorAll('button')].find(b=>b.textContent.includes('继续未完成'));
    check(!!contBtn() && contBtn().textContent.includes('(3)'),
      '缺少继续按钮或计数不对：'+(contBtn()&&contBtn().textContent));
    const savedConfirm=askConfirm, savedCount=sent.length;
    const savedPlan=tcData.plan, savedRun=tcData.run;
    const savedFetch=window.fetch;
    // 这一轮要真的走一次 send()：让 mock 回同一个会话，别把 currentSession 换掉。
    window.fetch=async (path,opts)=>{
      sent.push(JSON.parse(opts.body));
      return new Response('data: '+JSON.stringify({type:'done',ok:true,session:'abcd5678'})+'\n\n');
    };
    askConfirm=async()=>true;
    tcData.plan={...(tcData.plan||{}),status:'submitted'};
    contBtn().click(); await tick();
    check(sent.length===savedCount,'计划待批准时不该发继续消息');
    tcData.plan={...(tcData.plan||{}),status:'approved'};
    tcData.run={...(tcData.run||{}),live:true};
    contBtn().click(); await tick();
    check(sent.length===savedCount && el('status').textContent.includes('本轮还在运行'),
      '本轮运行中不该发继续消息：'+el('status').textContent);
    tcData.run={...(tcData.run||{}),live:false};
    askConfirm=async()=>false;
    contBtn().click(); await tick();
    check(sent.length===savedCount,'未确认时不该发继续消息');
    askConfirm=async()=>true;
    contBtn().click(); await tick(); await tick();
    const contMsg=sent[sent.length-1]?.message||'';
    check(sent.length===savedCount+1 && contMsg.includes('继续完成未完成的待办'),
      '继续消息未发出：'+contMsg+' / '+sent.length);
    askConfirm=savedConfirm; tcData.plan=savedPlan; tcData.run=savedRun;
    window.fetch=savedFetch;
  }
  // 修改待办：表单里改标题 + 可选的「细节要求」（多行）。以前只有单行标题。
  {
    // 用「第一个带修改按钮的待办行」定位，不写死 ID：前面的恢复步骤把
    // fixture 里的 id 改过，ID 会变。
    const editBtn=()=>[...tc('items').querySelectorAll('button')].find(b=>b.textContent==='修改');
    const row=()=>editBtn().closest('details');
    check(!!editBtn(), '待办缺「修改」按钮');
    const rowId=row().dataset.id;
    const before=mutations.length;
    editBtn().click(); await tick();
    check(!el('wk-form-modal').hidden,'修改待办没打开表单');
    // 表单每次重开都会重建节点（提交失败后也重开一次），所以用函数每次现取。
    const titleInput=()=>el('wk-form-fields').querySelector('input[data-key="title"]');
    const detailArea=()=>el('wk-form-fields').querySelector('textarea[data-key="details"]');
    check(!!titleInput() && titleInput().value.includes('排版'),
      '修改表单缺标题或没带回原值 '+(titleInput()&&titleInput().value));
    check(!!detailArea(),'修改表单缺「细节要求」多行输入');
    // 空标题要被拦下，且表单不关
    titleInput().value='   '; detailArea().value='带单测';
    el('wk-form-ok').click(); await tick();
    check(!el('wk-form-modal').hidden && el('wk-form-status').textContent.includes('标题不能为空'),
      '空标题没被拦住 '+(el('wk-form-status')&&el('wk-form-status').textContent));
    check(mutations.length===before,'空标题不该发请求');
    // 填好标题与细节 → 请求里同时带上 details
    titleInput().value='排版（改）'; detailArea().value='必须带单测\n并更新 README';
    el('wk-form-ok').click(); await tick(); await tick();
    const patch=mutations[mutations.length-1].value[0];
    check(mutations.length===before+1 && patch.id===rowId && patch.title==='排版（改）'
      && patch.details==='必须带单测\n并更新 README',
      '修改未带上细节要求 '+(patch&&JSON.stringify(patch)));
    check(el('wk-form-modal').hidden,'保存后表单没关');
    // 收起状态下有细节的项带一个「细节」记号，展开能看到正文
    const flag=row().querySelector('summary .todo-flag');
    check(!!flag && flag.title.includes('必须带单测'),'有细节的待办收起时没记号 '+(flag&&flag.title));
    check(row().querySelector('.todo-details')?.textContent.includes('必须带单测'),
      '细节没显示在展开区 '+row().textContent.slice(0,120));
    // 只改标题不动细节：请求里不该出现 details（免得把细节冲成空）
    editBtn().click(); await tick();
    check(detailArea().value.includes('必须带单测'),'再次打开时细节没带回原值 '+JSON.stringify(detailArea().value));
    titleInput().value='排版（再改）'; el('wk-form-ok').click(); await tick(); await tick();
    const patch2=mutations[mutations.length-1].value[0];
    check(!('details' in patch2),'没改细节却把 details 发了 '+JSON.stringify(patch2));
    // 清空细节：留空提交 = 清掉
    editBtn().click(); await tick();
    detailArea().value='';
    el('wk-form-ok').click(); await tick(); await tick();
    const patch3=mutations[mutations.length-1].value[0];
    check(patch3.details==='','清空细节没发空字符串 '+JSON.stringify(patch3));
    // 取消不改任何东西
    const savedCount=mutations.length;
    editBtn().click(); await tick();
    titleInput().value='不该生效';
    el('wk-form-cancel').click(); await tick();
    check(mutations.length===savedCount && el('wk-form-modal').hidden,'取消修改仍发了请求');
  }
  // 添加待办：和修改同一套表单（标题 + 可选的细节要求）
  {
    const addBtn=()=>[...tc('items').querySelectorAll('button')].find(b=>b.textContent.includes('添加待办'));
    check(!!addBtn(),'缺「添加待办」按钮');
    const before=mutations.length;
    addBtn().click(); await tick();
    check(!el('wk-form-modal').hidden,'添加待办没打开表单');
    check(!!el('wk-form-fields').querySelector('textarea[data-key="details"]'),'添加待办表单缺「细节要求」');
    el('wk-form-fields').querySelector('input[data-key="title"]').value='新的一条';
    el('wk-form-fields').querySelector('textarea[data-key="details"]').value='别动 app.py';
    el('wk-form-ok').click(); await tick(); await tick();
    const patch=mutations[mutations.length-1].value[0];
    check(mutations.length===before+1 && patch.title==='新的一条' && patch.details==='别动 app.py',
      '添加待办请求不对 '+JSON.stringify(patch));
    // 不填细节就不带 details 字段
    addBtn().click(); await tick();
    el('wk-form-fields').querySelector('input[data-key="title"]').value='只有标题';
    el('wk-form-ok').click(); await tick(); await tick();
    const patch2=mutations[mutations.length-1].value[0];
    check(patch2.title==='只有标题' && !('details' in patch2),
      '不带细节的添加不该发 details '+JSON.stringify(patch2));
  }
  // 整批取消：一键把未结束的几项标成已取消（同一批提交，只填一次原因）
  {
    const bulkBtn=()=>[...tc('items').querySelectorAll('button')].find(b=>b.textContent.includes('取消未完成'));
    check(!!bulkBtn() && bulkBtn().textContent.includes('(3)'),
      '缺少批量取消按钮或计数不对：'+(bulkBtn()&&bulkBtn().textContent));
    const originalInput=askInput;
    const before=mutations.length;
    askInput=async()=>'';                       // 空原因 = 放弃
    bulkBtn().click(); await tick();
    check(mutations.length===before,'放弃输入时不该提交批量取消');
    askInput=async()=>'批量不需要了';
    bulkBtn().click(); await tick();
    const bulk=mutations[mutations.length-1];
    check(bulk.action==='todo' && Array.isArray(bulk.value) && bulk.value.length===3
      && new Set(bulk.value.map(p=>p.id)).size===3
      && bulk.value.every(p=>p.status==='cancelled' && p.reason==='批量不需要了')
      && !bulk.value.some(p=>['t2','t5'].includes(p.id)),
      '批量取消请求不对 '+JSON.stringify(bulk.value));
    check(bulk.version===fixture.todo.version-1,'批量取消没带当前版本号 '+bulk.version);
    askInput=originalInput;
  }
  // 当前清单的勾选批量：勾几项就只取消那几项（「取消未完成」是一刀切）。
  {
    const picks=()=>[...tc('items').querySelectorAll('input[data-todo-pick]')];
    check(picks().length>=2,'当前清单未结束项缺勾选框：'+picks().length);
    const selBtn=()=>[...tc('items').querySelectorAll('button')].find(b=>b.textContent.startsWith('取消所选'));
    check(!!selBtn() && selBtn().disabled && selBtn().textContent.includes('(0)'),
      '没勾选时「取消所选」应禁用：'+(selBtn()&&selBtn().textContent));
    picks()[0].click(); await tick(); picks()[1].click(); await tick();
    check(selBtn().textContent.includes('(2)') && !selBtn().disabled,
      '勾选后按钮文案/状态不对：'+selBtn().textContent);
    const originalInput=askInput;
    askInput=async()=>'勾选的不要了';
    const before=mutations.length;
    selBtn().click(); await tick();
    const call=mutations[mutations.length-1];
    check(mutations.length===before+1 && Array.isArray(call.value) && call.value.length===2
      && call.value.every(p=>p.status==='cancelled' && p.reason==='勾选的不要了'),
      '批量取消所选请求不对 '+JSON.stringify(call.value));
    askInput=originalInput;
  }
  // 已完成项：收进「已完成」分组，可以「重开」；展开区显示起止时间。
  {
    const completedRow=()=>tc('items').querySelector('[data-id="todo-list"] > details[data-id="t2"]');
    check(!!completedRow(),'已完成项应留在主列表原位');
    const reopen=[...completedRow().querySelectorAll('button')].find(b=>b.textContent==='重开');
    check(!!reopen,'已完成项缺「重开」按钮');
    const beforeReopen=mutations.length;
    reopen.click(); await tick();
    const patch=mutations[mutations.length-1].value[0];
    check(mutations.length===beforeReopen+1 && patch.id==='t2' && patch.status==='pending',
      '重开请求不对 '+JSON.stringify(patch));
    // 起止时间
    const saved=tcData.todo.items[0];
    const start=Date.now()/1000-90, end=Date.now()/1000-30;
    tcData.todo.items[0]={...saved, started_at:start, done_at:end, status:'completed'};
    tcWork(tcData.todo,'abcd5678');
    const timeEl=tc('items').querySelector('[data-id="'+saved.id+'"] .todo-time');
    check(!!timeEl && timeEl.textContent.includes('开始 ') && timeEl.textContent.includes('完成 ')
      && timeEl.textContent.includes('用时 1 分钟'),
      '待办起止时间没显示：'+(timeEl&&timeEl.textContent));
    tcData.todo.items[0]=saved;
    tcWork(tcData.todo,'abcd5678');
  }
  tc('tabs').children[2].click();await tick();check(tc('agents').textContent.includes('停止'),'代理详情');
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
  // 数据没变时重复渲染不得重建代理面板：tcRender 每 80ms 就来一次，节点一换，
  // 按下鼠标到松开之间的 click 就落空，展开/收起看起来就是点了没反应。
  {
    const cardNode=tc('agents').querySelector('[data-id="a1"]');
    const traceNode=tc('agents').querySelector('.tc-trace details');
    cardNode.open=true;   // 展开状态本身也必须在重复渲染后留住
    tcRender();tcLive();tcRender();
    check(tc('agents').querySelector('[data-id="a1"]')===cardNode && cardNode.open,
      '无变化时重复渲染重建了代理卡片');
    check(tc('agents').querySelector('.tc-trace details')===traceNode,
      '无变化时重复渲染重建了工具明细');
    cardNode.open=false;
  }
  // 耗时的秒数只改文字，不重建节点
  {
    const a1=tcData.run.agents[0];
    const savedStart=a1.start, savedLast=tcData.run.last;
    a1.start=Date.now()/1000-30; tcData.run.last=Date.now()/1000;
    tcRender();
    const clock=tc('agents').querySelector('span[data-clock="a1"]');
    check(clock && /^\d+s$/.test(clock.textContent),'代理耗时显示缺失 '+(clock&&clock.textContent));
    const before=clock.textContent;
    tcData.run.last+=5;
    tcRender();
    const after=tc('agents').querySelector('span[data-clock="a1"]');
    check(after===clock && after.textContent!==before,
      '耗时未原地刷新 '+before+' -> '+(after&&after.textContent));
    // 跑久了也转成「3 分 20 秒」，不再一直是纯秒数
    a1.start=Date.now()/1000-200; tcData.run.last=Date.now()/1000;
    tcRender();
    const longClock=tc('agents').querySelector('span[data-clock="a1"]');
    check(/^3 分 2\d 秒$/.test(longClock.textContent),
      '长耗时的子代理仍显示纯秒数 '+longClock.textContent);
    a1.start=savedStart; tcData.run.last=savedLast; tcRender();
  }
  // api() 把服务端的 {"error": "..."} 拆成一句人话，别把整段 JSON 丢给用户
  {
    const savedApi=api, savedFetch=window.fetch;
    api=initialApi;
    window.fetch=async()=>new Response(JSON.stringify({error:'preview too large'}),{status:400});
    let shown='';
    try { await api('/api/tasks',{action:'diff'}); } catch (err) { shown=(err&&err.message)||String(err); }
    check(shown==='preview too large','api 错误信息没有拆开：'+JSON.stringify(shown));
    window.fetch=async()=>new Response('plain failure',{status:500});
    let shown2='';
    try { await api('/api/tasks',{}); } catch (err) { shown2=(err&&err.message)||String(err); }
    check(shown2==='plain failure','非 JSON 错误信息不该被吞：'+JSON.stringify(shown2));
    window.fetch=savedFetch;api=savedApi;
  }
  const event={turn:'r1',seq:5,start:fixture.run.start,live:true,phase:'request',entry:{kind:'request',at:Date.now()/1000,detail:'首字等待'}};
  tcEvent('abcd5678',event);tcEvent('abcd5678',event);tcEvent('abcd9999',{...event,seq:6});
  await new Promise(r=>setTimeout(r,125));
  // 时间线列表已删（内容全是 request/response 空行），只保留去重逻辑与会话隔离。
  check(tcData.run.timeline.length===1,'事件去重与会话隔离');
  check(tc('live').textContent.includes('首字等待'),'最新活动未同步 '+tc('live').textContent.slice(0,200));
  const liveTrace={kind:'tool',id:'c9',step:2,name:'search',args:'{"pattern":"needle"}',result:'3 hits',status:'ok',duration_ms:60,start:2};
  fixture.run.agents[0].trace.push(liveTrace);
  tcEvent('abcd5678',{turn:'r1',seq:6,start:fixture.run.start,live:true,phase:'tool_result',entry:{kind:'tool_result',at:Date.now()/1000,detail:'[search] 完成',agent:'a1'},agent:{...fixture.run.agents[0]}});
  await tick();tc('tabs').children[2].click();await tick();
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
  {
    // 引导（立即/中断）的状态提示是正常行为，不该标红：以前「中断」两个字
    // 命中了错误关键字正则，一条正常状态被染成错误色。
    const paneG=sessionPanes.get('abcd5678');
    const savedApi=api;
    paneG.busy=true;syncSessionControls();
    api=async(path,args)=>({...fixture,run:{...fixture.run,inputs:[args.value]}});
    const st=el('status');
    inputEl.value='新方向';el('guide-interrupt').click();await tick();
    check(st.textContent.includes('收尾后按新指令继续'),'中断引导状态文案不对：'+st.textContent);
    check(st.dataset.level==='info','中断引导状态不该标红：'+st.dataset.level);
    inputEl.value='另一方向';el('guide-send').click();await tick();
    check(st.textContent.includes('引导已接收')&&st.dataset.level==='info',
      '立即引导状态不该标红：'+st.textContent+' / '+st.dataset.level);
    // 真错误仍然要红
    setSessionStatus('请求失败','abcd5678');
    check(st.dataset.level==='error','错误状态应标红：'+st.dataset.level);
    // 切会话恢复状态时颜色也要跟着那一格走（以前只换了文字，颜色留在上一格）
    visit('b');visit('abcd5678');
    check(st.dataset.level==='error','切回带错误状态的会话应恢复红色：'+st.dataset.level);
    setSessionStatus('','abcd5678');
    api=savedApi;paneG.busy=false;syncSessionControls();
  }
  {
    // 技能面板：停用的技能带「已停用」小旗标但仍列着（能点回来）；
    // 详情面板里的按钮在「停用/启用」之间切，只读的外部技能也能停。
    const priorApi=api;
    const skillRows=[
      {name:'alpha-skill',directory:'alpha-skill',scope:'user',scope_label:'全局',
       description:'A',has_scripts:false,has_resources:false,file_count:1,size:10,
       editable:true,invalid:false,disabled:false,error:''},
      {name:'beta-skill',directory:'beta-skill',scope:'external',scope_label:'~/.claude',
       description:'B',has_scripts:false,has_resources:false,file_count:1,size:10,
       editable:false,invalid:false,disabled:true,error:''},
    ];
    const calls=[];
    api=async(path,body)=>{
      calls.push([path,body]);
      if(path==='/api/skills')return {ok:true,enabled:true,skills:skillRows,pending:[]};
      if(path.startsWith('/api/skills/detail')){
        const name=decodeURIComponent(path.split('name=')[1].split('&')[0]);
        const row=skillRows.find(r=>r.name===name);
        return {ok:true,skill:{...row,body:'# body',content:'',meta:{},files:[]}};
      }
      if(path==='/api/skills/disable'||path==='/api/skills/enable'){
        const row=skillRows.find(r=>r.name===body.name);
        row.disabled=path==='/api/skills/disable';
        return {ok:true,status:row.disabled?'disabled':'enabled',name:row.name,scope:row.scope,disabled:row.disabled};
      }
      throw Error(path);
    };
    await openSkillModal();
    const entries=[...document.querySelectorAll('#skill-list .skill-entry')];
    const beta=entries.find(e=>e.dataset.name==='beta-skill');
    check(!!beta&&beta.classList.contains('disabled')&&!!beta.querySelector('.flag.off'),
      '停用的技能没标记出来：'+(beta&&beta.outerHTML.slice(0,200)));
    const alpha=entries.find(e=>e.dataset.name==='alpha-skill');
    check(!!alpha&&!alpha.classList.contains('disabled')&&!alpha.querySelector('.flag.off'),
      '启用的技能不该带停用标记：'+(alpha&&alpha.outerHTML.slice(0,200)));
    // 只读（外部）技能：不能删也不能改，但能停用
    await openSkillDetail('beta-skill','external');
    check(skillDetailDeleteEl.hidden===true&&skillDetailSaveEl.hidden===true,
      '只读技能不该出现删除/保存按钮');
    check(skillDetailDisableEl.hidden===false&&skillDetailDisableEl.textContent==='启用',
      '停用技能详情里按钮文案不对：'+skillDetailDisableEl.textContent);
    check(skillDetailMetaEl.textContent.includes('已停用'),'详情没写已停用：'+skillDetailMetaEl.textContent);
    calls.length=0;
    await toggleSkillDisabled(currentSkill);
    const enableCall=calls.find(c=>c[0]==='/api/skills/enable');
    check(!!enableCall&&enableCall[1].name==='beta-skill'&&enableCall[1].scope==='external',
      '启用请求不对：'+JSON.stringify(calls.filter(c=>c[0].startsWith('/api/skills/'))));
    check(currentSkill.disabled===false&&skillDetailDisableEl.textContent==='停用',
      '启用后按钮没切成停用：'+skillDetailDisableEl.textContent);
    calls.length=0;
    await toggleSkillDisabled(currentSkill);
    const disableCall=calls.find(c=>c[0]==='/api/skills/disable');
    check(!!disableCall&&disableCall[1].name==='beta-skill','停用请求不对：'+JSON.stringify(calls));
    check(skillDetailStatusEl.textContent.includes('已停用'),'停用后没给状态反馈：'+skillDetailStatusEl.textContent);
    closeSkillModal();
    api=priorApi;
  }
  {
    // 工作区右键菜单的 git 区块 + 工作空间管理面板。
    const priorApi=api, priorList=workspaceList, priorRows=sessionRows, priorLoad=loadSessions;
    loadSessions=async()=>{};
    const gblock=el('workspace-git-block');
    // 看「真的画出来了没有」：只看 hidden 属性会被 `.session-menu button{display:block}`
    // 这种规则骗过去（属性标了但元素照样显示，菜单里所有项都露出来）。
    const shown=id=>{const b=el(id);return !!b && getComputedStyle(b).display!=='none';};
    workspaceList=[
      {workspace:'/tmp/plain',name:'plain',dir:'plain',pinned:false,git:{available:true,is_git:false}},
      {workspace:'/tmp/repo',name:'repo',dir:'repo',pinned:false,git:{available:true,is_git:true,branch:'main',repo_root:'/tmp/repo',worktree:false}},
      {workspace:'/tmp/wt',name:'wt',dir:'wt',pinned:false,git:{available:true,is_git:true,branch:'feat',repo_root:'/tmp/repo',worktree:true}},
    ];
    sessionRows=[];renderSessionRows();
    const headOf=path=>[...document.querySelectorAll('.session-workspace-head')].find(h=>h.title===path);
    const fireMenu=path=>headOf(path).dispatchEvent(new MouseEvent('contextmenu',{bubbles:true,clientX:20,clientY:20}));
    check(headOf('/tmp/repo').textContent.includes('⎇ main'),'组头缺少分支标记 '+headOf('/tmp/repo').textContent);
    check(headOf('/tmp/wt').textContent.includes('worktree'),'worktree 组头未标注');
    fireMenu('/tmp/plain');await tick();
    check(!el('workspace-menu').hidden && !gblock.hidden,'非仓库工作区没有 git 区块');
    check(shown('workspace-git-init')&&shown('workspace-git-clone'),'未初始化只该给初始化与拉取');
    check(!shown('workspace-git-manage')&&!shown('workspace-git-commit')&&!shown('workspace-git-push')&&!shown('workspace-git-worktree')&&!shown('workspace-git-worktrees'),'未初始化的仓库项不该出现');
    fireMenu('/tmp/repo');await tick();
    check(!shown('workspace-git-init')&&!shown('workspace-git-clone'),'已是仓库还显示初始化');
    check(shown('workspace-git-manage')&&shown('workspace-git-commit')&&shown('workspace-git-pull')&&shown('workspace-git-push')&&shown('workspace-git-branch')&&shown('workspace-git-worktree')&&shown('workspace-git-worktrees'),'仓库项缺失');
    const gitCalls=[];
    const statusFixture={ok:true,available:true,is_git:true,branch:'main',detached:false,repo_root:'/tmp/repo',worktree:false,upstream:'origin/main',ahead:1,behind:0,staged:1,unstaged:2,untracked:1,conflict:0,truncated:false,unborn:false,
      remote_url:'https://example.com/r.git',worktree_slot:'/home/u/.benben-agent/worktrees/repo-abc123',
      files:[{path:'a.txt',index:'M ',staged:true,unstaged:true,untracked:false,conflict:false},
             {path:'b.txt',index:'??',staged:false,unstaged:false,untracked:true,conflict:false}]};
    api=async(path,body)=>{gitCalls.push([path,body]);
      if(path==='/api/git/status')return statusFixture;
      if(path==='/api/git/branches')return {ok:true,branch:'main',detached:false,local:[{name:'main',upstream:'origin/main',subject:'',current:true},{name:'dev',upstream:'',subject:'',current:false}],remote:['origin/main','origin/feat']};
      if(path==='/api/git/worktrees')return {ok:true,worktrees_dir:'/home/u/.benben-agent/worktrees',root:'/tmp/repo',worktrees:[{path:'/tmp/repo',branch:'main',main:true,current:true,managed:false,exists:true},{path:'/home/u/.benben-agent/worktrees/repo-abc123/dev',branch:'dev',main:false,current:false,managed:true,exists:true}]};
      if(path==='/api/git/checkout')return {ok:true,branch:body.branch};
      if(path==='/api/git/worktree_add')return {ok:true,path:body.path,branch:body.branch};
      throw Error(path);};
    // 新建 worktree：默认路径来自后端给的 worktree_slot
    el('workspace-git-worktree').click();await tick();
    check(!el('wk-form-modal').hidden,'新建 worktree 弹窗未打开');
    const pathField=el('wk-form-fields').querySelector('input[data-key="path"]');
    check(pathField && pathField.value.startsWith('/home/u/.benben-agent/worktrees/repo-abc123/'),'worktree 默认路径不是配置目录 '+ (pathField&&pathField.value));
    // 起点分支是下拉（wkFormAsk 的 select 字段）：第一项是当前 HEAD，后面是本地分支
    const startSel=el('wk-form-fields').querySelector('select[data-key="start"]');
    check(startSel && startSel.options.length===3
      && startSel.options[0].textContent.includes('HEAD')
      && startSel.options[1].value==='main' && startSel.options[2].value==='dev',
      '新建 worktree 弹窗缺少起点分支下拉 '
      + (startSel ? [...startSel.options].map(o=>o.value).join(',') : '无'));
    // 填一个不存在的分支 + 选起点，提交时 worktree_add 带上 start
    el('wk-form-fields').querySelector('input[data-key="branch"]').value='wt-brand-new';
    startSel.value='dev';
    el('wk-form-ok').click();await tick();await tick();
    const addCall=gitCalls.filter(c=>c[0]==='/api/git/worktree_add').pop();
    check(addCall && addCall[1].branch==='wt-brand-new' && addCall[1].start==='dev',
      'worktree_add 没带上起点 start '+JSON.stringify(addCall&&addCall[1]));
    // 已存在的分支（dev 在上面的 worktree 列表里被占用…这里用 main 之外的重名分支）
    fireMenu('/tmp/repo');await tick();el('workspace-git-worktree').click();await tick();
    el('wk-form-fields').querySelector('input[data-key="branch"]').value='dev';
    el('wk-form-fields').querySelector('select[data-key="start"]').value='main';
    el('wk-form-ok').click();await tick();await tick();
    const addCall2=gitCalls.filter(c=>c[0]==='/api/git/worktree_add').pop();
    check(addCall2 && addCall2[1].branch==='dev' && !addCall2[1].start,
      '已有分支不该带起点 '+JSON.stringify(addCall2&&addCall2[1]));
    el('wk-form-cancel').click();
    // 切换分支：列出本地分支并支持新建
    fireMenu('/tmp/repo');await tick();el('workspace-git-branch').click();await tick();
    check(el('wk-form-list').querySelectorAll('input[type=radio]').length===2,'分支列表缺项');
    check(el('wk-form-fields').querySelector('input[data-key="branch"]'),'切分支缺少新建输入框');
    el('wk-form-cancel').click();
    // worktree 管理：列出所有 worktree + 关联会话，勾选批量删除
    {
      const wtCalls=[];
      api=async(path,body)=>{
        if(path==='/api/git/worktrees')return {ok:true,worktrees_dir:'/home/u/.benben-agent/worktrees',root:'/tmp/repo',worktrees:[
          {path:'/tmp/repo',branch:'main',main:true,current:true,managed:false,exists:true,
           sessions:[{uuid:'aaaa1111',title:'主分支会话',archived:false}]},
          {path:'/home/u/.benben-agent/worktrees/repo-abc123/feat-x1',branch:'feat/x1',main:false,current:false,managed:true,exists:true,
           sessions:[{uuid:'bbbb2222',title:'worktree 会话',archived:false}]},
          {path:'/home/u/.benben-agent/worktrees/repo-abc123/gone',branch:'gone',main:false,current:false,managed:true,exists:false,sessions:[]}]};
        if(path==='/api/git/worktree_purge'){wtCalls.push(body);return {ok:true,removed:body.paths,kept:[],removed_sessions:1};}
        throw Error(path);
      };
      const priorConfirm=askConfirm; askConfirm=async()=>true;
      fireMenu('/tmp/repo');await tick();el('workspace-git-worktrees').click();await tick();
      check(!el('wt-modal').hidden,'worktree 管理弹窗未打开');
      const rows=[...el('wt-list').querySelectorAll('input[type=checkbox]')];
      check(rows.length===3 && rows[0].disabled && !rows[1].disabled && !rows[2].disabled,
        'worktree 列表勾选框不对（主仓库应禁用）：'+JSON.stringify(rows.map(r=>[r.dataset.path,r.disabled])));
      check(el('wt-list').textContent.includes('主分支会话') && el('wt-list').textContent.includes('worktree 会话'),
        'worktree 列表没显示关联会话：'+el('wt-list').textContent.slice(0,200));
      check(el('wt-list').textContent.includes('目录已不存在'),'没标出目录已不存在');
      check(el('wt-sessions').checked && !el('wt-force').checked,'默认应勾「同时删除会话」、不勾强制');
      check(el('wt-delete').disabled,'没勾选 worktree 时删除按钮应禁用');
      // 勾选两个 worktree 后删除
      rows[1].checked=true; rows[1].dispatchEvent(new Event('change'));
      rows[2].checked=true; rows[2].dispatchEvent(new Event('change'));
      check(!el('wt-delete').disabled && el('wt-delete').textContent.includes('(2)'),
        '勾选后按钮文案/状态不对：'+el('wt-delete').textContent);
      el('wt-delete').click();await tick();await tick();
      check(wtCalls.length===1 && wtCalls[0].paths.length===2 && wtCalls[0].sessions===true
        && wtCalls[0].force===false && wtCalls[0].confirm===true,
        'worktree_purge 请求不对 '+JSON.stringify(wtCalls[0]));
      // 取消勾选「同时删除会话」
      fireMenu('/tmp/repo');await tick();el('workspace-git-worktrees').click();await tick();
      const rows2=[...el('wt-list').querySelectorAll('input[type=checkbox]')];
      rows2[1].checked=true; rows2[1].dispatchEvent(new Event('change'));
      el('wt-sessions').checked=false;
      el('wt-delete').click();await tick();await tick();
      check(wtCalls.length===2 && wtCalls[1].sessions===false,
        '取消「同时删除会话」后 sessions 应传 false '+JSON.stringify(wtCalls[1]));
      // 勾强制
      fireMenu('/tmp/repo');await tick();el('workspace-git-worktrees').click();await tick();
      const rows3=[...el('wt-list').querySelectorAll('input[type=checkbox]')];
      rows3[1].checked=true; rows3[1].dispatchEvent(new Event('change'));
      el('wt-force').checked=true;
      el('wt-delete').click();await tick();await tick();
      check(wtCalls.length===3 && wtCalls[2].force===true,
        '勾强制后 force 应传 true '+JSON.stringify(wtCalls[2]));
      el('wt-cancel').click();
      check(el('wt-modal').hidden,'关闭按钮没关掉弹窗');
      askConfirm=priorConfirm;
      api=async(path,body)=>{gitCalls.push([path,body]);
        if(path==='/api/git/status')return statusFixture;
        if(path==='/api/git/branches')return {ok:true,branch:'main',detached:false,local:[{name:'main',upstream:'origin/main',subject:'',current:true},{name:'dev',upstream:'',subject:'',current:false}],remote:['origin/main','origin/feat']};
        if(path==='/api/git/worktrees')return {ok:true,worktrees_dir:'/home/u/.benben-agent/worktrees',root:'/tmp/repo',worktrees:[{path:'/tmp/repo',branch:'main',main:true,current:true,managed:false,exists:true,sessions:[]},{path:'/home/u/.benben-agent/worktrees/repo-abc123/dev',branch:'dev',main:false,current:false,managed:true,exists:true,sessions:[]}]};
        if(path==='/api/git/checkout')return {ok:true,branch:body.branch};
        if(path==='/api/git/worktree_add')return {ok:true,path:body.path,branch:body.branch};
        throw Error(path);};
    }
    // 管理面板
    fireMenu('/tmp/repo');await tick();el('workspace-git-manage').click();await tick();
    check(!el('workspace-git-modal').hidden,'管理面板未打开');
    check(el('wsgit-overview').textContent.includes('分支 main') && el('wsgit-overview').textContent.includes('领先 1'),'概览未显示分支/领先落后 '+el('wsgit-overview').textContent);
    check(el('wsgit-overview').textContent.includes('改动 2'),'概览未显示改动数 '+el('wsgit-overview').textContent);
    check(el('wsgit-commit').querySelectorAll('input[data-path]').length===2,'提交区缺少文件勾选');
    check(el('wsgit-branches').textContent.includes('dev'),'分支区缺本地分支');
    check(el('wsgit-worktrees').textContent.includes('管理目录'),'worktree 区未标管理目录');
    check(el('wsgit-remote').textContent.includes('https://example.com/r.git'),'远端区未显示地址');
    // 远端区的克隆入口：点开先问地址与目标目录
    check([...el('wsgit-remote').querySelectorAll('button')].some(b=>b.textContent.includes('从远端地址拉取')),
      '管理面板缺少克隆入口');
    const cloneBtn=[...el('wsgit-remote').querySelectorAll('button')].find(b=>b.textContent.includes('从远端地址拉取'));
    cloneBtn.click();await tick();
    check(!el('wk-form-modal').hidden,'克隆弹窗未打开');
    const cloneFields=el('wk-form-fields');
    check(cloneFields.querySelector('input[data-key="url"]') && cloneFields.querySelector('input[data-key="target"]'),
      '克隆弹窗缺少地址/目标目录输入');
    check(cloneFields.querySelector('input[data-key="target"]').value==='/tmp/repo','克隆目标目录未预填当前工作区');
    el('wk-form-cancel').click();await tick();
    check(el('wk-form-modal').hidden,'取消后克隆弹窗没关');
    // 提交列表里的「查看差异」：打开单独的差异弹窗，逐行着色
    {
      const diffCalls=[];
      const savedApi=api;
      api=async(path,body)=>{
        if(path==='/api/git/diff'){diffCalls.push(body);
          return {ok:true,path:body.path,truncated:false,
            diff:'diff --git a/a.txt b/a.txt\nindex 111..222 100644\n--- a/a.txt\n+++ b/a.txt\n@@ -1 +1 @@\n-old\n+new\n'};}
        if(path==='/api/git/status')return statusFixture;
        if(path==='/api/git/branches')return {ok:true,branch:'main',detached:false,local:[],remote:[]};
        if(path==='/api/git/worktrees')return {ok:true,worktrees_dir:'',root:'/tmp/repo',worktrees:[]};
        throw Error(path);};
      const viewBtn=[...el('wsgit-commit').querySelectorAll('button')].find(b=>b.textContent.includes('查看差异'));
      check(!!viewBtn,'提交列表缺少「查看差异」按钮');
      viewBtn.click();await tick();await tick();
      check(diffCalls.length===1 && diffCalls[0].path==='a.txt' && diffCalls[0].staged===false,
        '查看差异请求不对 '+JSON.stringify(diffCalls));
      check(!el('diff-modal').hidden,'差异弹窗没打开');
      check(!el('wsgit-commit').querySelector('.wk-diff'),'不该再在列表里内联展开 diff');
      const lines=[...el('diff-body').querySelectorAll('.diff-line')];
      const cls=(text)=>lines.find(n=>n.textContent===text)?.className||'';
      check(el('diff-body').textContent.includes('+new') && el('diff-title').textContent.includes('a.txt'),
        '差异弹窗内容/标题不对：'+el('diff-title').textContent);
      check(cls('+new').includes('add') && cls('-old').includes('del'),
        '加减行没有分别着色：'+JSON.stringify([cls('+new'),cls('-old')]));
      check(cls('@@ -1 +1 @@').includes('hunk') && cls('diff --git a/a.txt b/a.txt').includes('meta'),
        '文件头或 @@ 行着色不对');
      const colors=new Set(['add','del','hunk'].map(k=>{
        const n=lines.find(x=>x.className.includes(k));
        return n?getComputedStyle(n).color:'';
      }));
      check(colors.size===3 && !colors.has(''),'三种行颜色没区分开：'+JSON.stringify([...colors]));
      el('diff-close').click();await tick();
      check(el('diff-modal').hidden,'关闭按钮没关掉差异弹窗');
      // 并排对比：同一个 diff 拆成左右两栏（左旧右新），删/增并到同一行
      {
        const splitCallsBefore=diffCalls.length;
        await openDiffModal('a.txt', false);
        check(diffCalls.length===splitCallsBefore+1,'打开差异应重新取一次');
        el('diff-mode').click();await tick();
        check(el('diff-body').classList.contains('split'),'切并排后没加 split 类');
        const rows=[...el('diff-body').querySelectorAll('.dsplit-row')];
        check(rows.length===1,'并排行数不对（删+增应并成一行）：'+rows.length);
        const codes=[...rows[0].querySelectorAll('.dsplit-code')];
        check(codes.length===2 && codes[0].textContent.includes('old')
          && codes[0].className.includes('del')
          && codes[1].textContent.includes('new') && codes[1].className.includes('add'),
          '并排没有把删/增并成左右一对：'+rows[0].textContent);
        const nums=[...rows[0].querySelectorAll('.dsplit-no')].map(n=>n.textContent);
        check(nums[0]==='1' && nums[1]==='1','并排行号不对 '+JSON.stringify(nums));
        check(el('diff-mode').textContent.includes('单列'),'并排时按钮应提示切回单列：'+el('diff-mode').textContent);
        check(diffCalls.length===splitCallsBefore+1,'切换视图不该再发请求');
        el('diff-mode').click();await tick();
        check(!el('diff-body').classList.contains('split')
          && el('diff-body').querySelectorAll('.diff-line').length>0,'切回单列没恢复');
        check(el('diff-mode').textContent.includes('并排'),'单列时按钮应提示切到并排');
        // 弹窗宽度跟着窗口走（不再写死 900px），窄屏也不横向溢出
        {
          const card=document.querySelector('#diff-modal .modal-card');
          const box=card.getBoundingClientRect();
          check(card.classList.contains('diff-card'),'差异弹窗缺 diff-card 类');
          check(box.width>=innerWidth*0.9 || innerWidth<500,
            '差异弹窗宽度没有跟窗口走：'+Math.round(box.width)+' / '+innerWidth);
          check(box.right<=innerWidth+1 && box.left>=-1,'差异弹窗横向溢出：'+JSON.stringify([box.left,box.right]));
          check(getComputedStyle(el('diff-body')).maxHeight==='none',
            '内容区不该有固定 max-height（应由 flex 撑满）');
        }
      }
      // 暂存区的文件：带 staged:true 再取一次
      api=async(path,body)=>{
        if(path==='/api/git/diff'){diffCalls.push(body);return {ok:true,path:body.path,diff:'@@ -1 +1 @@\n+x\n',truncated:false};}
        throw Error(path);};
      await openDiffModal('b.txt', true);
      const lastCall=diffCalls[diffCalls.length-1];
      check(lastCall.path==='b.txt' && lastCall.staged===true && el('diff-note').textContent.includes('已暂存'),
        '暂存区差异的请求/说明不对 '+JSON.stringify(lastCall));
      el('diff-modal').dispatchEvent(new MouseEvent('click',{bubbles:true}));
      check(el('diff-modal').hidden,'点遮罩没关掉差异弹窗');
      api=savedApi;
    }
    // 提交：只提交勾选的文件
    el('wsgit-commit').querySelectorAll('input[data-path]')[1].checked=false;
    el('wsgit-commit').querySelector('textarea').value='测试提交';
    api=async(path,body)=>{gitCalls.push([path,body]);
      if(path==='/api/git/commit')return {ok:true,commit:'abc1234',output:''};
      if(path==='/api/git/status')return statusFixture;
      if(path==='/api/git/branches')return {ok:true,branch:'main',detached:false,local:[],remote:[]};
      if(path==='/api/git/worktrees')return {ok:true,worktrees_dir:'',root:'/tmp/repo',worktrees:[]};
      throw Error(path);};
    [...el('wsgit-commit').querySelectorAll('button')].find(b=>b.textContent.includes('提交所选')).click();await tick();
    const commitCall=gitCalls.find(c=>c[0]==='/api/git/commit');
    check(commitCall && commitCall[1].paths.length===1 && commitCall[1].paths[0]==='a.txt' && commitCall[1].message==='测试提交','提交未按勾选发送 '+JSON.stringify(commitCall));
    // 未初始化态
    api=async(path)=>{if(path==='/api/git/status')return {ok:true,available:true,is_git:false,branch:'',files:[]};throw Error(path);};
    wsgitClose();await wsgitOpen('/tmp/plain');
    check(!el('wsgit-uninit').hidden && !el('wsgit-init').hidden && el('wsgit-body').hidden,'未初始化面板显示不对');
    wsgitClose();
    // 分支正被某个 worktree 检出：git 不让删也不让切（-D 同样不行）。
    // 界面要标出 worktree、不给「切换」，并把「删除」改成先移除 worktree。
    {
      const priorApi2=api, priorConfirm2=askConfirm;
      const calls2=[];
      const branchList={ok:true,branch:'main',detached:false,remote:[],
        local:[{name:'main',upstream:'origin/main',subject:'',current:true,worktree:'/tmp/repo'},
               {name:'wt-e5e91b4d',upstream:'',subject:'',current:false,
                worktree:'/home/u/.benben-agent/worktrees/repo-abc123/wt-e5e91b4d'},
               {name:'feature/clean',upstream:'',subject:'',current:false,worktree:''}]};
      api=async(path,body)=>{
        calls2.push([path,body]);
        if(path==='/api/git/status')return statusFixture;
        if(path==='/api/git/branches')return branchList;
        if(path==='/api/git/worktrees')return {ok:true,worktrees_dir:'/home/u/.benben-agent/worktrees',root:'/tmp/repo',worktrees:[]};
        if(path==='/api/git/worktree_remove')return {ok:true,path:body.path,out:''};
        if(path==='/api/git/branch_delete')return {ok:true,branch:body.branch,force:!!body.force};
        throw Error(path);};
      askConfirm=async()=>true;
      await wsgitOpen('/tmp/repo');await tick();await tick();
      const rows=[...el('wsgit-branches').querySelectorAll('.wk-row')];
      const wtRow=rows.find(r=>r.textContent.includes('wt-e5e91b4d'));
      const freeRow=rows.find(r=>r.textContent.includes('feature/clean'));
      check(!!wtRow && wtRow.textContent.includes('worktree'),
        'worktree 里的分支没标出来：'+(wtRow&&wtRow.textContent));
      check(![...wtRow.querySelectorAll('button')].some(b=>b.textContent.includes('切换')),
        '被 worktree 占用的分支不该给「切换」（git 会拒绝）：'+wtRow.textContent);
      check([...freeRow.querySelectorAll('button')].some(b=>b.textContent.includes('切换')),
        '普通分支应有「切换」按钮：'+freeRow.textContent);
      // 点删除：先弹确认（说明要先移除 worktree），再走 worktree_remove + branch_delete
      [...wtRow.querySelectorAll('button')].find(b=>b.textContent.includes('删除')).click();
      await tick();await tick();await tick();
      const order=calls2.filter(c=>c[0]==='/api/git/worktree_remove'||c[0]==='/api/git/branch_delete')
        .map(c=>c[0]);
      check(order[0]==='/api/git/worktree_remove' && order[1]==='/api/git/branch_delete',
        '删除被 worktree 占用的分支应先移除 worktree 再删分支：'+JSON.stringify(order));
      const removed=calls2.find(c=>c[0]==='/api/git/worktree_remove');
      check(removed && removed[1].path.includes('wt-e5e91b4d') && removed[1].confirm!==true,
        '移除 worktree 的请求不对：'+JSON.stringify(removed&&removed[1]));
      askConfirm=priorConfirm2; api=priorApi2;
      wsgitClose();
    }
    // git 写操作的结果弹窗：以前拉取/推送只在底栏闪一句就没了，
    // 现在必须把 git 自己的输出摆出来（而且失败也要弹）。
    {
      const priorApi3=api, priorConfirm3=askConfirm;
      const modal=el('git-result-modal');
      check(!!modal,'缺少 git 结果弹窗节点');
      // 前面的 worktree_purge / 提交用例已经把它弹出来过，先关掉再测本段。
      gitResultClose();
      check(modal.hidden,'gitResultClose() 没关掉结果框');
      const state=id=>{const b=el(id);return b?getComputedStyle(b).display!=='none':false;};
      api=async(path,body)=>{
        gitCalls.push([path,body]);
        if(path==='/api/git/status')return statusFixture;
        if(path==='/api/git/pull')return {ok:true,branch:'main',
          output:'Updating 1a2b3c4..9f8e7d6\nFast-forward\n a.txt | 2 +-\n 1 file changed, 1 insertion(+), 1 deletion(-)'};
        if(path==='/api/git/push')throw Error('fatal: 远端拒绝了推送（non-fast-forward）');
        if(path==='/api/git/stage')return {ok:true,paths:[],unstaged:false};
        if(path==='/api/git/branches')return {ok:true,branch:'main',detached:false,local:[],remote:[]};
        if(path==='/api/git/worktrees')return {ok:true,worktrees_dir:'',root:'/tmp/repo',worktrees:[]};
        throw Error(path);};
      // 拉取成功：弹窗里要有「成功」+ git 原文（Fast-forward 那几行）
      fireMenu('/tmp/repo');await tick();
      el('workspace-git-pull').click();await tick();await tick();await tick();
      check(!modal.hidden && state('git-result-modal'),'拉取后没弹结果框：hidden='+modal.hidden+' display='+getComputedStyle(modal).display);
      check(el('git-result-title').textContent.includes('拉取') && el('git-result-title').textContent.includes('成功'),
        '结果框标题不对：'+el('git-result-title').textContent);
      check(el('git-result-summary').textContent.includes('拉取完成') && el('git-result-summary').textContent.includes('main'),
        '结果框摘要没有分支名：'+el('git-result-summary').textContent);
      check(el('git-result-output').textContent.includes('Fast-forward')
        && el('git-result-output').textContent.includes('1 file changed'),
        '结果框没显示 git 输出：'+el('git-result-output').textContent);
      check(el('git-result-where').textContent==='/tmp/repo','结果框没写明是哪个工作区：'+el('git-result-where').textContent);
      // 「知道了」关掉
      el('git-result-ok').click();
      check(modal.hidden,'「知道了」没关掉结果框');
      // 推送失败：也要弹，而且标题写失败、输出是 git 的报错
      fireMenu('/tmp/repo');await tick();
      el('workspace-git-push').click();await tick();await tick();await tick();
      check(!modal.hidden && state('git-result-modal'),'推送失败后没弹结果框');
      check(el('git-result-title').textContent.includes('推送') && el('git-result-title').textContent.includes('失败'),
        '失败时标题没写「失败」：'+el('git-result-title').textContent);
      check(el('git-result-output').textContent.includes('non-fast-forward'),
        '失败时没显示 git 的报错原文：'+el('git-result-output').textContent);
      check(el('git-result-copy').disabled===false,'有输出时「复制输出」应可用');
      // 动作名映射：写操作的标题不能漏成英文 action 名
      {
        const names=['pull','push','commit','checkout','discard','stage','init','clone',
                     'remote','branch_delete','worktree_add','worktree_remove','worktree_purge'];
        const missing=names.filter(n=>gitActionTitle(n)===n);
        check(!missing.length,'这些 git 操作没有中文标题：'+missing.join(','));
      }
      // ESC 关掉
      document.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',bubbles:true}));
      check(modal.hidden,'ESC 没关掉结果框');
      // 结果框压在「工作空间管理」上时，ESC 只关最上面那层，别把面板也关掉
      {
        const savedApi4=api;
        api=async(path,body)=>{
          if(path==='/api/git/status')return statusFixture;
          if(path==='/api/git/branches')return {ok:true,branch:'main',detached:false,local:[],remote:[]};
          if(path==='/api/git/worktrees')return {ok:true,worktrees_dir:'',root:'/tmp/repo',worktrees:[]};
          if(path==='/api/git/stage')return {ok:true,paths:[],unstaged:false};
          throw Error(path);};
        await wsgitOpen('/tmp/repo');await tick();await tick();await tick();
        check(!el('workspace-git-modal').hidden,'工作空间管理面板没打开');
        gitResultShow({title:'暂存',ok:true,summary:'已全部暂存',output:'',workspace:'/tmp/repo'});
        check(!modal.hidden,'结果框没弹出来');
        document.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',bubbles:true}));
        check(modal.hidden && !el('workspace-git-modal').hidden,
          'ESC 应只关最上层结果框，不该连面板一起关：modal='+modal.hidden+' panel='+el('workspace-git-modal').hidden);
        wsgitClose();
        api=savedApi4;
      }
      // 暂存是「点一下就看得出结果」的，不该弹框打扰
      el('git-result-modal').hidden=true;
      api=async(path,body)=>{
        if(path==='/api/git/status')return {...statusFixture,staged:0,files:[{path:'a.txt',index:' M',staged:false,unstaged:true,untracked:false,conflict:false}]};
        if(path==='/api/git/stage')return {ok:true,paths:[],unstaged:false};
        if(path==='/api/git/branches')return {ok:true,branch:'main',detached:false,local:[],remote:[]};
        if(path==='/api/git/worktrees')return {ok:true,worktrees_dir:'',root:'/tmp/repo',worktrees:[]};
        throw Error(path);};
      await wsgitOpen('/tmp/repo');await tick();await tick();await tick();
      const stageBtn=[...el('wsgit-overview').querySelectorAll('button')].find(b=>b.textContent.includes('全部暂存'));
      check(!!stageBtn,'找不到「全部暂存」按钮：'+el('wsgit-overview').textContent.slice(0,120));
      if(stageBtn){stageBtn.click();await tick();await tick();}
      check(modal.hidden,'暂存这种小操作不该弹结果框');
      wsgitClose();
      askConfirm=priorConfirm3; api=priorApi3;
    }
    // 任务中心 git 行 + 回合历史里的分支记录
    api=async(path,body)=>{gitCalls.push([path,body]);
      if(path==='/api/git/status')return {...statusFixture,workspace:'/tmp/repo'};
      if(path==='/api/git/branches')return {ok:true,branch:'main',detached:false,local:[],remote:[]};
      if(path==='/api/git/worktrees')return {ok:true,worktrees_dir:'',root:'/tmp/repo',worktrees:[]};
      throw Error(path);};
    const gitTasks={...fixture,git:{...statusFixture,workspace:'/tmp/repo'},
      run:{...fixture.run,turn:'r9',live:false,git_start:{branch:'main',changes:1,worktree:false},
           git_end:{branch:'dev',changes:3,worktree:true}}};
    api=async(path,body)=>{gitCalls.push([path,body]);
      if(path==='/api/tasks')return gitTasks;
      if(path==='/api/git/status')return {...statusFixture,workspace:'/tmp/repo'};
      if(path==='/api/git/branches')return {ok:true,branch:'main',detached:false,local:[],remote:[]};
      if(path==='/api/git/worktrees')return {ok:true,worktrees_dir:'',root:'/tmp/repo',worktrees:[]};
      throw Error(path);};
    tcShow(0,false);await tcLoad('abcd5678');
    check(!el('tc-git').hidden && el('tc-git').textContent.includes('⎇ main') && el('tc-git').textContent.includes('改动 2'),'任务中心 git 行未渲染 '+el('tc-git').textContent);
    check(el('tc-git').textContent.includes('1 已暂存') && el('tc-git').textContent.includes('领先 1'),'任务中心 git 行缺少暂存/领先信息');
    tcShow(3,false);await tick();
    // 「运行」页已并进头部常驻摘要：本轮的起止分支记录现在在摘要里。
    check(el('tc-summary').textContent.includes('本轮 分支 main（改动 1） → 分支 dev（改动 3） · worktree'),
      '摘要缺少本轮分支记录 '+el('tc-summary').textContent.slice(0,200));
    // 非仓库会话：那一行不显示
    api=async(path)=>{if(path==='/api/tasks')return {...fixture,git:{available:true,is_git:false,workspace:'/tmp/plain'}};throw Error(path);};
    await tcLoad('abcd5678');
    check(el('tc-git').hidden,'非仓库会话不该显示 git 行');
    tcShow(0,false);
    // 新建会话：勾选「在新 worktree 里工作」
    workspaceList=[];
    newSessionWorktreeReset();
    api=async(path,body)=>{gitCalls.push([path,body]);
      if(path==='/api/git/status')return body.workspace==='/tmp/plain'
        ? {ok:true,available:true,is_git:false,workspace:body.workspace}
        : {...statusFixture,workspace:body.workspace};
      throw Error(path);};
    newSessionWorkspaceEl.value='/tmp/repo';
    await newSessionWorktreeRefresh();
    check(!el('new-session-worktree-row').hidden,'仓库工作区应给出 worktree 选项');
    check(el('new-session-worktree-fields').hidden && !newSessionWorktreeChoice(),'没勾选不该有选择项');
    el('new-session-worktree').checked=true;
    newSessionWorktreeSync();
    check(!el('new-session-worktree-fields').hidden,'勾选后应显示分支输入');
    // 这个仓库还没有任何 worktree：复用下拉整个藏起来，不白占一行。
    check(el('new-session-worktree-pick').hidden,'没有已有 worktree 时不该露出复用下拉');
    const suggested=el('new-session-branch').value;
    check(/^wt-[0-9a-f]{8}$/.test(suggested),'默认分支名应为 wt-<8位>：'+suggested);
    check(el('new-session-worktree-note').textContent.includes('/home/u/.benben-agent/worktrees/repo-abc123/'),'worktree 预览路径不是配置目录 '+el('new-session-worktree-note').textContent);
    const wtChoice=newSessionWorktreeChoice();
    check(wtChoice && wtChoice.branch===suggested,'worktree 选择项不对 '+JSON.stringify(wtChoice));
    // 目录可手选：留空＝默认（不传 path），填了/浏览选了就一定带上。
    check(!wtChoice.path,'没选目录时不该带 path '+JSON.stringify(wtChoice));
    check(!el('new-session-wt-path-row').hidden,'新建 worktree 时应露出目录输入');
    el('new-session-wt-path').value='/tmp/wt/custom dir';
    newSessionWorktreeSync();
    check(newSessionWorktreeChoice().path==='/tmp/wt/custom dir',
      '手填的 worktree 目录没进 choice '+JSON.stringify(newSessionWorktreeChoice()));
    check(el('new-session-worktree-note').textContent.includes('/tmp/wt/custom dir'),
      '预览没跟着手选目录走：'+el('new-session-worktree-note').textContent);
    // 「浏览…」用的是添加工作区那套目录选择器（同一个弹窗、同一套接口）。
    {
      const savedApi0=api;
      const browseCalls=[];
      api=async(url,body)=>{
        browseCalls.push([url,body]);
        if(url!=='/api/workspace/browse')throw Error(url);
        return {path:'/tmp/wt/custom dir',parent:'/tmp/wt',dirs:[]};
      };
      el('new-session-wt-browse').click();
      await tick();await tick();
      check(!el('folder-browser-modal').hidden && !el('workspace-browser').hidden
        && browseCalls.length===1 && browseCalls[0][1].path==='/tmp/wt/custom dir',
        'worktree 目录没有复用目录选择器：'+JSON.stringify(browseCalls));
      check(el('folder-browser-title').textContent.includes('worktree'),
        '选择器标题没说明在选什么：'+el('folder-browser-title').textContent);
      el('workspace-browser-pick').click();
      check(el('folder-browser-modal').hidden && el('new-session-wt-path').value==='/tmp/wt/custom dir',
        '选择器回填 worktree 目录失败：'+el('new-session-wt-path').value);
      // 取消/关闭：不回填，输入框保持原样。
      el('new-session-wt-path').value='';
      el('new-session-wt-browse').click();
      await tick();await tick();
      el('folder-browser-cancel').click();
      check(el('folder-browser-modal').hidden && el('new-session-wt-path').value===''
        && !newSessionWorktreeChoice().path,'取消选择器不该回填目录');
      api=savedApi0;
      newSessionWorktreeSync();
      check(/worktrees\/repo-abc123\//.test(el('new-session-worktree-note').textContent)
        && !newSessionWorktreeChoice().path,'清空目录后应回到默认预览');
    }
    // 已有分支列表进下拉：当前分支/已被 worktree 占用的选项禁用；
    // 选一条就检出它（不带起点），选「新建分支…」才用输入框 + 起点下拉。
    {
      const bStatus=async(path,body)=>{
        if(path==='/api/git/status')return {...statusFixture,workspace:body.workspace};
        if(path==='/api/git/branches')return {ok:true,branch:'main',detached:false,local:[
          {name:'main',upstream:'origin/main',subject:'',current:true},
          {name:'dev',upstream:'',subject:'',current:false},
          {name:'busy',upstream:'',subject:'',current:false}],remote:[]};
        if(path==='/api/git/worktrees')return {ok:true,worktrees_dir:'/home/u/.benben-agent/worktrees',root:'/tmp/repo',worktrees:[
          {path:'/tmp/repo',branch:'main',main:true,current:true,managed:false,exists:true,sessions:[]},
          {path:'/home/u/.benben-agent/worktrees/repo-abc123/busy',branch:'busy',main:false,current:false,managed:true,exists:true,sessions:[]}]};
        throw Error(path);
      };
      const savedApi2=api;
      api=bStatus;
      newSessionWorkspaceEl.value='/tmp/repo';
      await newSessionWorktreeRefresh();
      el('new-session-worktree').checked=true;
      newSessionWorktreeSync();
      const opts=[...el('new-session-branch-pick').options];
      check(opts.map(o=>o.value).join(',')==='' + ',main,dev,busy',
        '分支下拉项不对：'+opts.map(o=>o.value).join(','));
      check(opts.find(o=>o.value==='main').disabled && opts.find(o=>o.value==='busy').disabled
        && !opts.find(o=>o.value==='dev').disabled,
        '当前分支/已占用分支应禁用');
      // 已存在的 worktree 单独一个下拉：选中直接复用它（不新建，也不检出）。
      {
        const pick=el('new-session-worktree-pick');
        const wtOpts=[...pick.options].map(o=>o.value);
        check(!pick.hidden && wtOpts.join(',')==='' + ',/home/u/.benben-agent/worktrees/repo-abc123/busy',
          '已有 worktree 下拉项不对（主仓库不该出现）：'+wtOpts.join(','));
        pick.value='/home/u/.benben-agent/worktrees/repo-abc123/busy';
        pick.dispatchEvent(new Event('change'));
        const reuseChoice=newSessionWorktreeChoice();
        check(reuseChoice && reuseChoice.reuse==='/home/u/.benben-agent/worktrees/repo-abc123/busy'
          && reuseChoice.branch==='busy' && !reuseChoice.start,
          '复用 worktree 的 choice 不对 '+JSON.stringify(reuseChoice));
        check(el('new-session-branch').hidden && el('new-session-branch-pick').hidden
          && el('new-session-branch-start').hidden,
          '选已有 worktree 时不该还显示分支相关的输入');
        check(el('new-session-worktree-note').textContent.includes('已有 worktree')
          && el('new-session-worktree-note').textContent.includes('repo-abc123/busy'),
          '复用提示不对：'+el('new-session-worktree-note').textContent);
        // 选回「新建 worktree…」：分支相关又回来
        pick.value='';
        pick.dispatchEvent(new Event('change'));
        check(!el('new-session-branch-pick').hidden && !el('new-session-branch').hidden,
          '选回新建 worktree 后分支输入没恢复');
      }
      // 选已有分支：名字输入框和起点都收起来，choice 只带 branch
      el('new-session-branch-pick').value='dev';
      el('new-session-branch-pick').dispatchEvent(new Event('change'));
      newSessionWorktreeSync();
      check(el('new-session-branch').hidden && el('new-session-branch-start').hidden,
        '选已有分支时不该还显示名字/起点输入');
      const devChoice=newSessionWorktreeChoice();
      check(devChoice && devChoice.branch==='dev' && !devChoice.start,
        '选已有分支的 choice 不对 '+JSON.stringify(devChoice));
      // 回到「新建分支…」：名字框和起点下拉都出现，且起点含本地分支
      el('new-session-branch-pick').value='';
      el('new-session-branch-pick').dispatchEvent(new Event('change'));
      newSessionWorktreeSync();
      check(!el('new-session-branch').hidden && !el('new-session-branch-start').hidden,
        '新建分支时名字/起点输入应可见');
      const startOpts=[...el('new-session-branch-start').options].map(o=>o.value);
      check(startOpts.join(',')==='' + ',main,dev,busy', '起点下拉项不对：'+startOpts.join(','));
      el('new-session-branch-start').value='dev';
      el('new-session-branch-start').dispatchEvent(new Event('change'));
      const nameNow=el('new-session-branch').value;
      newSessionWorktreeSync();
      const newChoice=newSessionWorktreeChoice();
      check(newChoice && newChoice.branch===nameNow && newChoice.start==='dev',
        '新建分支的 choice 应带起点：'+JSON.stringify(newChoice));
      // 手打的名字刚好是已有分支：不带起点（后端会拒绝已存在+起点）
      el('new-session-branch').value='dev';
      newSessionWorktreeSync();
      check(!newSessionWorktreeChoice().start,'已有分支不该带起点 '+JSON.stringify(newSessionWorktreeChoice()));
      api=savedApi2;
      el('new-session-branch-pick').value='';
      el('new-session-branch-start').value='';
      el('new-session-branch').value='wt-aaaaaaaa';
      newSessionWorktreeSync();
    }
    // 非仓库工作区：选项消失，选择项为空
    newSessionWorkspaceEl.value='/tmp/plain';
    await newSessionWorktreeRefresh();
    check(el('new-session-worktree-row').hidden && !newSessionWorktreeChoice(),'非仓库工作区不该给 worktree 选项');
    // 提交时带上 worktree 参数
    const newBodies=[];
    api=async(path,body)=>{newBodies.push([path,body]);
      if(path==='/api/git/status')return {...statusFixture,workspace:body.workspace};
      if(path==='/api/git/branches')return {ok:true,branch:'main',detached:false,local:[
        {name:'main',upstream:'origin/main',subject:'',current:true},
        {name:'dev',upstream:'',subject:'',current:false}],remote:[]};
      if(path==='/api/git/worktrees')return {ok:true,worktrees_dir:'/home/u/.benben-agent/worktrees',root:'/tmp/repo',worktrees:[
        {path:'/tmp/repo',branch:'main',main:true,current:true,managed:false,exists:true,sessions:[]}]};
      if(path==='/api/workspace/register')return {ok:true};
      if(path==='/api/new')return {session:'abcd5678',workspace:'/home/u/.benben-agent/worktrees/repo-abc123/'+wkBranchSlug(body.worktree&&body.worktree.branch||'')};
      throw Error(path);};
    newSessionWorkspaceEl.value='/tmp/repo';
    await newSessionWorktreeRefresh();
    el('new-session-worktree').checked=true;
    newSessionBranchEl.value='feat/x1';
    // 新建分支 + 指定起点：/api/new 的 worktree 里要带上 start
    el('new-session-branch-start').value='dev';
    el('new-session-branch-start').dispatchEvent(new Event('change'));
    newSessionWorktreeSync();
    await newSession('/tmp/repo',true,'',newSessionWorktreeChoice());
    const newBody=newBodies.find(c=>c[0]==='/api/new');
    check(newBody && newBody[1].worktree && newBody[1].worktree.branch==='feat/x1','/api/new 未带上 worktree 参数 '+JSON.stringify(newBody));
    check(newBody[1].worktree.start==='dev','/api/new 未带上起点 start '+JSON.stringify(newBody[1].worktree));
    check(!('path' in newBody[1].worktree),'没选目录时不该带 path：'+JSON.stringify(newBody[1].worktree));
    check(currentWorkspace.includes('/worktrees/repo-abc123/feat-x1'),'新会话工作目录没切到 worktree：'+currentWorkspace);
    // 手选了目录：/api/new 的 worktree 里要带上 path（服务端按它建）。
    {
      newSessionWorkspaceEl.value='/tmp/repo';
      await newSessionWorktreeRefresh();
      el('new-session-worktree').checked=true;
      el('new-session-branch-pick').value='';
      el('new-session-branch-pick').dispatchEvent(new Event('change'));
      el('new-session-branch').value='feat/x2';
      el('new-session-wt-path').value='/tmp/mywts/x2';
      newSessionWorktreeSync();
      await newSession('/tmp/repo',true,'',newSessionWorktreeChoice());
      const customBody=[...newBodies].reverse().find(c=>c[0]==='/api/new');
      check(customBody && customBody[1].worktree && customBody[1].worktree.branch==='feat/x2'
        && customBody[1].worktree.path==='/tmp/mywts/x2',
        '手选的 worktree 目录没传给 /api/new：'+JSON.stringify(customBody));
      el('new-session-wt-path').value='';
    }
    // 复用已存在的 worktree：/api/new 只带 workspace（那个 worktree 目录），
    // 不带 worktree 字段（不是要新建），也不把 worktree 目录登记成独立工作区。
    {
      const reuseBodies=[];
      const reusePath='/home/u/.benben-agent/worktrees/repo-abc123/busy';
      api=async(path,body)=>{reuseBodies.push([path,body]);
        if(path==='/api/git/status')return {...statusFixture,workspace:body.workspace};
        if(path==='/api/git/branches')return {ok:true,branch:'main',detached:false,local:[
          {name:'main',upstream:'',subject:'',current:true},
          {name:'busy',upstream:'',subject:'',current:false}],remote:[]};
        if(path==='/api/git/worktrees')return {ok:true,worktrees_dir:'/home/u/.benben-agent/worktrees',root:'/tmp/repo',worktrees:[
          {path:'/tmp/repo',branch:'main',main:true,current:true,managed:false,exists:true,sessions:[]},
          {path:reusePath,branch:'busy',main:false,current:false,managed:true,exists:true,sessions:[]}]};
        if(path==='/api/workspace/register')return {ok:true};
        if(path==='/api/new')return {session:'abcd5678',workspace:body.workspace};
        throw Error(path);};
      newSessionWorkspaceEl.value='/tmp/repo';
      await newSessionWorktreeRefresh();
      el('new-session-worktree').checked=true;
      el('new-session-worktree-pick').value=reusePath;
      el('new-session-worktree-pick').dispatchEvent(new Event('change'));
      // 复用已有 worktree 时不用再填目录（也不该出现）。
      check(el('new-session-wt-path-row').hidden,'复用已有 worktree 时不该还要求填目录');
      await newSession('/tmp/repo',true,'',newSessionWorktreeChoice());
      const reuseBody=reuseBodies.find(c=>c[0]==='/api/new');
      check(reuseBody && reuseBody[1].workspace===reusePath,
        '复用已有 worktree 时 /api/new 的 workspace 应是那个目录：'+JSON.stringify(reuseBody));
      check(!reuseBody[1].worktree,'复用已有 worktree 不该再要求新建：'+JSON.stringify(reuseBody[1]));
      const registered=reuseBodies.filter(c=>c[0]==='/api/workspace/register').map(c=>c[1].workspace);
      check(!registered.includes(reusePath),'worktree 目录不该被登记成独立工作区：'+JSON.stringify(registered));
      check(currentWorkspace===reusePath,'新会话工作目录没落到复用的 worktree：'+currentWorkspace);
    }
    api=priorApi;workspaceList=priorList;sessionRows=priorRows;loadSessions=priorLoad;renderSessionRows();
  }
  {
    // worktree 会话归到仓库那一组（侧栏只一个组），行上有分支 chip；
    // 删除工作区时弹出多选，默认勾选所有 worktree，用户可以取消勾选。
    const priorApi=api, priorList=workspaceList, priorRows=sessionRows, priorLoad=loadSessions;
    const priorCounts=workspaceSessionCounts;
    loadSessions=async()=>{};
    workspaceList=[{workspace:'/tmp/repo',name:'repo',dir:'repo',pinned:false,
      git:{available:true,is_git:true,branch:'main',repo_root:'/tmp/repo',worktree:false}}];
    sessionRows=[
      {uuid:'s1',title:'主分支会话',workspace:'/tmp/repo',workspace_group:'/tmp/repo',
       workspace_name:'repo',workspace_group_name:'repo',worktree_branch:'',
       workspace_branch:'main',workspace_detached:false},
      {uuid:'s2',title:'worktree 会话',workspace:'/tmp/wt',workspace_group:'/tmp/repo',
       workspace_name:'wt',workspace_group_name:'repo',worktree_branch:'feat/x1',
       workspace_branch:'feat/x1',workspace_detached:false},
      {uuid:'s3',title:'不在仓库的会话',workspace:'/tmp/plain',workspace_group:'/tmp/plain',
       workspace_name:'plain',workspace_group_name:'plain',worktree_branch:'',
       workspace_branch:'',workspace_detached:false},
    ];
    renderSessionRows();
    const heads=[...document.querySelectorAll('.session-workspace-head')];
    // 组按名字排序：「/tmp/plain」在「/tmp/repo」前；两个 worktree 会话都在 repo 组里。
    check(heads.length===2 && heads.map(h=>h.title).join(',')==='/tmp/plain,/tmp/repo',
      'worktree 会话没归到仓库组：'+heads.map(h=>h.title).join(','));
    const chips=[...document.querySelectorAll('.session .branch-chip')];
    // 组头已经挂了 `⎇ main`，主分支会话行里不再重复这个标签（省 44px 给标题）；
    // worktree 会话跟组头不是同一个目录，必须标，但只写分支名——「· worktree」
    // 四个字靠 worktree-chip 的胶囊底色代替。
    check(chips.length===1
      && chips[0].textContent==='⎇ feat/x1' && chips[0].classList.contains('worktree-chip')
      && (chips[0].title||'').includes('worktree'),
      'worktree 会话的分支 chip 不对（主分支会话不该重复组头的分支）：'
      +chips.map(c=>c.className+':'+c.textContent).join(' | '));
    check(document.querySelectorAll('.session').length===3 && chips.length===1,
      '不是 git 仓库的会话、以及和组头同分支的会话都不该有分支 chip：'
      +document.querySelectorAll('.session').length+' 行 / '+chips.length+' 个 chip');
    // 分支和组头不一致时必须标出来，否则看不出这条不在主分支上。
    {
      const savedRows=sessionRows;
      sessionRows=[{uuid:'s4',title:'别的分支上的会话',workspace:'/tmp/repo',workspace_group:'/tmp/repo',
        workspace_name:'repo',workspace_group_name:'repo',worktree_branch:'',
        workspace_branch:'feat/side',workspace_detached:false}];
      renderSessionRows();
      const other=[...document.querySelectorAll('.session .branch-chip')];
      check(other.length===1 && other[0].textContent==='⎇ feat/side' && !other[0].classList.contains('worktree-chip'),
        '分支跟组头不一致时没标出来：'+other.map(c=>c.textContent).join(' | '));
      // 置顶区没有组头可参照，标出来才对。
      sessionRows=[{uuid:'s5',title:'置顶的会话',workspace:'/tmp/repo',workspace_group:'/tmp/repo',
        workspace_name:'repo',workspace_group_name:'repo',worktree_branch:'',
        workspace_branch:'main',workspace_detached:false,pinned:true}];
      renderSessionRows();
      const pinChip=[...document.querySelectorAll('.session .branch-chip')];
      check(pinChip.length===1 && pinChip[0].textContent==='⎇ main',
        '置顶区（没有组头）的会话该带分支 chip：'+pinChip.map(c=>c.textContent).join(' | '));
      sessionRows=savedRows;
      renderSessionRows();
    }
    // 删除工作区：多选弹窗，默认全选 worktree
    workspaceSessionCounts={'/tmp/repo':1,'/tmp/wt':1};
    const calls=[]; let deleted=null;
    api=async(path,body)=>{
      calls.push([path,body]);
      if(path==='/api/git/worktrees')return {ok:true,worktrees:[
        {path:'/tmp/repo',branch:'main',main:true},
        {path:'/tmp/wt',branch:'feat/x1',main:false}]};
      if(path==='/api/workspace/delete'){deleted=body;return {ok:true,removed_sessions:2,worktrees_removed:['/tmp/wt'],worktrees_kept:[]};}
      throw Error(path);
    };
    const head=()=>document.querySelector('.session-workspace-head[title="/tmp/repo"]');
    const openMenu=async()=>{head().dispatchEvent(new MouseEvent('contextmenu',{bubbles:true,clientX:20,clientY:20}));await tick();};
    await openMenu();el('workspace-delete').click();await tick();
    const boxes=[...el('prompt-choices').querySelectorAll('input[type=checkbox]')];
    check(!el('prompt-choices').hidden && boxes.length===1 && boxes[0].checked
      && boxes[0].value==='/tmp/wt','删除弹窗未列出 worktree 或没默认勾选 '+JSON.stringify(boxes.map(b=>[b.value,b.checked])));
    el('prompt-ok').click();await tick();await tick();
    check(deleted && Array.isArray(deleted.worktrees) && deleted.worktrees.join(',')==='/tmp/wt',
      '默认应把所有 worktree 一起删：'+JSON.stringify(deleted&&deleted.worktrees));
    // 取消勾选：只删工作区本身，worktree 留着
    deleted=null;
    await openMenu();el('workspace-delete').click();await tick();
    const box2=[...el('prompt-choices').querySelectorAll('input[type=checkbox]')][0];
    check(box2 && box2.checked,'第二次弹窗同样默认勾选');
    box2.checked=false;
    el('prompt-ok').click();await tick();await tick();
    check(deleted && Array.isArray(deleted.worktrees) && deleted.worktrees.length===0,
      '取消勾选后不该删 worktree：'+JSON.stringify(deleted&&deleted.worktrees));
    // 弹窗里取消：什么都不发
    deleted=null;
    await openMenu();el('workspace-delete').click();await tick();
    el('prompt-cancel').click();await tick();await tick();
    check(deleted===null,'取消弹窗后仍发了删除请求');
    api=priorApi;workspaceList=priorList;sessionRows=priorRows;loadSessions=priorLoad;
    workspaceSessionCounts=priorCounts;renderSessionRows();
  }
  {
    // 侧栏几何：日期分组标题和「置顶」同级同规格；底部一行三个控件同高、
    // 且不许折行（折行后第一行只剩一个按钮，看着像坏了）；底部只留一条分隔线。
    const priorRows=sessionRows;
    // 前面的用例可能把侧栏收起来了（宽度 0），量几何之前先展开。
    const appEl=el('app');
    const wasCollapsed=appEl.classList.contains('sidebar-collapsed') || appEl.classList.contains('sidebar-hidden');
    if (wasCollapsed) {
      setSidebarCollapsed(false, false);
      await new Promise(r=>setTimeout(r,320));   // 侧栏宽度有 0.18s 过渡
    }
    loadSessions=async()=>{};
    workspaceList=[{workspace:'/tmp/repo',name:'repo',dir:'repo',pinned:true,
      git:{available:true,is_git:true,branch:'main',repo_root:'/tmp/repo',worktree:false}}];
    sessionRows=[
      {uuid:'g1',title:'置顶的会话',workspace:'/tmp/repo',workspace_group:'/tmp/repo',
       workspace_name:'repo',workspace_group_name:'repo',worktree_branch:'',
       workspace_branch:'main',workspace_detached:false,pinned:true,mtime:1,date:'20261219',count:1,size:100},
      {uuid:'g2',title:'十二个字的中文会话标题测试',workspace:'/tmp/repo',workspace_group:'/tmp/repo',
       workspace_name:'repo',workspace_group_name:'repo',worktree_branch:'',
       workspace_branch:'main',workspace_detached:false,mtime:1,date:'20261219',count:1,size:100},
    ];
    renderSessionRows();
    const pinHead=[...document.querySelectorAll('.session-group')].find(n=>n.textContent.trim()==='置顶');
    const dateHead=document.querySelector('.session-date');
    if (pinHead && dateHead) {
      const a=getComputedStyle(pinHead), b=getComputedStyle(dateHead);
      check(a.fontSize===b.fontSize && a.fontWeight===b.fontWeight,
        '日期分组标题和「置顶」的规格不一致：'+a.fontSize+'/'+a.fontWeight+' vs '+b.fontSize+'/'+b.fontWeight);
    }
    const subbar=document.querySelector('.side-subbar');
    const parts=[...subbar.querySelectorAll('button, label')];
    const heights=parts.map(n=>Math.round(n.getBoundingClientRect().height));
    // 桌面 26px；窄屏抬到 36px 做触控目标（手指点 26px 高会点错）。
    const subbarH = innerWidth <= 760 ? 36 : 26;
    check(heights.length===3 && heights.every(h=>h===subbarH),
      '底部第一行三个控件高度不一致（期望 '+subbarH+'）：'+JSON.stringify(heights));
    const rows=new Set(parts.map(n=>Math.round(n.getBoundingClientRect().top)));
    check(rows.size===1,'底部第一行折行了（按钮不在同一水平线上）：'
      +JSON.stringify(parts.map(n=>[n.textContent.trim(),Math.round(n.getBoundingClientRect().top),Math.round(n.getBoundingClientRect().width)]))
      +' 行宽='+Math.round(subbar.clientWidth)+' 侧栏='+Math.round(document.querySelector('aside').getBoundingClientRect().width)
      +' gap='+getComputedStyle(subbar).gap+' fs='+getComputedStyle(parts[0]).fontSize);
    const subCS=getComputedStyle(subbar), barCS=getComputedStyle(document.querySelector('.side-toolbar'));
    check(subCS.borderTopWidth==='0px' && barCS.borderTopWidth!=='0px',
      '底部两条分隔线应只留工具条那条：subbar='+subCS.borderTopWidth+' toolbar='+barCS.borderTopWidth);
    // 主分支会话行里不再带分支标签（组头已经写了）；置顶区没有组头，仍要标。
    const mainRow=[...document.querySelectorAll('.session')].find(n=>n.textContent.includes('十二个字'));
    check(mainRow && !mainRow.querySelector('.branch-chip'),
      '和组头同分支的会话不该有分支标签：'+(mainRow?mainRow.textContent:'没找到该行'));
    const title=mainRow && mainRow.querySelector('.title');
    if (innerWidth>=1200) check(title.scrollWidth<=title.clientWidth+1,
      '宽屏下 12 字标题（无分支标签）被截断了：'+title.scrollWidth+'/'+title.clientWidth);
    // 分支标签宽度封顶：长分支名自己截断，不能把标题挤没。
    sessionRows=[{uuid:'g3',title:'worktree 里的会话',workspace:'/tmp/wt',workspace_group:'/tmp/repo',
      workspace_name:'wt',workspace_group_name:'repo',worktree_branch:'feat/a-very-long-branch-name-here',
      workspace_branch:'feat/a-very-long-branch-name-here',workspace_detached:false,mtime:1,date:'20261219',count:1,size:100}];
    renderSessionRows();
    const chip=document.querySelector('.session .worktree-chip');
    check(chip && chip.textContent==='⎇ feat/a-very-long-branch-name-here'
      && getComputedStyle(chip).maxWidth.startsWith('38%')
      && getComputedStyle(chip).display==='inline-block',
      'worktree 分支标签没有宽度封顶/截断：'+(chip?chip.textContent+' maxWidth='+getComputedStyle(chip).maxWidth:'无 chip'));
    sessionRows=priorRows;renderSessionRows();
    if (wasCollapsed) {
      setSidebarCollapsed(true, false);
      await new Promise(r=>setTimeout(r,320));
    }
  }
  {
    // 恢复回收站里某个"原工作区已经不在了"的会话：要给出提示，不能只说已恢复。
    const priorApi=api, priorLoad=loadSessions;
    loadSessions=async()=>{};
    api=async(path)=>{
      if(path==='/api/session/restore')return {ok:true,restored:'aaaa0001',session:'001-20261219-aaaa0001.jsonl',
        workspace:'/home/u/.benben-agent/worktrees/repo-abc123/feat-x1',workspace_missing:true};
      if(path==='/api/trash')return {sessions:[],total_size:0};
      throw Error(path);
    };
    await restoreTrashSession('aaaa0001');
    const note=el('trash-status').textContent;
    check(note.includes('原工作区已不存在') && note.includes('worktrees/repo-abc123/feat-x1'),
      '恢复后缺少原工作区不存在的提示：'+note);
    // 工作区还在时只报已恢复
    api=async(path)=>{
      if(path==='/api/session/restore')return {ok:true,restored:'aaaa0002',workspace:'/tmp/repo',workspace_missing:false};
      if(path==='/api/trash')return {sessions:[],total_size:0};
      throw Error(path);
    };
    await restoreTrashSession('aaaa0002');
    const ok2=el('trash-status').textContent;
    check(ok2.includes('已恢复会话 aaaa0002') && !ok2.includes('不存在'),'工作区正常时不该提示不存在：'+ok2);
    // /session restore 命令同样要提醒
    const linesBefore=logEl.children.length;
    api=async(path)=>{
      if(path==='/api/session/restore')return {ok:true,restored:'aaaa0003',workspace:'/tmp/gone',workspace_missing:true};
      throw Error(path);
    };
    await handleSessionCommand('restore aaaa0003');
    const added=[...logEl.children].slice(linesBefore).map(n=>n.textContent).join('\n');
    check(added.includes('已恢复会话 aaaa0003') && added.includes('原工作区已不存在'),
      '/session restore 缺少缺失工作区提示：'+added.slice(0,200));
    api=priorApi;loadSessions=priorLoad;
  }
  {
    // /undo 把「写前快照」开放给人（以前只有模型的 undo 工具能用）。
    visit('undo-cmd');
    logEl.textContent = '';
    const priorApi6=api, priorConfirm6=askConfirm;
    const cpItems=[
      {stamp:'111-aa',path:'a.txt',bytes:2048,group:'',count:1,state:'ready',preview:'ORIG'},
      {stamp:'222-bb',path:'b.txt',bytes:1024,group:'g1',count:2,state:'conflict',preview:'B-OLD'},
    ];
    const cpCalls=[];
    api=async(path,body)=>{
      cpCalls.push([path,body]);
      if(path!=='/api/checkpoints')throw Error(path);
      if((body.action||'list')==='list')return {ok:true,checkpoints:cpItems,max:50,text:'(text)'};
      if(body.action==='undo'){
        if(body.confirm!==true)throw Error('需要确认');
        return {ok:true,message:'undid the last change to b.txt (5 characters restored); 1 checkpoint(s) left',
                checkpoints:[cpItems[0]],max:50,text:'(text)'};
      }
      throw Error(path);
    };
    const linesOf=(from)=>[...logEl.children].slice(from).map(n=>n.textContent).join('\n');
    // /undo list：把清单打进消息区（含 stamp、大小、conflict 标注）
    let mark=logEl.children.length;
    await handleUndoCommand('list');
    const listed=linesOf(mark);
    check(listed.includes('a.txt') && listed.includes('111-aa') && listed.includes('b.txt'),
      '/undo list 没列出快照：'+listed.slice(0,200));
    check(listed.includes('后来被改过'), '/undo list 没标出 conflict 状态：'+listed.slice(0,200));
    check(cpCalls.every(c=>c[0]==='/api/checkpoints' && c[1].action!=='undo'),
      '/undo list 不该发撤销请求：'+JSON.stringify(cpCalls));
    // 空清单也要说清楚
    api=async(path,body)=>{cpCalls.push([path,body]);
      if(path==='/api/checkpoints')return {ok:true,checkpoints:[],max:50,text:'(text)'};
      throw Error(path);};
    mark=logEl.children.length;
    await handleUndoCommand('list');
    check(linesOf(mark).includes('没有可撤销的快照'), '空清单没给说明：'+linesOf(mark).slice(0,120));
    mark=logEl.children.length;
    await handleUndoCommand('');
    check(linesOf(mark).includes('没有可撤销的快照') && !cpCalls.some(c=>c[1]&&c[1].action==='undo'),
      '空清单时 /undo 不该发撤销请求：'+linesOf(mark).slice(0,120));
    // 回到有快照的状态
    api=async(path,body)=>{
      cpCalls.push([path,body]);
      if(path!=='/api/checkpoints')throw Error(path);
      if((body.action||'list')==='list')return {ok:true,checkpoints:cpItems,max:50,text:'(text)'};
      if(body.action==='undo')return {ok:true,
        message:'undid the last change to b.txt (5 characters restored); 1 checkpoint(s) left',
        checkpoints:[cpItems[0]],max:50,text:'(text)'};
      throw Error(path);
    };
    // 取消确认：不发 undo 请求
    askConfirm=async()=>false;
    cpCalls.length=0;
    await handleUndoCommand('');
    check(!cpCalls.some(c=>c[1]&&c[1].action==='undo'),
      '取消确认后仍然发了 undo 请求：'+JSON.stringify(cpCalls));
    // 确认之后：撤「最新那份」（清单最后一条），带 confirm:true
    let asked=null;
    askConfirm=async(o)=>{asked=o;return true;};
    cpCalls.length=0;
    mark=logEl.children.length;
    await handleUndoCommand('');
    const undoCall=cpCalls.find(c=>c[1]&&c[1].action==='undo');
    check(undoCall && undoCall[1].stamp==='222-bb' && undoCall[1].confirm===true && !undoCall[1].batch,
      '/undo 的撤销请求不对：'+JSON.stringify(undoCall));
    check(asked && asked.body.includes('b.txt') && asked.body.includes('B-OLD')
      && asked.body.includes('不能重做'),
      '确认框没写明恢复哪个文件/内容/不可重做：'+JSON.stringify(asked&&asked.body));
    check(linesOf(mark).includes('undid the last change to b.txt'),
      '/undo 没把结果写进消息区：'+linesOf(mark).slice(0,160));
    // /undo batch 与 /undo <stamp>
    cpCalls.length=0;
    await handleUndoCommand('batch');
    const batchCall=cpCalls.find(c=>c[1]&&c[1].action==='undo');
    check(batchCall && batchCall[1].batch===true && batchCall[1].confirm===true,
      '/undo batch 没带 batch:true '+JSON.stringify(batchCall));
    cpCalls.length=0;
    await handleUndoCommand('111-aa');
    const stampCall=cpCalls.find(c=>c[1]&&c[1].action==='undo');
    check(stampCall && stampCall[1].stamp==='111-aa' && !stampCall[1].batch,
      '/undo <stamp> 没指定快照 '+JSON.stringify(stampCall));
    cpCalls.length=0;
    await handleUndoCommand('nope-zz');
    check(!cpCalls.some(c=>c[1]&&c[1].action==='undo')
      && linesOf(mark).includes('没有这个快照'),
      '指定不存在的快照要说清楚：'+linesOf(mark).slice(0,200));
    // 接口报错要当成警告写进消息区，不能静默
    api=async(path,body)=>{cpCalls.push([path,body]);
      if(path==='/api/checkpoints'&&(body.action||'list')==='list')
        return {ok:true,checkpoints:cpItems,max:50,text:'(text)'};
      throw Error('undo conflict: current file differs');};
    mark=logEl.children.length;
    await handleUndoCommand('');
    check(linesOf(mark).includes('撤销失败') && linesOf(mark).includes('conflict'),
      '撤销失败没写进消息区：'+linesOf(mark).slice(0,200));
    // 输入框里敲 /undo 也要走到同一个处理函数（不是只测 handleUndoCommand）
    cpCalls.length=0;
    api=async(path,body)=>{cpCalls.push([path,body]);
      if(path==='/api/checkpoints'&&(body.action||'list')==='list')
        return {ok:true,checkpoints:cpItems,max:50,text:'(text)'};
      throw Error(path);};
    // 用户是从输入框敲的（auto=false 的那条路），所以要走一遍 inputEl + send()。
    inputEl.value='/undo list';
    await send();
    check(cpCalls.length===1 && cpCalls[0][0]==='/api/checkpoints' && cpCalls[0][1].action==='list',
      '输入 /undo list 没走到 /api/checkpoints：'+JSON.stringify(cpCalls)
      +' (sendEl.disabled='+sendEl.disabled+' reading='+reading+')');
    // 「高级」菜单里的按钮走同一条路
    const undoBtn=el('undo-last');
    check(!!undoBtn,'「高级」菜单里没有撤销按钮');
    if (undoBtn) {
      cpCalls.length=0;
      api=async(path,body)=>{cpCalls.push([path,body]);
        if(path==='/api/checkpoints'&&(body.action||'list')==='list')
          return {ok:true,checkpoints:cpItems,max:50,text:'(text)'};
        if(path==='/api/checkpoints'&&body.action==='undo')
          return {ok:true,message:'undid the last change to b.txt',checkpoints:[],max:50,text:'(text)'};
        throw Error(path);};
      undoBtn.click();
      await tick();await tick();await tick();
      check(cpCalls.length>0 && cpCalls[0][0]==='/api/checkpoints',
        '撤销按钮没打 /api/checkpoints：'+JSON.stringify(cpCalls));
      check(cpCalls.some(c=>c[1]&&c[1].action==='undo'&&c[1].confirm===true),
        '撤销按钮没真发撤销请求：'+JSON.stringify(cpCalls));
    }
    api=priorApi6;askConfirm=priorConfirm6;
  }
  {
    // 布局两选一：默认「铺满」，设置里能切成「居中阅读」。这一段先验默认
    // 铺满回到了老几何，再切到居中阅读验阅读列。
    visit('layout-modes');
    logEl.textContent = '';
    {
      const ts = '2026-12-19T01:02:03.000Z';
      addUserMessage('问题', [], false, ts);
      addMarkdown('回答正文', [], ts);
    }
    {
      // 默认必须是铺满：html 上没有 data-layout，消息区 padding 是老的左4右14，
      // 气泡上限 92% / 95%，输入框贴边 4px。
      check(!document.documentElement.dataset.layout, '默认布局不该给 html 挂 data-layout：'
        + document.documentElement.dataset.layout);
      const log0 = logEl, cs0 = getComputedStyle(log0);
      check(Math.abs(parseFloat(cs0.paddingLeft) - 4) < 1 && Math.abs(parseFloat(cs0.paddingRight) - 14) < 1,
        '默认（铺满）布局的消息区 padding 应是老的左4右14：' + cs0.paddingLeft + '/' + cs0.paddingRight);
      const box0 = document.querySelector('.composer-box');
      check(Math.abs(parseFloat(getComputedStyle(box0).marginLeft) - 4) < 1,
        '默认（铺满）布局的输入框贴边应是 4px：' + getComputedStyle(box0).marginLeft);
      const wantModel = innerWidth <= 760 ? '98%' : '95%';
      const wantUser = innerWidth <= 760 ? '98%' : '92%';
      check(getComputedStyle(log0.querySelector('.msg.assistant')).maxWidth === wantModel,
        '默认（铺满）布局的助手气泡上限应是 ' + wantModel + '：' + getComputedStyle(log0.querySelector('.msg.assistant')).maxWidth);
      check(getComputedStyle(log0.querySelector('.msg.user')).maxWidth === wantUser,
        '默认（铺满）布局的用户气泡上限应是 ' + wantUser + '：' + getComputedStyle(log0.querySelector('.msg.user')).maxWidth);
    }
    // 设置里那两格：点「居中阅读」→ html 拿到 data-layout、几何变化、写进 localStorage
    {
      const opts = document.querySelectorAll('#layout-options [data-layout-id]');
      check(opts.length === 2 && opts[0].dataset.layoutId === 'wide' && opts[1].dataset.layoutId === 'centered',
        '设置里没有「消息区布局」两格：' + [...opts].map(o => o.dataset.layoutId).join(','));
      check(document.querySelector('#layout-options [data-layout-id="wide"]').getAttribute('aria-checked') === 'true',
        '默认选中的应是「铺满」');
      try { localStorage.removeItem('benben.layout'); } catch (e) {}
      selectLayout('centered');
      check(document.documentElement.dataset.layout === 'centered', '切到居中阅读后 html 上没挂 data-layout');
      check(document.querySelector('#layout-options [data-layout-id="centered"]').getAttribute('aria-checked') === 'true',
        '切到居中阅读后选中态没跟上');
      try { check(localStorage.getItem('benben.layout') === 'centered', '布局选择没写进 localStorage'); } catch (e) {}
    }
    // 批次 B 的居中阅读几何（现在是「居中阅读」模式下验的）
    visit('read-col');
    logEl.textContent = '';
    const ts = '2026-12-19T01:02:03.000Z';
    addUserMessage('问题', [], false, ts);
    addMarkdown('回答正文', [], ts);
    const log = logEl;
    const cs = getComputedStyle(log);
    const padL = parseFloat(cs.paddingLeft), padR = parseFloat(cs.paddingRight);
    check(Math.abs(padL - padR) < 1, '阅读列没居中（左右 padding 不等）：' + padL + '/' + padR);
    const boxEl = document.querySelector('.composer-box');
    const modelMsg = log.querySelector('.msg.assistant');
    const userMsg = log.querySelector('.msg.user');
    check(Math.abs(modelMsg.getBoundingClientRect().left - boxEl.getBoundingClientRect().left) < 1,
      '消息列左缘没和输入框左缘对齐');
    // 消息区有纵向滚动条时，滚动条会从右边吃掉一截（经典滚动条约 15px），
    // 所以右缘允许差一个滚动条的宽度；没有滚动条时必须严丝合缝。
    const scrollbar = log.offsetWidth - log.clientWidth;
    check(Math.abs(userMsg.getBoundingClientRect().right - boxEl.getBoundingClientRect().right) <= scrollbar + 1,
      '用户气泡右缘没和输入框右缘对齐：差 '
      + Math.round(boxEl.getBoundingClientRect().right - userMsg.getBoundingClientRect().right)
      + 'px（滚动条 ' + scrollbar + 'px）');
    check(getComputedStyle(modelMsg).maxWidth === getComputedStyle(userMsg).maxWidth,
      '两侧气泡宽度上限不一致：' + getComputedStyle(modelMsg).maxWidth + ' / ' + getComputedStyle(userMsg).maxWidth);
    const barRight = [...document.querySelector('.composer-right').children].filter(n => !n.hidden);
    const solid = barRight.filter(n => {
      const s = getComputedStyle(n);
      const filled = s.backgroundColor !== 'rgba(0, 0, 0, 0)' && s.backgroundColor !== 'transparent';
      return filled && n.id === 'send';
    });
    check(solid.length === 1, '底部右侧应只有发送是实心主色：' + barRight.map(n => n.id).join(','));
    check(!document.querySelector('.composer-right #compact') && !document.querySelector('.composer-left > #compact'),
      '压缩不该还常驻在底部条上');
    const inMore = document.querySelector('#composer-more #compact');
    check(!!inMore, '压缩没被收进「⚙ 高级」');
    check(inMore && inMore.textContent.includes('压缩'), '「⚙ 高级」里的压缩按钮文案不对：' + (inMore && inMore.textContent));
    // 通知开关（桌面 / 浏览器）也在「⚙ 高级」里，随时可开可关，改完立即生效。
    {
      const savedApi = api, savedOpen = document.getElementById('composer-more').open;
      const notifyCalls = [];
      let state = { enabled: true, desktop: false, sound: true, min_seconds: 30 };
      api = async (path, body) => {
        if (path !== '/api/settings') throw Error(path);
        if (body) {
          notifyCalls.push(body);
          const patch = body.defaults.notifications;
          state = {...state, ...patch};
          return {ok: true, defaults: {notifications: state}, applied: ['notifications'], restart_required: []};
        }
        return {ok: true, defaults: {notifications: state}, applied: [], restart_required: []};
      };
      const box = document.getElementById('composer-more');
      check(!!box.querySelector('#notify-desktop-toggle') && !!box.querySelector('#notify-browser-toggle')
        && !!box.querySelector('#notify-sound-toggle'),
        '「⚙ 高级」里缺少通知开关');
      box.open = true;
      box.dispatchEvent(new Event('toggle'));
      await tick();
      check(notifyDesktopToggleEl.checked === false && notifyDesktopToggleEl.disabled === false,
        '桌面通知初始状态不对：' + notifyDesktopToggleEl.checked + ' disabled=' + notifyDesktopToggleEl.disabled);
      // 勾上：发 desktop+enabled，并且立刻生效（不需要重启）
      notifyDesktopToggleEl.checked = true;
      await notifyDesktopToggleEl.onchange();
      check(notifyCalls.length === 1
        && notifyCalls[0].defaults.notifications.desktop === true
        && notifyCalls[0].defaults.notifications.enabled === true,
        '打开桌面通知发的补丁不对：' + JSON.stringify(notifyCalls));
      check(state.desktop === true && state.enabled === true, '桌面通知未实时生效：' + JSON.stringify(state));
      // 关掉：只把 desktop 关掉，不影响文件日志（enabled 保持）
      notifyDesktopToggleEl.checked = false;
      await notifyDesktopToggleEl.onchange();
      check(notifyCalls.length === 2 && notifyCalls[1].defaults.notifications.desktop === false
        && !('enabled' in notifyCalls[1].defaults.notifications),
        '关闭桌面通知发的补丁不对：' + JSON.stringify(notifyCalls[1]));
      check(state.enabled === true, '关闭桌面通知不该顺手关掉 enabled：' + JSON.stringify(state));
      // 设置页的「启用完成通知」关着时：主界面开关仍可点，勾上会一并启用
      state = { enabled: false, desktop: false, sound: true, min_seconds: 30 };
      notifyCalls.length = 0;
      await loadNotifyToggles();
      check(notifyDesktopToggleEl.checked === false && notifyDesktopToggleEl.disabled === false,
        'enabled 关闭时主界面开关被禁用了（应随时可切）');
      notifyDesktopToggleEl.checked = true;
      await notifyDesktopToggleEl.onchange();
      check(notifyCalls.length === 1 && notifyCalls[0].defaults.notifications.enabled === true
        && notifyCalls[0].defaults.notifications.desktop === true,
        'enabled 关着时勾桌面通知没有一并启用：' + JSON.stringify(notifyCalls));
      // 提示音开关：与设置页同一个值，改完立即生效
      notifyCalls.length = 0;
      state = { enabled: true, desktop: true, sound: true, min_seconds: 30 };
      await loadNotifyToggles();
      check(notifySoundToggleEl.checked === true && notifySoundOn === true,
        '提示音默认状态不对：' + notifySoundToggleEl.checked + ' / ' + notifySoundOn);
      notifySoundToggleEl.checked = false;
      await notifySoundToggleEl.onchange();
      check(notifyCalls.length === 1
        && notifyCalls[0].defaults.notifications.sound === false
        && Object.keys(notifyCalls[0].defaults.notifications).length === 1,
        '关提示音发的补丁不对：' + JSON.stringify(notifyCalls));
      check(notifySoundOn === false, '提示音未实时生效：' + notifySoundOn);
      notifySoundToggleEl.checked = true;
      await notifySoundToggleEl.onchange();
      check(notifySoundOn === true, '重新打开提示音没生效：' + notifySoundOn);
      // 浏览器通知：开关 + 权限 + 弹出判据（会话级，不是页面级）
      const realNotification = window.Notification;
      const popups = [];
      function FakeNotification(title, options) {
        popups.push([title, options, this]);
        this.close = () => {};
      }
      FakeNotification.permission = 'default';
      FakeNotification.requestPermission = async () => { FakeNotification.permission = 'granted'; return 'granted'; };
      window.Notification = FakeNotification;
      const savedHasFocus = document.hasFocus;
      const savedSession = currentSession;
      const savedChime = playNotifyChime;
      let chimes = 0;
      playNotifyChime = () => { chimes++; };
      document.hasFocus = () => false;
      try {
        notifyBrowserToggleEl.checked = true;
        await notifyBrowserToggleEl.onchange();
        check(browserNotifyOn === true && notifyBrowserToggleEl.checked === true,
          '浏览器通知没打开：' + browserNotifyOn);
        check(localStorage.getItem(BROWSER_NOTIFY_KEY) === '1', '浏览器通知开关没记住');
        // 页面不在前台时回合结束 → 弹通知（提示音开着→响一声）
        chimes = 0;
        notifyTurnDone('sess-1', {ok: true, outcome: 'completed', stopped: false, session: 'sess-1'});
        check(popups.length === 1, '后台回合结束后没有浏览器通知：' + popups.length);
        check(chimes === 1, '浏览器通知没响提示音：' + chimes);
        // 用户自己停掉的回合不弹
        notifyTurnDone('sess-1', {ok: false, outcome: 'stopped', stopped: true, session: 'sess-1'});
        check(popups.length === 1, '被停止的回合也弹了通知');
        // 页面在前台：正在看的那一格跑完不打扰
        document.hasFocus = () => true;
        const savedVis = document.visibilityState;
        Object.defineProperty(document, 'visibilityState', {value: 'visible', configurable: true});
        currentSession = 'sess-A';
        popups.length = 0;
        notifyTurnDone('sess-A', {ok: true, outcome: 'completed', stopped: false, session: 'sess-A'});
        check(popups.length === 0, '前台看着的那一格跑完还弹了：' + popups.length);
        // 但前台看着 A、B 跑完了：B 的结果人没看见，要弹（会话级判据）
        notifyTurnDone('sess-B', {ok: true, outcome: 'completed', stopped: false, session: 'sess-B'});
        check(popups.length === 1, '后台另一格会话跑完没提醒：' + popups.length);
        // 点通知直接跳到那一格
        if (popups.length) {
          const note = popups[popups.length - 1][2];
          const savedOpen = openSession;
          const opened = [];
          openSession = async (id) => { opened.push(id); };
          note.onclick();
          openSession = savedOpen;
          check(opened.length === 1 && opened[0] === 'sess-B',
            '点通知没跳到那一格会话：' + JSON.stringify(opened));
        }
        // 关掉 → 立即不再弹
        document.hasFocus = () => false;
        Object.defineProperty(document, 'visibilityState', {value: savedVis || 'hidden', configurable: true});
        currentSession = savedSession;
        notifyBrowserToggleEl.checked = false;
        await notifyBrowserToggleEl.onchange();
        check(browserNotifyOn === false && localStorage.getItem(BROWSER_NOTIFY_KEY) === '0',
          '浏览器通知没关掉');
        popups.length = 0;
        notifyTurnDone('sess-1', {ok: true, outcome: 'completed', stopped: false, session: 'sess-1'});
        check(popups.length === 0, '关掉后还在弹浏览器通知');
        // 关掉提示音：弹窗可以弹，但不响
        notifyBrowserToggleEl.checked = true;
        await notifyBrowserToggleEl.onchange();
        notifySoundToggleEl.checked = false;
        await notifySoundToggleEl.onchange();
        chimes = 0;
        popups.length = 0;
        notifyTurnDone('sess-1', {ok: true, outcome: 'completed', stopped: false, session: 'sess-1'});
        check(popups.length === 1 && chimes === 0,
          '关掉提示音后还响：' + chimes + ' popups=' + popups.length);
        notifySoundToggleEl.checked = true;
        await notifySoundToggleEl.onchange();
        notifyBrowserToggleEl.checked = false;
        await notifyBrowserToggleEl.onchange();
      } finally {
        window.Notification = realNotification;
        document.hasFocus = savedHasFocus;
        currentSession = savedSession;
        playNotifyChime = savedChime;
      }
      box.open = savedOpen;
      api = savedApi;
    }
    // 非安全上下文下浏览器直接拒通知权限，提示要说清真正原因（换 https 或
    // 127.0.0.1），别让人去网站设置里白折腾；安全上下文保持原来的文案。
    {
      const savedNotification = window.Notification;
      const savedSecure = Object.getOwnPropertyDescriptor(window, 'isSecureContext');
      const savedNotifyChecked = notifyBrowserToggleEl.checked;
      function DeniedNotification() {}
      DeniedNotification.permission = 'denied';
      DeniedNotification.requestPermission = async () => 'denied';
      window.Notification = DeniedNotification;
      try {
        Object.defineProperty(window, 'isSecureContext', {value: false, configurable: true});
        notifyBrowserToggleEl.checked = true;
        await notifyBrowserToggleEl.onchange();
        check(notifyBrowserToggleEl.checked === false, '拿不到通知权限时开关应该弹回去');
        check(/https|127\.0\.0\.1/.test(statusEl.textContent),
          '非安全上下文下的通知提示没说清原因：' + statusEl.textContent);
        Object.defineProperty(window, 'isSecureContext', {value: true, configurable: true});
        notifyBrowserToggleEl.checked = true;
        await notifyBrowserToggleEl.onchange();
        check(statusEl.textContent.includes('网站设置'),
          '安全上下文下的通知提示变形了：' + statusEl.textContent);
      } finally {
        window.Notification = savedNotification;
        if (savedSecure) Object.defineProperty(window, 'isSecureContext', savedSecure);
        notifyBrowserToggleEl.checked = savedNotifyChecked;
      }
    }
    // 非安全上下文（http:// + 非 localhost，地址栏标 Not secure）：
    // navigator.clipboard 是 undefined，直接 navigator.clipboard.writeText(...)
    // 会同步抛 TypeError，后面的 .catch 根本走不到。copyText 要能回退到
    // textarea + execCommand("copy")，否则按钮点了没任何反应。
    {
      const savedClip = navigator.clipboard;
      const savedExec = document.execCommand;
      let execCalls = 0;
      let execValue = "";
      Object.defineProperty(navigator, "clipboard", {value: undefined, configurable: true});
      document.execCommand = (cmd) => {
        execCalls += 1;
        const area = document.querySelector('textarea[style*="-9999px"]');
        if (area) execValue = area.value;
        return cmd === "copy";
      };
      try {
        const ok = await copyText("你好，剪贴板");
        check(ok === true, "非安全上下文下 copyText 没回退成功：" + ok);
        check(execCalls === 1 && execValue === "你好，剪贴板",
          "没有用 execCommand 复制：" + execCalls + " / " + execValue);
        check(!document.querySelector('textarea[style*="-9999px"]'),
          "回退用的 textarea 没清理");
        // execCommand 也不支持时：返回 false，让调用方给出提示，不抛异常
        document.execCommand = () => { throw Error("execCommand unsupported"); };
        const failed = await copyText("x");
        check(failed === false, "execCommand 抛错时 copyText 不该冒泡：" + failed);
        // clipboard 存在但 writeText 被拒（权限/无焦点的常见情形）→ 也要回退
        Object.defineProperty(navigator, "clipboard", {
          value: {writeText: async () => { throw Error("NotAllowedError"); }},
          configurable: true,
        });
        execCalls = 0;
        document.execCommand = (cmd) => { execCalls += 1; return cmd === "copy"; };
        const fellBack = await copyText("y");
        check(fellBack === true && execCalls === 1,
          "writeText 被拒后没回退：" + fellBack + " / " + execCalls);
      } finally {
        Object.defineProperty(navigator, "clipboard", {value: savedClip, configurable: true});
        document.execCommand = savedExec;
        document.querySelectorAll('textarea[style*="-9999px"]').forEach((el) => el.remove());
      }
      // 三处复制入口都要走这个助手，不能再裸调 navigator.clipboard
      const bareCalls = [...document.scripts]
        .map((s) => s.textContent || "")
        .join("\n")
        .split("navigator.clipboard.writeText(").length - 1;
      check(bareCalls === 1,
        "除了 copyText 自己，不应再裸调 navigator.clipboard.writeText：" + bareCalls);
    }
    // 列宽是自适应的（不是写死 736）：主区变宽它要跟着长，封顶 84rem（1344px）。
    // 76cqw 不是随手取的：58cqw 时代 1920 屏两侧各空 348px（21%）、2560 屏 652px
    // （28%），太窄；76cqw + 84rem 封顶把 1920 的空白压到每边 200px，一行仍只有
    // 一百出头的西文字符。
    {
      const m = document.querySelector('main');
      const saved = [m.style.flex, m.style.width];
      const colOf = () => {
        const c = getComputedStyle(log);
        // 列宽按包含块算（#log 的宽度），别用自己的 clientWidth：滚动条会让它
        // 少十几像素，量出来的列宽跟着抖。
        const track = log.parentElement ? log.parentElement.clientWidth : log.clientWidth;
        return track - parseFloat(c.paddingLeft) - parseFloat(c.paddingRight);
      };
      const before = colOf();
      m.style.flex = 'none';
      m.style.width = '2000px';
      const grown = colOf();
      m.style.flex = saved[0];
      m.style.width = saved[1];
      check(grown > before + 100, '大屏下阅读列没跟着主区长宽：' + before + ' -> ' + grown);
      check(Math.abs(grown - 2000 * 0.76) < 4 || Math.abs(grown - 1344) < 4,
        '列宽没按 76cqw / 84rem 封顶算：' + grown);
      check(getComputedStyle(m).containerType.includes('inline-size') || getComputedStyle(m).containerType === 'size',
        'main 不是尺寸容器（cqw 就无从算）：' + getComputedStyle(m).containerType);
    }
    // 居中阅读的「页边线」：两条 1px 竖线画在列外 10px（不压卡片），
    // 铺满模式下不该有；滚动条用 thin（列宽百分比算，细一点跳变小）。
    {
      const logCS = getComputedStyle(log);
      check(logCS.backgroundImage.split("linear-gradient").length - 1 === 2,
        '居中阅读应有两条页边线：' + logCS.backgroundImage);
      // 宽主区时按列居中定位（calc(50% …)）；主区装不下列时退到 padding 里侧
      // （12px 那种），两种写法都算对——这里把 main 临时拉宽验证前者。
      {
        const m = document.querySelector('main');
        const saved = [m.style.flex, m.style.width];
        m.style.flex = 'none';
        m.style.width = '1600px';
        check(getComputedStyle(log).backgroundPosition.includes('calc(50%'),
          '宽主区下页边线没按列居中定位：' + getComputedStyle(log).backgroundPosition);
        m.style.flex = saved[0];
        m.style.width = saved[1];
      }
      check(logCS.scrollbarWidth === 'thin', '居中阅读的滚动条没设 thin：' + logCS.scrollbarWidth);
      const cs2 = getComputedStyle(log);
      const contentLeft = log.getBoundingClientRect().left + parseFloat(cs2.paddingLeft);
      check(contentLeft >= boxEl.getBoundingClientRect().left - 1,
        '内容左缘跑到了输入框左缘外面：' + contentLeft + ' / ' + boxEl.getBoundingClientRect().left);
      // 铺满模式（默认）不该有这两条线
      selectLayout('wide');
      check(getComputedStyle(log).backgroundImage === 'none', '铺满模式不该画页边线：' + getComputedStyle(log).backgroundImage);
      selectLayout('centered');
    }
    // 阅读列宽度的拖拽握柄：压在右页边线上，拖它改列宽（列居中，所以列宽变化
    // 是指针位移的 2 倍，握柄才一直待在指针底下）；拖过才写 localStorage，
    // Home 把宽度交还给 CSS 的自适应列。
    {
      const grip = document.getElementById('read-grip');
      check(!!grip, '没有 #read-grip 握柄');
      // 任务中心开着会把主区挤到 500px 以下（手机那轮 innerWidth 也只有 500），
      // 那时列本来就被挤满、握柄也该藏着（见 @container chatcol 那条）。先关掉
      // 任务中心再量，窄主区那轮走「该收起」分支。
      const tcEl = document.getElementById('task-center');
      const savedTc = tcEl.hidden;
      tcEl.hidden = true;
      const colOf = () => {
        const c = getComputedStyle(log);
        const track = log.parentElement ? log.parentElement.clientWidth : log.clientWidth;
        return Math.round(track - parseFloat(c.paddingLeft) - parseFloat(c.paddingRight));
      };
      if (document.querySelector('main').clientWidth <= 800) {
        check(getComputedStyle(grip).display === 'none',
          '窄主区下列已被挤满，握柄该收起：' + getComputedStyle(grip).display);
      } else {
        check(getComputedStyle(grip).display !== 'none',
          '居中阅读下握柄应当可见：' + getComputedStyle(grip).display);
        // 握柄中心压在右页边线上（那条线在列外 10px）
        {
          const cs = getComputedStyle(log);
          const trackW = log.parentElement ? log.parentElement.clientWidth : log.clientWidth;
          const lineX = log.getBoundingClientRect().left + trackW - parseFloat(cs.paddingRight) + 10;
          const gr = grip.getBoundingClientRect();
          check(Math.abs(gr.left + gr.width / 2 - lineX) < 2,
            '握柄没压在右页边线上：' + (gr.left + gr.width / 2) + ' vs ' + lineX);
        }
        const startW = colOf();
        grip.onpointerdown({ clientX: 500, pointerId: 1 });
        grip.onpointermove({ clientX: 530 });
        const grown = colOf();
        grip.onlostpointercapture();
        check(grown > startW + 40, '拖动握柄没把列拉宽：' + startW + ' -> ' + grown);
        // 列居中：右缘右移 dx，列宽涨 2dx（左缘对称让出 dx），握柄才一直待在指针
        // 底下。拖 30px 而不是 80px：主区窄时 apply 会把列宽夹在「主区 − 2×边距」。
        check(Math.abs((grown - startW) - 60) < 5,
          '列宽变化不等于指针位移的 2 倍（居中列）：' + (grown - startW)
          + ' start=' + startW + ' grown=' + grown);
        let stored = null;
        try { stored = Number(localStorage.getItem('bb.read.width')); } catch (_) {}
        check(stored === grown, '拖完没把列宽写进 localStorage：' + stored + ' vs ' + grown);
        grip.onkeydown({ key: 'ArrowLeft', preventDefault() {} });
        check(Math.abs(colOf() - (grown - 20)) < 5, 'ArrowLeft 没把列缩 20px：' + colOf());
        grip.onkeydown({ key: 'Home', preventDefault() {} });
        check(!document.documentElement.style.getPropertyValue('--user-read-col'),
          'Home 没把 --user-read-col 清掉：' + document.documentElement.style.getPropertyValue('--user-read-col'));
        check(Math.abs(colOf() - startW) < 5, 'Home 后没回到自适应列宽：' + colOf() + ' vs ' + startW);
      }
      selectLayout('wide');
      check(getComputedStyle(grip).display === 'none', '铺满模式不该显示列宽握柄：' + getComputedStyle(grip).display);
      selectLayout('centered');
      tcEl.hidden = savedTc;
    }
    // 状态行（红字报错）也在同一条列线上，不掉出列外
    {
      const st = document.getElementById('status');
      const savedText = st.textContent, savedHidden = st.hidden;
      st.textContent = '任务中心: Error: 离线';
      st.hidden = false;
      check(Math.abs(st.getBoundingClientRect().left - boxEl.getBoundingClientRect().left) < 1,
        '状态行没和输入框左缘对齐：' + st.getBoundingClientRect().left + ' / ' + boxEl.getBoundingClientRect().left);
      st.textContent = savedText;
      st.hidden = savedHidden;
    }
    // 验完把布局切回默认（铺满），后面的用例按默认几何跑。
    selectLayout('wide');
    check(!document.documentElement.dataset.layout && document.querySelector('#layout-options [data-layout-id="wide"]').getAttribute('aria-checked') === 'true',
      '切回铺满后状态不对');
  }
  // 消息显示区的布局规范：一串不同类型的块铺在一起，检查三条线。
  // 放在最后，因为它会切到一格新会话，改动 logEl 指向。
  {
    visit('layout');
    logEl.textContent='';
    const ts='2026-12-19T01:02:03.000Z';
    addUserMessage('问题',[],false,ts);
    addThinkingBlock('先看现状',1200);
    addToolDetail('[read_file] {"path":"a.py"}','lay-1','read_file',{path:'a.py'});
    addToolResult('ok','lay-1',120,ts,null,{ok:true});
    addMarkdown('回答正文',[],ts);
    addLine('tool','/session list');
    addLine('warning','⚠ 提醒');
    addLine('error','⚠ 报错');
    appendCompactBlock({text:'上下文已压缩',summary:'摘要'},logEl);
    addUserMessage('下一轮',[],false,ts);
    const track=logEl, box=track.getBoundingClientRect();
    const lineLeft=box.left+parseFloat(getComputedStyle(track).paddingLeft);
    check(getComputedStyle(track).rowGap==='10px','消息区未用统一的 10px 间距：'+getComputedStyle(track).rowGap);
    const leftAligned=[...track.children].filter(n=>!n.matches('.msg.user'));
    const modelMaxOf=(node)=>{
      const sample=node.querySelector('.msg.assistant');
      return sample ? getComputedStyle(sample).maxWidth : '';
    };
    check(document.documentElement.dataset.layout==='centered'
      ? (modelMaxOf(track).startsWith('min(100%,') || innerWidth<=760)
      : modelMaxOf(track)===(innerWidth<=760?'98%':'95%'),
      '助手气泡的宽度上限不对：'+modelMaxOf(track));
    check(leftAligned.length>=7,
      '消息区块类型不全：'+leftAligned.length+' '+[...track.children].map(n=>n.className).join('|'));
    for(const node of leftAligned){
      const cs=getComputedStyle(node), rect=node.getBoundingClientRect();
      const start=rect.left+parseFloat(cs.borderLeftWidth)+parseFloat(cs.paddingLeft);
      check(Math.abs(start-lineLeft-12)<1,
        '内容左缘不在 12px 这条线上：'+node.className+' '+(start-lineLeft));
      check(cs.marginTop==='0px'&&cs.marginBottom==='0px',
        '块自带上下 margin，间距不受 gap 控制：'+node.className+' '+cs.marginTop+'/'+cs.marginBottom);
      // 左侧块的上限要么是「铺满」的 95%（窄屏 98%），要么是「居中阅读」的列宽——
      // 无论哪种都要和助手气泡一致。
      const expect=(innerWidth<=760)?'98%':(document.documentElement.dataset.layout==='centered'?modelMaxOf(track):'95%');
      check(cs.maxWidth===expect,
        '左对齐块宽度上限不统一：'+node.className+' '+cs.maxWidth+' 期望 '+expect);
    }
    const kids=[...track.children];
    for(let i=1;i<kids.length;i++){
      const gap=kids[i].getBoundingClientRect().top-kids[i-1].getBoundingClientRect().bottom;
      // 用户消息上方多 4px，把新一轮提问和上一轮回答分开。
      const want=kids[i].matches('.msg.user')?14:10;
      check(Math.abs(gap-want)<1,'块间距不是 '+want+'px：'+(kids[i-1].className||'?')+' -> '+(kids[i].className||'?')+' '+gap);
    }
    for(const cls of ['.warning','.error']){
      const note=track.querySelector(cls), style=getComputedStyle(note);
      check(style.borderLeftWidth==='2px','提醒条缺左侧色条：'+cls+' '+style.borderLeftWidth);
      check(style.backgroundColor!=='rgba(0, 0, 0, 0)','提醒条没有底色，混在卡片里看不出来：'+cls);
    }
    // 思考块是过程信息，不能比正文更抢眼：标题文字跟工具行一样是次级灰
    // （--text-muted），紫色只留给 ◇ 图标和虚线竖线。
    {
      const block=track.querySelector('.thinking-block');
      const sum=block.querySelector('summary');
      const muted=getComputedStyle(track.querySelector('.tool-detail')).color;
      check(getComputedStyle(sum).color===muted,
        '思考块标题颜色比正文还亮，抢焦点：'+getComputedStyle(sum).color+' vs '+muted);
      const icon=getComputedStyle(sum,'::before').color;
      check(icon!=='rgb(0, 0, 0)'&&icon!==getComputedStyle(sum).color,
        '思考块的菱形图标没保留紫色标识：'+icon);
      check(getComputedStyle(block).borderLeftColor!==getComputedStyle(sum).color,
        '思考块的虚线竖线没保留紫色标识');
    }
    // 助手气泡宽度下限：卡片外形，宽度只被 max-width 封上限，短回复（「好。」）
    // 会缩成 90px 的小标签。min-width 给个下限，短回答也是卡片的体量。
    {
      const short = track.querySelector('.msg.assistant');
      const minWidth = getComputedStyle(short).minWidth;
      check(minWidth.startsWith('min(') || parseFloat(minWidth) > 0, '助手气泡缺宽度下限：'+minWidth);
      addMarkdown('好。', [], '2026-12-19T01:02:03.000Z');
      const tiny = [...track.querySelectorAll('.msg.assistant')].find(n => n.textContent.startsWith('好。'));
      const w = tiny.getBoundingClientRect().width;
      // 百分比是相对容器的 content box 算的（clientWidth 含 padding）。
      const trackCS = getComputedStyle(track);
      const content = track.clientWidth - parseFloat(trackCS.paddingLeft) - parseFloat(trackCS.paddingRight);
      const floor = Math.min(content * 0.45, 320);
      check(w >= floor - 2, '短回复气泡宽度低于下限：'+Math.round(w)+' < '+Math.round(floor));
      check(w < content * 0.5 + 1, '短回复气泡不该撑满：'+Math.round(w));
      tiny.remove();
    }
    // 表单控件兜底：没被组件规则写到的 button/select/input/textarea 必须跟着
    // 主题走，不能掉回浏览器默认的浅色（白底/浅灰底 + 黑字）。
    {
      const probe=document.createElement('div');
      probe.innerHTML='<button type="button">b</button><select><option>o</option></select>'
        +'<textarea></textarea><input type="text"><input type="checkbox">';
      document.body.appendChild(probe);
      const [btn,sel,ta,ti,cb]=[...probe.children];
      // 用页面上一个写着 var(--surface-2) 的元素当参照，不写死具体色值，
      // 浅色/深色主题都能比。
      const ref=document.createElement('div');
      ref.style.background='var(--surface-2)';
      document.body.appendChild(ref);
      const surface2=getComputedStyle(ref).backgroundColor;
      const darkPage=getComputedStyle(document.body).backgroundColor!=='rgb(255, 255, 255)';
      for(const [node,name] of [[btn,'button'],[sel,'select'],[ta,'textarea'],[ti,'input']]){
        const cs=getComputedStyle(node);
        check(cs.color!=='rgb(0, 0, 0)',
          '裸 '+name+' 的文字还是浏览器默认黑色，没跟主题：'+cs.color);
        check(cs.backgroundColor===surface2,
          '裸 '+name+' 的底色没跟主题：'+cs.backgroundColor+' 应为 '+surface2);
        if(darkPage) check(cs.backgroundColor!=='rgb(255, 255, 255)'&&cs.backgroundColor!=='rgb(239, 239, 239)',
          '深色主题下裸 '+name+' 还是浅底：'+cs.backgroundColor);
      }
      check(parseFloat(getComputedStyle(cb).borderTopWidth)===0,
        '勾选框被套上了输入框的边框：'+getComputedStyle(cb).borderTopWidth);
      ref.remove(); probe.remove();
    }
    // 「设置 → 连接与模型」的模型能力表：工具和思考的草稿默认都是「是」，
    // 不能一个默认「是」另一个停在「未知」。显式 false 仍然保留。
    {
      const blank = capDraftFromInfo({});
      check(blank.supports_tools === true && blank.supports_reasoning === true,
        '模型能力草稿默认应都为是：tools=' + blank.supports_tools + ' reasoning=' + blank.supports_reasoning);
      const no = capDraftFromInfo({supports_tools: false, supports_reasoning: false});
      check(no.supports_tools === false && no.supports_reasoning === false,
        '显式否被默认值吃掉了：' + JSON.stringify(no));
      // 下拉框跟着草稿显示：默认是 true 时对应选项是「是」而不是「未知」
      const row = {draft: blank, locked: false};
      const sel = capBoolSelect(row, {className: ''}, 'supports_reasoning');
      check(sel.value === 'true', '思考下拉默认没选中「是」：' + sel.value);
      // 单模型「模型能力」弹窗同一口径：未知显示「是」，明确 false 才是「否」
      openModelInfoModal({context_window: 1000, max_output_tokens: 100}, 'p', 'm', 'c');
      check(miReasoningEl.value === 'true', '模型能力弹窗思考默认不是是：' + miReasoningEl.value);
      openModelInfoModal({context_window: 1000, max_output_tokens: 100, supports_reasoning: false}, 'p', 'm', 'c');
      check(miReasoningEl.value === 'false', '模型能力弹窗明确否被改成是：' + miReasoningEl.value);
      closeModelInfoModal();
    }
    // 面板快捷键：侧栏 Ctrl/Cmd+B、任务中心 Alt+T。
    // 要求：焦点在输入框里也能用；终端 dock 里不抢（bash 的 Ctrl+B / Alt+T）；
    // 模态框开着时不抢；Mac 只认 ⌘、其它平台只认 Ctrl。
    {
      // 返回事件对象本身（dispatchEvent 返回的是布尔，拿它读 defaultPrevented 永远是 undefined）。
      const key = (target, init) => {
        const ev = new KeyboardEvent('keydown',
          Object.assign({bubbles: true, cancelable: true}, init));
        target.dispatchEvent(ev);
        return ev;
      };
      const collapsed = () => appEl.classList.contains('sidebar-collapsed');
      // 保存现场
      const wasCollapsed = collapsed();
      const savedPlatform = Object.getOwnPropertyDescriptor(Navigator.prototype, 'platform');
      const savedTcHidden = document.getElementById('task-center').hidden;
      const setPlatform = (value) => Object.defineProperty(navigator, 'platform',
        {value: value, configurable: true});
      // jsdom 式环境里 navigator.platform 可能不可重定义，这里按能否生效决定用哪个修饰键
      setPlatform('Win32');
      const useMeta = !/Win32/.test(navigator.platform || '');
      const mod = useMeta ? {metaKey: true} : {ctrlKey: true};
      // 1) 焦点在输入框里：Ctrl/Cmd+B 也要切换侧栏
      setSidebarCollapsed(false, false);
      inputEl.focus();
      const ev = key(inputEl, Object.assign({key: 'b', code: 'KeyB'}, mod));
      check(collapsed(), '输入框里按 Ctrl/Cmd+B 没收起侧栏');
      check(ev.defaultPrevented, 'Ctrl/Cmd+B 没有 preventDefault');
      key(inputEl, Object.assign({key: 'b', code: 'KeyB'}, mod));
      check(!collapsed(), '再按一次没把侧栏展开');
      // 2) 反平台的修饰键不算（Mac 上的 Ctrl+B、其它平台的 Meta+B）
      const other = useMeta ? {ctrlKey: true} : {metaKey: true};
      key(inputEl, Object.assign({key: 'b', code: 'KeyB'}, other));
      check(!collapsed(), '非主修饰键也触发了侧栏切换（会抢输入法/光标键）');
      // 3) 终端 dock 里不抢
      const dock = document.getElementById('terminal-dock');
      const wasHidden = dock.hidden;
      dock.hidden = false;
      key(dock, Object.assign({key: 'b', code: 'KeyB'}, mod));
      check(!collapsed(), '终端 dock 里 Ctrl/Cmd+B 被抢走了（bash 是光标左移）');
      key(dock, {key: '†', code: 'KeyT', altKey: true});
      check(document.getElementById('task-center').hidden === savedTcHidden,
        '终端 dock 里 Alt+T 被抢走了（bash 是交换词）');
      dock.hidden = wasHidden;
      // 4) 任务中心 Alt+T：开关切换；key 是 '†'（macOS Option+T）也认
      document.getElementById('task-center').hidden = true;
      const evT = key(inputEl, {key: 't', code: 'KeyT', altKey: true});
      check(!document.getElementById('task-center').hidden, 'Alt+T 没打开任务中心');
      check(evT.defaultPrevented, 'Alt+T 没 preventDefault（macOS 会打出 †）');
      key(inputEl, {key: '†', code: 'KeyT', altKey: true});
      check(document.getElementById('task-center').hidden, 'Alt+T（key=† 的 macOS 形态）没关掉任务中心');
      // 5) 模态框开着时两个都不抢
      const settingsEl = document.getElementById('settings-modal');
      const wasOpen = settingsEl.hidden;
      settingsEl.hidden = false;
      setSidebarCollapsed(false, false);
      document.getElementById('task-center').hidden = true;
      key(inputEl, Object.assign({key: 'b', code: 'KeyB'}, mod));
      key(inputEl, {key: 't', code: 'KeyT', altKey: true});
      check(!collapsed() && document.getElementById('task-center').hidden,
        '模态框开着时面板快捷键还在抢键');
      settingsEl.hidden = wasOpen;
      // 6) 提示里写了键位
      check(/\(Ctrl\+B\)|\(⌘B\)/.test(document.getElementById('sidebar-collapse').title),
        '收起侧栏按钮没写快捷键：' + document.getElementById('sidebar-collapse').title);
      // 收尾
      setSidebarCollapsed(wasCollapsed, false);
      document.getElementById('task-center').hidden = savedTcHidden;
      if (savedPlatform) Object.defineProperty(Navigator.prototype, 'platform', savedPlatform);
      else delete navigator.platform;
    }
  }
  // ══ 定时任务面板：设置里的独立 tab，任务卡片 + 内联新建/编辑表单 ══
  // 以前入口藏在「默认设置」最底部的 details 里（要滚 3700px 再点一个按钮），
  // 面板本身没有任何样式（.schedule-item 没规则），而且只能看不能建。
  if (innerWidth > 760) {
    const priorApi = api;
    const calls = [];
    let tasks = [
      {id:'sch1', name:'每天早上检查磁盘', prompt:'检查磁盘使用率', when:'daily 09:00', type:'daily',
       enabled:true, read_only:true, next_run:'2026-12-24T09:00:00', last_status:'ok', run_count:3},
      {id:'sch2', name:'每 30 分钟跑回归', prompt:'跑 tests/run_all.py', when:'every 30m', type:'every',
       enabled:false, read_only:false, next_run:'2026-12-23T12:00:00', last_status:'failed', run_count:17},
    ];
    api = async (path, body) => {
      calls.push([path, body]);
      if (path.startsWith('/api/schedules?')) return {enabled:true, tasks, notifications:[]};
      if (path === '/api/schedules/create') {
        tasks = tasks.concat([{id:'sch3', name:body.name, prompt:body.prompt, when:body.when,
          type:'daily', enabled:true, read_only:body.read_only, next_run:'2026-12-24T07:30:00',
          last_status:null, run_count:0}]);
        return {ok:true, tasks};
      }
      if (path === '/api/schedules/update') {
        tasks = tasks.map(t => t.id === body.id ? Object.assign({}, t, body) : t);
        return {ok:true, tasks};
      }
      return priorApi(path, body);
    };
    await openSettingsModal('schedule');
    await tick();
    check(!!document.querySelector('.settings-tab[data-tab="schedule"]'), '设置里没有「定时任务」tab');
    check(!!document.querySelector('.settings-panel[data-panel="schedule"]'), '没有定时任务面板');
    check(!document.getElementById('schedules-open-panel'), '默认设置里还留着旧入口');
    const items0 = document.querySelectorAll('.schedule-item');
    check(items0.length === 2, '任务卡片数量不对：' + items0.length);
    const cardCS = getComputedStyle(items0[0]);
    check(parseFloat(cardCS.borderTopWidth) > 0 && parseFloat(cardCS.paddingTop) > 0,
      '任务卡片没样式（border=' + cardCS.borderTopWidth + ' padding=' + cardCS.paddingTop + '）');
    check(items0[0].textContent.includes('每天 09:00') && items0[0].textContent.includes('下次 2026-12-24 09:00'),
      '元信息没写中文频率/下次时间：' + items0[0].textContent.slice(0, 80));
    check(!items0[1].textContent.includes('下次'), '已暂停的任务还显示「下次」时间');
    check(!!items0[0].querySelector('.tag.ok'), '缺「运行中」状态标签');
    check(!!items0[1].querySelector('.tag.danger'), '缺「上次失败」标签');
    const labels = [...items0[0].querySelectorAll('button[data-action]')].map(b=>b.textContent);
    check(labels.join(',') === '运行,编辑,暂停,记录,删除', '操作按钮不对：' + labels.join(','));
    // 新建
    document.getElementById('schedule-new').click();
    await tick();
    check(!document.getElementById('schedule-form').hidden, '点「＋ 新建任务」没展开表单');
    check(document.getElementById('schedule-new').disabled, '表单开着时新建按钮没禁用');
    document.getElementById('schedule-form-name').value = '每天备份配置';
    document.getElementById('schedule-form-time').value = '07:30';
    document.getElementById('schedule-form-prompt').value = '备份 config.json';
    document.getElementById('schedule-form-readonly').checked = true;
    document.getElementById('schedule-form-save').click();
    await tick(); await tick();
    const createCall = calls.find(c => c[0] === '/api/schedules/create');
    check(createCall && createCall[1].when === 'daily 07:30' && createCall[1].name === '每天备份配置'
      && createCall[1].read_only === true, '新建请求体不对：' + JSON.stringify(createCall));
    check(document.querySelectorAll('.schedule-item').length === 3, '新建后列表没刷新');
    check(document.getElementById('schedule-form').hidden, '保存后表单没关');
    // 校验：空名字不提交、不关表单
    document.getElementById('schedule-new').click();
    await tick();
    document.getElementById('schedule-form-name').value = '';
    document.getElementById('schedule-form-prompt').value = 'x';
    const before = calls.length;
    document.getElementById('schedule-form-save').click();
    await tick();
    check(calls.length === before && !document.getElementById('schedule-form').hidden
      && document.getElementById('schedule-form-error').textContent.includes('名称'), '空名字没拦住');
    document.getElementById('schedule-form-cancel').click();
    check(document.getElementById('schedule-form').hidden && !document.getElementById('schedule-new').disabled,
      '取消后表单没关/新建按钮没恢复');
    // 编辑：回填 + 改频率
    document.querySelector('.schedule-item button[data-action="edit"]').click();
    await tick();
    check(document.getElementById('schedule-form-title').textContent.includes('编辑')
      && document.getElementById('schedule-form-name').value === '每天早上检查磁盘'
      && document.getElementById('schedule-form-mode').value === 'daily'
      && document.getElementById('schedule-form-time').value === '09:00', '编辑表单没回填');
    document.getElementById('schedule-form-mode').value = 'every';
    setScheduleFormMode('every');
    document.getElementById('schedule-form-count').value = '2';
    document.getElementById('schedule-form-unit').value = 'h';
    document.getElementById('schedule-form-name').value = '改成每两小时检查';
    document.getElementById('schedule-form-save').click();
    await tick(); await tick();
    const updateCall = calls.find(c => c[0] === '/api/schedules/update');
    check(updateCall && updateCall[1].id === 'sch1' && updateCall[1].when === 'every 2h',
      '编辑请求体不对：' + JSON.stringify(updateCall));
    check(document.body.textContent.includes('改成每两小时检查'), '编辑后列表没更新');
    // 未启用时：显示提示，新建按钮禁用
    api = async (path) => path.startsWith('/api/schedules?')
      ? {enabled:false, tasks:[], notifications:[]} : priorApi(path);
    await refreshSchedules(false);
    await tick();
    check(!document.getElementById('schedule-disabled').hidden, '未启用时没显示提示');
    check(document.getElementById('schedule-new').disabled, '未启用时新建按钮没禁用');
    check(document.querySelectorAll('.schedule-item').length === 0, '未启用时不该渲染任务列表');
    api = priorApi;
    closeScheduleForm?.();
  }
  console.log('BENBEN_UI_OK');
})().catch(e=>console.error('BENBEN_UI_FAIL '+e.stack));
'''

# 手机/平板专项：390 和 820/1024 各跑一遍（上一条 CHECK 只跑 1280/390）。
MOBILE_CHECK = r'''
(async () => {
  const check = (ok, name) => { if (!ok) throw Error(name); };
  const el = id => document.getElementById(id);
  const size = sel => { const n = document.querySelector(sel); if (!n) throw Error('找不到 ' + sel); return parseFloat(getComputedStyle(n).fontSize); };
  // 分页的会话格子是懒建的：先把当前这一格建出来，不然 .session-log 不存在。
  if (!document.querySelector('.session-log')) { currentSession = 't-mobile'; switchToPane('t-mobile'); }
  // 1) 输入框字号：iOS Safari 聚焦 <16px 会放大页面。768/820 的 iPad 竖屏
  //    以前在 760 断点之外，仍然是 14px。
  const fs = size('#input');
  check(fs >= 16, '输入框字号 ' + fs + 'px < 16px（iOS 会放大页面），innerWidth=' + innerWidth);
  check(size('#prefs-search') >= 16, '设置搜索框字号小于 16px');
  // 2) 消息区双击是「看大图」，不能被浏览器抢去当成双击缩放。
  const log = document.querySelector('.session-log');
  check(getComputedStyle(log).touchAction === 'manipulation',
    '会话区 touch-action 不是 manipulation：' + getComputedStyle(log).touchAction);
  if (innerWidth <= 760) {
    // 3) 触控目标：侧栏那排按钮以前 26px 高（HIV 建议 44，材料 48）。
    const small = [];
    for (const sel of ['#new', '#trash-open', '#sidebar-collapse', '#workspace-new', '#tc-open']) {
      const node = el(sel.replace('#', ''));
      if (!node) continue;
      const r = node.getBoundingClientRect();
      if (r.width === 0 || r.height === 0) continue;
      if (r.height < 36 || r.width < 32) small.push(sel + ' ' + Math.round(r.width) + 'x' + Math.round(r.height));
    }
    check(!small.length, '触控目标小于 36px：' + small.join(', '));
    // 4) 会话行：触屏上没有右键，行尾「⋯」和长按都要能弹出同一张菜单。
    const priorRows = sessionRows;
    sessionRows = [{uuid: 't1', title: '触屏会话', pinned: true}];
    renderSessionRows();
    const row = sessionsEl.querySelector('.session-row .session');
    check(row && row.getBoundingClientRect().height >= 36,
      '会话行太矮：' + (row ? row.getBoundingClientRect().height : 'null'));
    const kebab = sessionsEl.querySelector('.session-kebab');
    check(kebab && getComputedStyle(kebab).display !== 'none', '触屏上看不到会话「⋯」入口');
    kebab.click();
    check(!el('session-menu').hidden, '点「⋯」没弹出会话菜单');
    hideSessionMenu();
    // 长按 500ms 弹出同一张菜单，松手那一次 click 不能把会话打开。
    const priorSession = currentSession;
    row.dispatchEvent(new PointerEvent('pointerdown',
      {pointerType: 'touch', clientX: 40, clientY: 60, bubbles: true}));
    await new Promise(r => setTimeout(r, 620));
    check(!el('session-menu').hidden, '长按会话没弹出操作菜单');
    row.dispatchEvent(new PointerEvent('pointerup', {pointerType: 'touch', bubbles: true}));
    row.dispatchEvent(new MouseEvent('click', {bubbles: true}));
    check(currentSession === priorSession, '长按松手仍把会话打开了');
    hideSessionMenu();
    // 手指滑动（滚动列表）不算长按。
    row.dispatchEvent(new PointerEvent('pointerdown',
      {pointerType: 'touch', clientX: 40, clientY: 60, bubbles: true}));
    row.dispatchEvent(new PointerEvent('pointermove',
      {pointerType: 'touch', clientX: 40, clientY: 120, bubbles: true}));
    await new Promise(r => setTimeout(r, 620));
    check(el('session-menu').hidden, '滑动列表时不应弹出会话菜单');
    // 多选状态下长按进批量菜单，和右键一致。
    selectSession('t1', 'toggle');
    row.dispatchEvent(new PointerEvent('pointerdown',
      {pointerType: 'touch', clientX: 40, clientY: 60, bubbles: true}));
    await new Promise(r => setTimeout(r, 620));
    check(!el('session-menu-multi').hidden, '多选时长按没进批量菜单');
    hideMultiMenu();
    clearSelection();
    sessionRows = priorRows;
    renderSessionRows();
    // 5) 忙时底部一排五个按钮：窄屏用短文案、不换行、不贴屏幕右缘。
    //    以前 360 宽放不下，把「停止」挤到第二行，底栏拔高 43px 压掉消息区。
    const pane = sessionPanes.get(curPaneKey) || paneFor(curPaneKey);
    pane.busy = true; pane.controller = new AbortController();
    syncSessionControls();
    const right = document.querySelector('.composer-right');
    const shown = ['queue-send','guide-send','guide-interrupt','pause','stop']
      .map(id => el(id)).filter(b => !b.hidden && getComputedStyle(b).display !== 'none');
    const rowTops = new Set(shown.map(b => Math.round(b.getBoundingClientRect().top)));
    check(shown.length >= 4 && rowTops.size === 1,
      '忙时按钮换行了：' + JSON.stringify(shown.map(b => b.id + '@' + Math.round(b.getBoundingClientRect().top))));
    // innerText 只看得到显示出来的那个 span（长短两版都在 DOM 里）。
    const labels = shown.map(b => b.innerText.trim());
    check(labels.every(t => t.length >= 1 && t.length <= 2), '窄屏应显示短文案：' + JSON.stringify(labels));
    const rightEdge = right.getBoundingClientRect().right;
    check(rightEdge <= innerWidth - 4, '按钮组贴到屏幕右缘：right=' + Math.round(rightEdge));
    const last = shown[shown.length - 1].getBoundingClientRect();
    check(last.right <= innerWidth, '「停止」被裁到屏幕外：' + Math.round(last.right));
    // 放不下时是横滑兜底，不是撑破整页。
    check(document.documentElement.scrollWidth <= innerWidth + 1,
      '忙碌按钮撑出横向滚动：' + document.documentElement.scrollWidth + '>' + innerWidth);
    pane.busy = false; pane.controller = null; syncSessionControls();
  } else {
    // 宽屏仍然是完整文案，且不换行。
    const right = document.querySelector('.composer-right');
    const pane = sessionPanes.get(curPaneKey) || paneFor(curPaneKey);
    pane.busy = true; pane.controller = new AbortController();
    syncSessionControls();
    const shown = ['queue-send','guide-send','guide-interrupt','pause','stop']
      .map(id => el(id)).filter(b => !b.hidden && getComputedStyle(b).display !== 'none');
    check(shown.length >= 4 && shown.every(b => b.innerText.trim().length >= 2),
      '宽屏文案被截短了：' + JSON.stringify(shown.map(b => b.innerText.trim())));
    check(new Set(shown.map(b => Math.round(b.getBoundingClientRect().top))).size === 1,
      '宽屏忙时按钮换行了');
    pane.busy = false; pane.controller = null; syncSessionControls();
  }
  // 底部「高级」浮层：窄屏 / 平板竖屏时 .composer-left 是可横滑容器
  // （overflow-x:auto 会连 overflow-y 一起变成 auto），absolute 的浮层会被
  // 裁得只剩一条横向滚动条。现在 fixed + 按锚点摆位，必须真能看到。
  {
    document.querySelector('#composer-more > summary').click();
    await new Promise(r => setTimeout(r, 80));
    const pop = document.querySelector('.composer-more-body');
    const r = pop.getBoundingClientRect();
    const hit = document.elementFromPoint(r.left + r.width / 2, r.top + 12);
    check(r.width > 0 && r.height > 0 && r.top >= 0 && r.bottom <= innerHeight + 1
      && r.left >= 0 && r.right <= innerWidth + 1,
      '高级浮层跑到视口外：' + JSON.stringify({t: Math.round(r.top), b: Math.round(r.bottom),
        l: Math.round(r.left), r: Math.round(r.right), iw: innerWidth, ih: innerHeight}));
    check(!!(hit && hit.closest('.composer-more-body')),
      '高级浮层被裁掉了（命中 ' + (hit ? hit.tagName + '#' + hit.id : 'null') + '） iw=' + innerWidth);
    el('composer-more').open = false;
  }
  console.log('BENBEN_UI_OK');
})().catch(e=>console.error('BENBEN_UI_FAIL '+e.stack));
'''


def find_chrome():
    """找可用的 Chrome/Chromium 可执行文件，找不到返回 None。

    除了 PATH，还要看各平台的默认安装位置：GitHub 托管的 macOS/Windows
    runner 预装了 Chrome，只是不在 PATH 里，只看 which 的话那些平台永远
    是跳过状态。
    """
    for name in ('google-chrome', 'google-chrome-stable', 'chromium', 'chromium-browser'):
        found = shutil.which(name)
        if found:
            return found
    candidates = []
    if os.name == 'nt':
        for base in (os.environ.get('PROGRAMFILES'), os.environ.get('PROGRAMFILES(X86)'),
                     os.environ.get('LOCALAPPDATA')):
            if base:
                candidates.append(os.path.join(base, 'Google', 'Chrome', 'Application', 'chrome.exe'))
        candidates.append(r'C:\Program Files\Google\Chrome\Application\chrome.exe')
        candidates.append(r'C:\Program Files (x86)\Google\Chrome\Application\chrome.exe')
    else:
        candidates.extend([
            '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
            '/Applications/Chromium.app/Contents/MacOS/Chromium',
            os.path.expanduser('~/Applications/Google Chrome.app/Contents/MacOS/Google Chrome'),
            '/snap/bin/chromium',
        ])
    for path in candidates:
        if os.path.isfile(path):
            return path
    return None


def main():
    chrome = find_chrome()
    if not chrome:
        print('SKIP: 未安装 Chrome')
        return
    src = (ROOT/'benben-agent.py').read_text()
    html = src.split('WEB_HTML = r"""', 1)[1].split('"""', 1)[0]
    html = html.replace('<head>', '<head><script>window.fetch=async()=>{throw Error("离线")};window.onerror=m=>document.title="UI_FAIL "+m;</script>', 1)
    # 按整行定义找 send，而不是子串：`async function send(` 放宽到子串后会
    # 命中注释或被注释掉的旧定义，切片起点跟着错位，报错还很难看懂。
    send_def = re.search(r'^async function send\([^)]*\)\s*\{', html, re.M)
    assert send_def, 'async function send() not found'
    start = html.index('\n(async () => {\n', send_def.start())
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
    def run_page(tmp, page, width, height, profile):
        """开一个 Chrome 跑 page 里的 check.js，等它自己报 OK/FAIL。"""
        # 等待页面主动报告结果，不用虚拟时间跳过动画帧。
        args = [chrome, '--headless', '--disable-background-networking', '--no-first-run',
                '--user-data-dir='+profile, '--window-size=%s,%s'%(width,height),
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

    with tempfile.TemporaryDirectory(dir=ROOT) as tmp:
        page = Path(tmp)/'ui.html'
        (Path(tmp)/'check.js').write_text(CHECK)
        page.write_text(html)
        for width in (1280, 390):
            run_page(tmp, page, width, 850, tmp+'/profile-'+str(width))
            print(width, 'UI_OK')
        # 手机/平板专项：390 与 iPad 竖/横（768/820/1024）。768、820 以前落在
        # 760 断点之外，输入框还是 14px，会触发 iOS 聚焦放大。
        mobile_dir = Path(tmp)/'mobile'
        mobile_dir.mkdir()
        mobile_page = mobile_dir/'ui.html'
        (mobile_dir/'check.js').write_text(MOBILE_CHECK)
        mobile_page.write_text(html)
        for width, height in ((390, 844), (768, 1024), (820, 1180), (1024, 768)):
            run_page(tmp, mobile_page, width, height, tmp+'/mprofile-'+str(width))
            print('mobile', width, 'UI_OK')


if __name__ == '__main__':
    main()
