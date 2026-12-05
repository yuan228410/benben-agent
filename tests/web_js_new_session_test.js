// 回归测试：侧栏"+ 新建"不能因为事件对象当参数而崩掉。
//
// openNewSessionDialog(workspace) 里的 workspace 是"工作区路径"这个字符串。
// 以前把它直接挂成 onclick，于是浏览器把 Event 对象当成第一个实参传进来，
// (workspace || "").trim() 就变成 Event.trim()，抛
// "Uncaught TypeError: (workspace || "").trim is not a function"。
//
// 这里验证三件事：
//   1. 直接调用（不传参 / 传 Event）不抛异常；
//   2. 按钮的 onclick 无论怎么被触发都不抛异常；
//   3. 传字符串路径时，预填的确实是那个路径。
//
// Run: node web_js_new_session_test.js <path-to-benben-web.js>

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
    return jsonResponse({ sessions: [], total: 0 });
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

  // const/let 声明的顶层变量不会挂到 ctx 上，用 runInContext 取同一个作用域。
  const run = (code) => vm.runInContext(code, ctx);

  // --- 1. 传事件对象不能崩 ---
  const fakeEvent = { type: "click", target: el("new") };
  let threw = null;
  try {
    run("openNewSessionDialog")(fakeEvent);
  } catch (err) {
    threw = err;
  }
  check("an event object does not break the dialog", threw === null, threw && threw.message);

  // --- 2. 不传参数也不能崩 ---
  threw = null;
  try {
    run("openNewSessionDialog")();
  } catch (err) {
    threw = err;
  }
  check("no argument does not break the dialog", threw === null, threw && threw.message);

  // --- 3. 传字符串时预填的就是这个路径 ---
  run("openNewSessionDialog")("/tmp/demo-workspace");
  check(
    "a workspace path is prefilled into the input",
    el("new-session-workspace").value === "/tmp/demo-workspace",
    el("new-session-workspace").value,
  );

  // --- 4. 按钮的 onclick 触发时不崩 ---
  // 按钮在脚本里是 "new"，浏览器会把事件对象传给 onclick。
  threw = null;
  try {
    el("new").onclick(fakeEvent);
  } catch (err) {
    threw = err;
  }
  check("clicking the new button does not break", threw === null, threw && threw.message);

  // --- 5. 事件对象不会污染预填值 ---
  // 传完事件对象之后，预填的仍然是全局工作空间，不是 "[object Object]"。
  run("globalWorkspace = '/tmp/global-ws'");
  run("openNewSessionDialog")(fakeEvent);
  check(
    "an event object never lands in the workspace input",
    el("new-session-workspace").value === "/tmp/global-ws",
    el("new-session-workspace").value,
  );

  console.log();
  if (failures) {
    console.log("FAILURES: " + failures);
    process.exit(1);
  }
  console.log("all new-session checks passed");
})();
