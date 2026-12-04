// 验证侧栏状态圆点：跑着、等你确认、出错，以及新会话的占位行。
//
// 这些状态只有在前端合成，服务端只知道"在不在跑、是不是在等确认"，不记
// "上一轮出错了"。合成逻辑一旦错，用户看到的就是错的状态：以为空闲却还
// 在跑、以为在跑其实早就停了、或者新会话在侧栏里根本不存在。
//
// Run: node web_js_dot_state_test.js <path-to-benben-web.js>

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
    id: id || "", open: false, value: "", textContent: "", innerHTML: "",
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
    return jsonResponse({
      sessions: [
        { uuid: "aaaaaaaa", title: "已有会话A", date: "20261204", count: 1, size: 10, running: "idle" },
      ],
      total: 1,
    });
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

  // const 声明的顶层变量不会挂到 ctx 上，用 runInContext 取同一个作用域。
  const run = (code) => vm.runInContext(code, ctx);
  const dotState = (row) => run("sessionDotState")(row);
  const setPane = (key, pane) => run("sessionPanes").set(key, pane);
  const delPane = (key) => run("sessionPanes").delete(key);
  const setRows = (rows) => { run("sessionRows").length = 0; rows.forEach((r) => run("sessionRows").push(r)); };

  // --- 状态合成 ---
  const busyRow = { uuid: "aaaaaaaa", running: "idle" };
  setPane("aaaaaaaa", { busy: false, waiting: false });
  check("idle when nothing is running", dotState(busyRow) === "",
        dotState(busyRow));

  setPane("aaaaaaaa", { busy: true, waiting: false });
  check("running while a turn is in flight",
        dotState(busyRow) === "running", dotState(busyRow));

  setPane("aaaaaaaa", { busy: true, waiting: true });
  check("waiting while an approval is pending",
        dotState(busyRow) === "waiting", dotState(busyRow));

  // 本地不知道（比如刷新后还没 reconcile），服务端说是 waiting。
  delPane("aaaaaaaa");
  const serverWaiting = { uuid: "aaaaaaaa", running: "waiting" };
  check("server-side waiting is honoured",
        dotState(serverWaiting) === "waiting", dotState(serverWaiting));

  // 出错标记：服务端不记这个，只有前端知道。
  const errorRow = { uuid: "aaaaaaaa", running: "idle", dotError: true };
  check("error dot from the local flag",
        dotState(errorRow) === "error", dotState(errorRow));

  // 重新跑起来时错误标记要被清掉。
  const row = { uuid: "aaaaaaaa", running: "idle", dotError: true };
  setRows([row]);
  setPane("aaaaaaaa", { busy: true, waiting: false });
  run("syncSessionDots")();
  check("error clears when the session runs again",
        row.dotError === false && row.running === "running",
        "dotError=" + row.dotError + " running=" + row.running);

  // --- 新会话的 id ---
  // 新会话一创建就有最终 id，前端不再维护"占位 id"这套状态；
  // 未落盘的会话由 /api/sessions 带出来（后端 unsaved_ids），侧栏照样有它。
  delPane("aaaaaaaa");
  run("currentSession = 'cccccccc'");
  check("the id of a new conversation is already final",
        run("activeSessionId")() === "cccccccc", run("activeSessionId")());

  run("currentSession = null");
  check("no id before a conversation exists",
        run("activeSessionId")() === "", run("activeSessionId")());

  console.log();
  if (failures) {
    console.log("FAILURES: " + failures);
    process.exit(1);
  }
  console.log("all dot state checks passed");
})();
