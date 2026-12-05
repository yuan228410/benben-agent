// 回归测试：删光一个工作区里的会话，工作区本身不能从侧栏消失。
//
// 以前侧栏的分组是从会话列表派生的：renderSessionRows 遍历 sessionRows，
// 按 workspace 分桶。会话删光 -> 没有行 -> 那个工作区的组整个不见了。
// 用户看到的现象就是"删会话顺带把工作区删了"。
//
// 现在工作区列表（workspaceList）才是权威：组按它渲染，没会话的工作区
// 照样列出，只是内容写着"没有会话"。
//
// Run: node web_js_workspace_group_test.js <path-to-benben-web.js>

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

function fakeEl(id) {
  const target = {
    id: id || "", open: false, value: "", innerHTML: "",
    innerText: "", hidden: false, checked: false, disabled: false, readOnly: false,
    selected: false, scrollTop: 0, scrollHeight: 0, clientHeight: 0,
    childElementCount: 0, files: [], children: [], dataset: {},
    style: {
      _v: {},
      setProperty(k, v) { this._v[k] = v; },
      getPropertyValue(k) { return this._v[k] || ""; },
      removeProperty(k) { delete this._v[k]; },
    },
    classList: { add() {}, remove() {}, toggle() {}, contains() { return false; } },
    addEventListener() {}, removeEventListener() {}, dispatchEvent() { return true; },
    appendChild(child) { this.children.push(child); return child; },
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
    animate() { return { cancel() {}, finished: Promise.resolve() }; },
  };
  // textContent 在真实 DOM 里会汇总子节点的文字，赋值则会清掉子节点。
  // 这里得跟上，否则读不到组头和组内容。
  let ownText = "";
  Object.defineProperty(target, "textContent", {
    get() {
      let out = ownText;
      for (const child of target.children) {
        out += (child && child.textContent) || "";
      }
      return out;
    },
    set(value) {
      ownText = String(value === null || value === undefined ? "" : value);
      target.children = [];
      target.childElementCount = 0;
    },
    enumerable: true,
    configurable: true,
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
  createElement() { return fakeEl(); },
  createTextNode(text) { return { textContent: text }; },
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

function jsonResponse(body) {
  return Promise.resolve({
    ok: true, status: 200, body: null,
    text() { return Promise.resolve(JSON.stringify(body)); },
  });
}

function fetchStub(url) {
  const target = String(url);
  if (target.indexOf("/api/runtime") >= 0) {
    return jsonResponse({ busy: false, waiting: false, session: "aaaaaaaa", model: "m", workspace: "/tmp" });
  }
  if (target.indexOf("/api/sessions") >= 0) {
    return jsonResponse({ sessions: [], total: 0, workspaces: [] });
  }
  if (target.indexOf("/api/new") >= 0) return jsonResponse({ pending: "bbbbbbbb", session: null });
  return jsonResponse({});
}

const ctx = {
  console, document,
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

  // 侧栏容器：记下渲染出来的组头和组内容。
  const sessionsEl = el("sessions");

  function renderedGroups() {
    // 每次渲染都会清空容器，所以从 children 里读回组头文字。
    return sessionsEl.children.map((child) => ({
      cls: child.className,
      text: child.textContent,
    }));
  }

  // --- 场景：工作区列表里有一个工作区，但它一个会话都没有 ---
  run("sessionRows = []");
  run("workspaceList = [{workspace: '/tmp/empty-ws', name: '空工作区', pinned: false}]");
  run("renderSessionRows")();

  const groups = renderedGroups();
  check("the workspace is still listed", groups.length === 1, JSON.stringify(groups));
  check("the group carries the workspace name",
    groups.length === 1 && groups[0].text.indexOf("空工作区") >= 0,
    JSON.stringify(groups));
  check("an empty workspace says so",
    groups.length === 1 && groups[0].text.indexOf("没有会话") >= 0,
    JSON.stringify(groups));

  // --- 场景：工作区列表为空，但会话里有工作区（老会话）---
  // 会话里有的工作区必须显示，哪怕它不在工作区表里。
  run("workspaceList = []");
  run("sessionRows = [{uuid: 'aaaaaaaa', workspace: '/tmp/legacy-ws', workspace_name: '老工作区', pinned: false, date: '20261204', title: 't', size: 1, count: 1}]");
  run("renderSessionRows")();

  const legacy = renderedGroups();
  check("a workspace seen only in the sessions still shows up",
    legacy.length === 1 && legacy[0].text.indexOf("老工作区") >= 0,
    JSON.stringify(legacy));

  // --- 场景：空工作区和有会话的工作区并存 ---
  run("workspaceList = [{workspace: '/tmp/empty-ws', name: '空工作区', pinned: false}]");
  run("sessionRows = [{uuid: 'aaaaaaaa', workspace: '/tmp/busy-ws', workspace_name: '忙工作区', pinned: false, date: '20261204', title: 't', size: 1, count: 1}]");
  run("renderSessionRows")();

  const both = renderedGroups();
  check("both workspaces are listed", both.length === 2, JSON.stringify(both));
  check("the empty one is marked as empty",
    both.some((g) => g.text.indexOf("空工作区") >= 0 && g.text.indexOf("没有会话") >= 0),
    JSON.stringify(both));
  check("the busy one is not marked as empty",
    both.some((g) => g.text.indexOf("忙工作区") >= 0 && g.text.indexOf("没有会话") < 0),
    JSON.stringify(both));

  // --- 场景：置顶的工作区排在前面 ---
  run("workspaceList = [{workspace: '/tmp/empty-ws', name: '空工作区', pinned: false}, {workspace: '/tmp/pin-ws', name: '置顶区', pinned: true}]");
  run("sessionRows = []");
  run("renderSessionRows")();

  const pinned = renderedGroups();
  check("the pinned workspace comes first",
    pinned.length === 2 && pinned[0].text.indexOf("置顶区") >= 0,
    JSON.stringify(pinned));

  console.log();
  if (failures) {
    console.log("FAILURES: " + failures);
    process.exit(1);
  }
  console.log("all workspace group checks passed");
})();
