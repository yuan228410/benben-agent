// 回归测试：工作区默认模型（前端部分）。
//
//   * 侧栏组头：钉了模型的工作区带一个「◆ model」标记；右键菜单项文案反映
//     当前状态（跟全局 / 已钉 X）。
//   * askSelect：通用的单选对话框（prompt-modal 加的 select 模式），确定给
//     value 字符串、取消给 null；value 可以是空串（= 跟全局）。
//   * 新建会话弹窗的模型下拉：默认项 = 弹窗里当前工作区的模型（没有就全局）；
//     换工作区时跟着变，但用户手动选过就不再覆盖；提交时和默认项相同就不钉。
//
// Run: node web_js_workspace_model_test.js <path-to-benben-web.js>

const fs = require("fs");
const vm = require("vm");

const js = fs.readFileSync(process.argv[2], "utf8");

let failures = 0;
function check(name, cond, detail) {
  if (cond) console.log("ok   " + name);
  else {
    console.log("FAIL " + name + (detail === undefined ? "" : " " + detail));
    failures += 1;
  }
}

class Option {
  constructor(text, value) { this.textContent = text; this.value = value; this.selected = false; }
}

function fakeEl(id) {
  const target = {
    id: id || "", open: false, value: "", innerHTML: "", innerText: "", hidden: false,
    checked: false, disabled: false, readOnly: false, selected: false,
    scrollTop: 0, scrollHeight: 0, clientHeight: 0, childElementCount: 0,
    files: [], children: [], dataset: {}, className: "",
    style: {
      _v: {},
      setProperty(k, v) { this._v[k] = v; },
      getPropertyValue(k) { return this._v[k] || ""; },
      removeProperty(k) { delete this._v[k]; },
    },
    classList: { add() {}, remove() {}, toggle() {}, contains() { return false; } },
    addEventListener() {}, removeEventListener() {}, dispatchEvent() { return true; },
    appendChild(child) { this.children.push(child); this.childElementCount = this.children.length; return child; },
    append() {}, prepend() {}, insertBefore(child) { return child; },
    removeChild(child) { return child; }, remove() {},
    replaceChildren() { this.children = []; this.childElementCount = 0; },
    setAttribute() {}, removeAttribute() {}, getAttribute() { return null; },
    hasAttribute() { return false; }, focus() {}, blur() {}, click() {},
    scrollIntoView() {}, scrollTo() {}, closest() { return null; },
    matches() { return false; }, querySelector() { return fakeEl(); },
    querySelectorAll() { return []; }, getContext() { return {}; },
    toDataURL() { return ""; }, cloneNode() { return fakeEl(); },
    contains() { return false; },
    setSelectionRange() {},
    animate() { return { cancel() {}, finished: Promise.resolve() }; },
  };
  // <select> 的 add() 和 options：askSelect / syncSessionModel 会用到。
  target.add = (opt) => { target.children.push(opt); return opt; };
  Object.defineProperty(target, "options", { get() { return target.children; }, enumerable: true });
  let ownText = "";
  let ownHtml = "";
  Object.defineProperty(target, "innerHTML", {
    get() { return ownHtml; },
    set(value) {
      ownHtml = String(value === null || value === undefined ? "" : value);
      ownText = ownHtml.replace(/<[^>]*>/g, "");
    },
    enumerable: true, configurable: true,
  });
  Object.defineProperty(target, "textContent", {
    get() {
      let out = ownText;
      for (const child of target.children) out += (child && child.textContent) || "";
      return out;
    },
    set(value) {
      ownText = String(value === null || value === undefined ? "" : value);
      target.children = [];
      target.childElementCount = 0;
    },
    enumerable: true, configurable: true,
  });
  return new Proxy(target, {
    get(obj, prop) {
      if (prop in obj) return obj[prop];
      if (prop === Symbol.toPrimitive) return () => "";
      if (prop === "then") return undefined;
      return () => fakeEl();
    },
    set(obj, prop, value) { obj[prop] = value; return true; },
  });
}

const elements = new Map();
function el(id) {
  if (!elements.has(id)) elements.set(id, fakeEl(id));
  return elements.get(id);
}

const document = {
  getElementById: el,
  createElement(tag) { const n = fakeEl(); n.tag = tag; return n; },
  createTextNode(text) { return { textContent: text }; },
  createDocumentFragment() {
    const frag = fakeEl("#fragment");
    frag.appendChild = (child) => { frag.children.push(child); return child; };
    return frag;
  },
  querySelector() { return fakeEl(); },
  querySelectorAll() { return []; },
  addEventListener() {}, removeEventListener() {},
  body: fakeEl("body"), documentElement: fakeEl("html"), head: fakeEl("head"),
  readyState: "complete", title: "", cookie: "", hidden: false,
};
document.body.parentNode = document.documentElement;
document.documentElement.parentNode = document;

