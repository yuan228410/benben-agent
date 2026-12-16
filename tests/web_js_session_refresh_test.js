// 直接运行内嵌的列表刷新函数，控制响应顺序，无浏览器和网络依赖。
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync(require('node:path').join(__dirname, '../benben-agent.py'), 'utf8');
const pending = [];
const ctx = {
  URLSearchParams, SESSION_PAGE_SIZE: 20, sessionOffset: 1,
  sessionRows: [{uuid: 'a', dotError: true}], sessionArchivedEl: {checked: false},
  statusEl: {}, renderSessionRows() {}, updateSettingsSummary() {},
  api: url => new Promise((resolve, reject) => pending.push({url, resolve, reject})),
};
vm.runInNewContext(source.slice(source.indexOf('let sessionListRequest ='),
  source.indexOf('sessionArchivedEl.addEventListener')), ctx);
(async () => {
  const page = ctx.loadSessions(false);
  await ctx.loadSessions(false);
  assert.equal(pending.length, 1);
  const reset = ctx.loadSessions();
  assert.match(pending[1].url, /offset=0/);
  pending[1].resolve({sessions: [{uuid: 'a'}]});
  await reset;
  pending[0].resolve({sessions: [{uuid: 'old'}]});
  await page;
  assert.deepEqual(ctx.sessionRows, [{uuid: 'a', dotError: true}]);
  const failed = ctx.loadSessions();
  pending[2].reject(new Error('offline'));
  await failed;
  assert.equal(ctx.sessionOffset, 1);
  assert.equal(ctx.sessionRows[0].uuid, 'a');
  assert.match(ctx.statusEl.textContent, /offline/);
  ctx.formatBytes = n => n + ' B';
  ctx.nodes = {meta: {}, button: {}};
  ctx.sessionRows.push({uuid: 'b', count: 9});
  vm.runInNewContext(source.slice(source.indexOf('const sessionMetaNodes ='),
    source.indexOf('function sessionRowEl(')) + '\nsessionMetaNodes.set(sessionRows[0], nodes);', ctx);
  const refresh = ctx.loadSessions();
  ctx.updateSessionStats('a', {count: 2, size: 120, estimated: true});
  assert.match(ctx.nodes.meta.textContent, /约 2 条 · 约 120 B/);
  assert.equal(ctx.sessionRows[1].count, 9);
  ctx.updateSessionStats('a', {count: 3, size: 256, estimated: false});
  assert.equal(ctx.nodes.meta.textContent, 'a · 3 条 · 256 B');
  assert.match(ctx.nodes.button.title, /大小: 256 B/);
  pending[3].resolve({sessions: [{uuid:'a', count:1, size:12}]});
  await refresh;
  assert.equal(ctx.sessionRows[0].count, 3);
  assert.equal(ctx.sessionRows[0].size, 256);
  console.log('侧栏运行中更新、结束校准、会话隔离与乱序刷新通过');
})().catch(error => { console.error(error); process.exitCode = 1; });