const storage = {
  store: {},
  getItem(k) { return k in this.store ? this.store[k] : null; },
  setItem(k, v) { this.store[k] = String(v); },
  removeItem(k) { delete this.store[k]; },
};

// ---- 可控的服务端 ----
const SID = "aaaaaaaa";
const GLOBAL = { connection: "main", model: "global-model" };
const MODELS = [
  { connection: "main", provider: "custom", model: "global-model", configured: true, has_key: true },
  { connection: "second", provider: "custom", model: "second-model", configured: true, has_key: true },
];
let sessionsResponse = { sessions: [], total: 0, workspaces: [] };
// /api/sessions 带回工作区列表，loadSessions() 会用它覆盖 workspaceList。
// 右键菜单设完模型会 await loadSessions()，所以这里得返回带模型的那份，
// 不然后面新建弹窗查不到工作区模型。
const WORKSPACES = [
  { workspace: "/tmp/ws-a", name: "A", pinned: false },
  { workspace: "/tmp/ws-b", name: "B", pinned: false, model: { connection: "second", model: "second-model" } },
];
const posted = [];   // 记录 POST 请求，断言前端发了什么

function jsonResponse(body) {
  return Promise.resolve({
    ok: true, status: 200, body: null,
    text() { return Promise.resolve(JSON.stringify(body)); },
  });
}
function fetchStub(url, init) {
  const target = String(url);
  const method = String((init && init.method) || "GET").toUpperCase();
  if (method === "POST") {
    let body = null;
    try { body = init && init.body ? JSON.parse(init.body) : null; } catch (_) {}
    posted.push({ url: target, body });
    if (target.indexOf("/api/workspace/model") >= 0) return jsonResponse({ ok: true, model: body.model ? { connection: body.connection || "", model: body.model } : null });
    if (target.indexOf("/api/new") >= 0) return jsonResponse({ session: SID, messages: [], workspace: "/tmp/ws-b" });
    return jsonResponse({ ok: true });
  }
  if (target.indexOf("/api/session/models") >= 0) return jsonResponse({ models: MODELS, current: GLOBAL });
  if (target.indexOf("/api/sessions") >= 0) return jsonResponse({ ...sessionsResponse, workspaces: WORKSPACES });
  if (target.indexOf("/api/runtime") >= 0) return jsonResponse({ busy: false, waiting: false, session: SID, model: GLOBAL.model, connection: GLOBAL.connection, workspace: "/tmp" });
  return jsonResponse({});
}

const ctx = {
  console, document, Option,
  window: {
    addEventListener() {}, removeEventListener() {},
    matchMedia() { return { matches: false, addEventListener() {}, addListener() {} }; },
    innerWidth: 1200, innerHeight: 800,
  },
  localStorage: storage,
  navigator: { userAgent: "node" },
  location: { search: "", href: "http://localhost/" },
  fetch: fetchStub, setTimeout, clearTimeout,
  setInterval() { return 0; }, clearInterval() {},
  requestAnimationFrame(fn) { return setTimeout(fn, 0); }, cancelAnimationFrame() {},
  AbortController, TextDecoder, TextEncoder, URLSearchParams, URL,
  Promise, Map, Set, Date, Math, JSON, Object, Array, String, Number, Boolean,
  Error, RegExp, Intl, Uint8Array, Buffer,
  performance: { now: () => Date.now() },
  getComputedStyle() { return { getPropertyValue() { return ""; } }; },
};
ctx.window.document = document;
ctx.window.localStorage = storage;
ctx.globalThis = ctx;
ctx.self = ctx.window;

vm.createContext(ctx);
try {
  vm.runInContext(js, ctx, { filename: "benben-web.js" });
} catch (err) {
  console.log("FAIL script loads " + err.message);
  process.exit(1);
}

(async () => {
  await new Promise((r) => setTimeout(r, 50));
  const run = (code) => vm.runInContext(code, ctx);
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

  // ===================================================================
  // 1. askSelect：单选对话框
  // ===================================================================
  run("promptModalEl.hidden = true");
  const p1 = run(`askSelect({ title: "t", options: [
      { value: "", label: "跟全局" },
      { value: '["second","m2"]', label: "second / m2", selected: true },
    ] })`);
  const sel = el("prompt-select");
  check("askSelect renders one <option> per item", sel.children.length === 2, sel.children.length);
  check("askSelect marks the preselected option", sel.children[1].selected === true);
  check("askSelect shows the select row and hides the input row",
    el("prompt-select-row").hidden === false && el("prompt-field-row").hidden === true);
  // 确定：返回选中项的 value
  sel.value = '["second","m2"]';
  run("_promptSubmit()");
  check("askSelect resolves to the selected value", (await p1) === '["second","m2"]', await p1);

  const p2 = run(`askSelect({ title: "t", options: [{ value: "", label: "跟全局" }] })`);
  el("prompt-select").value = "";
  run("_promptSubmit()");
  check("askSelect resolves to an empty string for the first option", (await p2) === "");

  const p3 = run(`askSelect({ title: "t", options: [{ value: "", label: "跟全局" }] })`);
  run("_promptSettle(_promptCancelValue())");
  check("askSelect resolves to null on cancel", (await p3) === null);

  // ===================================================================
  // 2. 侧栏组头：模型标记 + 右键菜单文案
  // ===================================================================
  run("sessionRows = []");
  run("workspaceList = " + JSON.stringify(WORKSPACES));
  run("renderSessionRows()");
  const groups = el("sessions").children;
  const chipsA = groups[0].children.flatMap((c) => (c.children || []).filter((k) => k && k.className === "session-workspace-model"));
  const chipsB = groups[1].children.flatMap((c) => (c.children || []).filter((k) => k && k.className === "session-workspace-model"));
  check("a workspace without a model shows no chip", chipsA.length === 0, chipsA.length);
  check("a workspace with a model shows a ◆ chip", chipsB.length === 1 && chipsB[0].textContent === "◆ second-model",
    chipsB.map((c) => c.textContent).join("|"));

  const menuBtn = el("workspace-model");
  const group = run("({workspace: '/tmp/ws-b', label: 'B', pinned: false, model: {connection: 'second', model: 'second-model'}})");
  run("openWorkspaceMenu({clientX: 10, clientY: 10}, " + JSON.stringify(group) + ")");
  check("menu item names the pinned model", menuBtn.textContent === "新会话默认模型：second-model…", menuBtn.textContent);
  run("openWorkspaceMenu({clientX: 10, clientY: 10}, {workspace: '/tmp/ws-a', label: 'A', pinned: false})");
  check("menu item says (global) when unset", menuBtn.textContent === "新会话默认模型：（跟全局）…", menuBtn.textContent);

  // ===================================================================
  // 3. 右键菜单 → 设模型：发 /api/workspace/model
  // ===================================================================
  posted.length = 0;
  run("menuWorkspace = {workspace: '/tmp/ws-a', label: 'A', pinned: false}");
  const setting = run("setWorkspaceModelFromGroupMenu()");
  await sleep(20);
  const sel3 = el("prompt-select");
  check("the dialog lists global first, then every model",
    sel3.children.length === 3 && sel3.children[0].textContent.indexOf("跟全局默认（global-model）") === 0,
    sel3.children.map((o) => o.textContent).join("|"));
  check("unset workspace preselects (global)", sel3.children[0].selected === true);
  sel3.value = '["second","second-model"]';
  run("_promptSubmit()");
  await setting;
  const req = posted.find((p) => p.url.indexOf("/api/workspace/model") >= 0);
  check("picking a model posts the pair", req && req.body.connection === "second" && req.body.model === "second-model", JSON.stringify(req && req.body));

  // 清除：选"跟全局" → model: null
  posted.length = 0;
  run("menuWorkspace = {workspace: '/tmp/ws-b', label: 'B', pinned: false, model: {connection: 'second', model: 'second-model'}}");
  const clearing = run("setWorkspaceModelFromGroupMenu()");
  await sleep(20);
  const sel4 = el("prompt-select");
  check("a pinned workspace preselects its own model", sel4.children[2].selected === true,
    sel4.children.map((o) => o.selected).join("|"));
  sel4.value = "";
  run("_promptSubmit()");
  await clearing;
  const req2 = posted.find((p) => p.url.indexOf("/api/workspace/model") >= 0);
  check("choosing (global) posts model:null", req2 && req2.body.model === null, JSON.stringify(req2 && req2.body));

  // 钉的模型不在列表里也要能选到它（并且能从它切走）
  posted.length = 0;
  run("menuWorkspace = {workspace: '/tmp/ws-c', label: 'C', pinned: false, model: {connection: 'gone', model: 'old-model'}}");
  const stale = run("setWorkspaceModelFromGroupMenu()");
  await sleep(20);
  const sel5 = el("prompt-select");
  const last = sel5.children[sel5.children.length - 1];
  check("a stale pinned model is listed and preselected",
    sel5.children.length === 4 && /old-model（不在当前列表）/.test(last.textContent) && last.selected === true,
    sel5.children.map((o) => o.textContent).join("|"));
  run("_promptSettle(_promptCancelValue())");
  await stale;

  // ===================================================================
  // 4. 新建弹窗：默认项随工作区；手选后不被覆盖；相同不钉
  // ===================================================================
  run("newSessionWorkspaceEl.value = '/tmp/ws-b'");
  await run("loadNewSessionModels()");
  const picker = el("new-session-model");
  check("the dialog picker lists every model", picker.children.length === 2, picker.children.map((o) => o.textContent).join("|"));
  check("the dialog defaults to the workspace model",
    picker.value === '["second","second-model"]', picker.value);
  check("picked() is null when the default is left alone", run("newSessionModelPicked()") === null);

  // 换到没设模型的工作区 → 跟全局
  run("newSessionWorkspaceEl.value = '/tmp/ws-a'");
  run("syncNewSessionModelDefault()");
  check("switching to an unset workspace defaults to the global model",
    picker.value === '["main","global-model"]', picker.value);

  // 换到没登记的路径 → 也跟全局
  run("newSessionWorkspaceEl.value = '/tmp/brand-new'");
  run("syncNewSessionModelDefault()");
  check("an unregistered path defaults to the global model too",
    picker.value === '["main","global-model"]', picker.value);

  // 用户手选后再换工作区：不覆盖
  picker.value = '["second","second-model"]';
  run("newSessionModelTouched = true");
  run("newSessionWorkspaceEl.value = '/tmp/ws-a'");
  run("syncNewSessionModelDefault()");
  check("a manual choice survives a workspace change",
    picker.value === '["second","second-model"]', picker.value);
  check("picked() returns the manual choice", JSON.stringify(run("newSessionModelPicked()")) === JSON.stringify({ connection: "second", model: "second-model" }));

  // 重新打开弹窗：touched 复位，默认回到工作区模型
  run("newSessionWorkspaceEl.value = '/tmp/ws-b'");
  await run("loadNewSessionModels()");
  check("reopening the dialog resets to the workspace default",
    picker.value === '["second","second-model"]' && run("newSessionModelTouched") === false, picker.value);

  // 工作区钉的模型不在列表里：补一项并默认选中
  run("workspaceList.push({workspace: '/tmp/ws-d', name: 'D', pinned: false, model: {connection: 'gone', model: 'old-model'}})");
  run("newSessionWorkspaceEl.value = '/tmp/ws-d'");
  await run("loadNewSessionModels()");
  check("a stale workspace model is added to the list and selected",
    picker.children.length === 3 && picker.value === '["gone","old-model"]', picker.children.map((o) => o.textContent).join("|"));

  // ===================================================================
  // 5. newSession()：默认项不动 → 不调 /api/model；手选 → 调
  // ===================================================================
  run("currentSession = null"); run("sessionPanes.clear()"); run("curPaneKey = null");
  run("newSessionWorkspaceEl.value = '/tmp/ws-b'");
  await run("loadNewSessionModels()");
  posted.length = 0;
  await run("newSession('/tmp/ws-b', true, '', null)");
  const modelCalls = posted.filter((p) => p.url.indexOf("/api/model") >= 0 && p.url.indexOf("/info") < 0);
  check("leaving the default alone does not pin via /api/model (backend inherits)", modelCalls.length === 0, JSON.stringify(modelCalls.map((p) => p.body)));
  check("/api/new was called without a model field",
    posted.some((p) => p.url.indexOf("/api/new") >= 0 && p.body && !("model" in p.body)));

  run("newSessionWorkspaceEl.value = '/tmp/ws-b'");
  await run("loadNewSessionModels()");
  picker.value = '["main","global-model"]';
  run("newSessionModelTouched = true");
  posted.length = 0;
  await run("newSession('/tmp/ws-b', true, '', null)");
  const pin = posted.find((p) => p.url.indexOf("/api/model") >= 0 && p.url.indexOf("/info") < 0);
  check("a manual choice is pinned on the new session via /api/model",
    pin && pin.body.session === SID && pin.body.model === "global-model" && pin.body.connection === "main",
    JSON.stringify(pin && pin.body));

  console.log();
  if (failures) {
    console.log("FAILURES: " + failures);
    process.exit(1);
  }
  console.log("all workspace-model checks passed");
})();
