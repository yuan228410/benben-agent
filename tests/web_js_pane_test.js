// Exercises the browser-side session bookkeeping with a fake DOM.
//
// The important case: a brand new conversation starts under a placeholder id,
// and the first turn hands back the real session id. The pane holding the
// rendered message has to move with it, otherwise the next message opens a
// second, empty pane and hides the one with the content -- the user sees the
// first message and its reply vanish until they reload.
//
// Run: node web_js_pane_test.js <path-to-benben-web.js>

const fs = require("fs");
const vm = require("vm");

const js = fs.readFileSync(process.argv[2], "utf8");

function fakeEl(id) {
  const target = {
    id: id || "",
    open: false,
    value: "",
    textContent: "",
    innerHTML: "",
    innerText: "",
    hidden: false,
    checked: false,
    disabled: false,
    readOnly: false,
    selected: false,
    scrollTop: 0,
    scrollHeight: 0,
    clientHeight: 0,
    offsetWidth: 0,
    offsetHeight: 0,
    files: [],
    children: [],
    childNodes: [],
    dataset: {},
    // 真实浏览器里 style 是 CSSStyleDeclaration，既有属性赋值也有
    // setProperty()。主题色卡走的就是 setProperty，桩里得跟上。
    style: {
      _v: {},
      setProperty(k, v) { this._v[k] = v; },
      getPropertyValue(k) { return this._v[k] || ""; },
      removeProperty(k) { delete this._v[k]; },
    },
    classList: {
      add() {},
      remove() {},
      toggle() {},
      contains() { return false; },
    },
    addEventListener() {},
    removeEventListener() {},
    dispatchEvent() { return true; },
    appendChild(child) { return child; },
    append() {},
    prepend() {},
    insertBefore(child) { return child; },
    removeChild(child) { return child; },
    remove() {},
    replaceChildren() {},
    setAttribute() {},
    removeAttribute() {},
    getAttribute() { return null; },
    hasAttribute() { return false; },
    focus() {},
    blur() {},
    click() {},
    scrollIntoView() {},
    scrollTo() {},
    closest() { return null; },
    matches() { return false; },
    querySelector() { return fakeEl(); },
    querySelectorAll() { return []; },
    getContext() { return {}; },
    toDataURL() { return "data:image/png;base64,"; },
    cloneNode() { return fakeEl(); },
    contains() { return false; },
    animate() {
      return { cancel() {}, finished: Promise.resolve() };
    },
  };
  return new Proxy(target, {
    get(obj, prop) {
      if (prop in obj) return obj[prop];
      if (prop === Symbol.toPrimitive) return () => "";
      if (prop === "then") return undefined;
      return () => fakeEl();
    },
    set(obj, prop, value) {
      obj[prop] = value;
      return true;
    },
  });
}

const elements = new Map();
const document = {
  getElementById(id) {
    if (!elements.has(id)) elements.set(id, fakeEl(id));
    return elements.get(id);
  },
  createElement() { return fakeEl(); },
  createTextNode(text) { return { textContent: text }; },
  querySelector() { return fakeEl(); },
  querySelectorAll() { return []; },
  addEventListener() {},
  removeEventListener() {},
  body: fakeEl("body"),
  documentElement: fakeEl("html"),
  head: fakeEl("head"),
  readyState: "complete",
  title: "",
  cookie: "",
};
document.body.parentNode = document.documentElement;
document.documentElement.parentNode = document;

const storage = {
  getItem() { return null; },
  setItem() {},
  removeItem() {},
  clear() {},
};

const sandbox = {
  console,
  setTimeout,
  clearTimeout,
  setInterval,
  clearInterval,
  queueMicrotask,
  URLSearchParams,
  URL,
  Map,
  Set,
  WeakMap,
  WeakSet,
  Promise,
  Date,
  Math,
  JSON,
  Intl,
  Number,
  String,
  Boolean,
  Array,
  Object,
  RegExp,
  Error,
  TypeError,
  AbortController,
  TextDecoder,
  TextEncoder,
  Blob,
  FormData,
  location: {
    search: "?token=test-token",
    href: "http://localhost/?token=test-token",
    hash: "",
    pathname: "/",
    host: "localhost",
  },
  localStorage: storage,
  sessionStorage: storage,
  navigator: {
    userAgent: "test",
    clipboard: { writeText() { return Promise.resolve(); } },
  },
  document,
  alert() {},
  confirm() { return true; },
  prompt() { return ""; },
  fetch() { return new Promise(() => {}); },
  requestAnimationFrame() { return 0; },
  cancelAnimationFrame() {},
  getComputedStyle() {
    return { getPropertyValue() { return ""; } };
  },
  matchMedia() {
    return {
      matches: false,
      addListener() {},
      removeListener() {},
      addEventListener() {},
      removeEventListener() {},
    };
  },
  history: { replaceState() {}, pushState() {} },
  scrollTo() {},
  open() {},
  addEventListener() {},
  removeEventListener() {},
  Image: function () { return fakeEl(); },
  FileReader: function () {
    this.readAsDataURL = function () {
      if (this.onload) {
        this.onload({ target: { result: "data:image/png;base64," } });
      }
    };
    this.readAsText = function () {
      if (this.onload) this.onload({ target: { result: "" } });
    };
  },
};
sandbox.window = sandbox;
sandbox.self = sandbox;
sandbox.globalThis = sandbox;

const failures = [];

function check(name, cond, detail) {
  if (cond) {
    console.log("ok   " + name);
  } else {
    console.log("FAIL " + name + (detail === undefined ? "" : " " + detail));
    failures.push(name);
  }
}

try {
  vm.runInNewContext(js, sandbox, { filename: "benben-web.js" });
} catch (err) {
  console.error("JS_RUNTIME_ERROR");
  console.error(err && err.stack ? err.stack : String(err));
  process.exit(1);
}

const { paneFor, migratePane, switchToPane } = sandbox;

// A new conversation lives under a placeholder id.
const PLACEHOLDER = "aaaa1111";
const REAL = "bbbb2222";

const pane = paneFor(PLACEHOLDER);
check("placeholder pane created", !!pane);
check("placeholder pane is keyed by the placeholder",
  pane.key === PLACEHOLDER, pane.key);

// The first turn hands back the real id; the pane has to follow.
migratePane(PLACEHOLDER, REAL);
const moved = paneFor(REAL);
check("pane is reachable under the real id", moved === pane);
check("pane key updated", moved.key === REAL, moved.key);
check("pane element re-tagged", moved.el.dataset.session === REAL, moved.el.dataset.session);

// The old key must not keep pointing at the same pane, otherwise a stale
// lookup would resurrect it.
const fresh = paneFor(PLACEHOLDER);
check("old placeholder key no longer maps to the pane", fresh !== pane);

// Switching to the real id must keep the very same DOM node, so the message
// and the reply rendered into it stay visible.
switchToPane(REAL);
const afterSwitch = paneFor(REAL);
check("switching keeps the same pane", afterSwitch === pane);
check("switching keeps the same element", afterSwitch.el === pane.el);

// Migrating to the same id is a no-op.
migratePane(REAL, REAL);
check("migrating to the same id changes nothing", paneFor(REAL) === pane);

// A different conversation still gets its own pane.
const other = paneFor("cccc3333");
check("another conversation gets its own pane", other !== pane);

// 模拟浏览大量已落盘历史，同时保留后台输出和审批。
const protectedPanes = ['busy', 'waiting', 'approval', 'controller', 'attached', 'streamBubble'].map(field => {
  const p = paneFor('active-' + field);
  p.renderedCount = 1;
  p[field] = true;
  return p;
});
const history = [];
let detached = 0;
for (let i = 0; i < 100; i++) {
  const key = 'history-' + i;
  switchToPane(key);
  const p = paneFor(key);
  p.renderedCount = 4;
  p.el.remove = () => { detached++; };
  history.push(p);
}
check('100 个历史面板只保留当前和最近 8 个', detached === 91, detached);
check('后台面板未被回收', protectedPanes.every(p => paneFor(p.key) === p));
check('当前面板未被回收', paneFor('history-99') === history[99]);
switchToPane('history-91');
switchToPane('history-100');
check('重新访问的历史保留原节点', paneFor('history-91') === history[91]);
check('最久未使用的面板重新创建', paneFor('history-92') !== history[92]);
check('回收的面板没有旧渲染标记', paneFor('history-0').renderedCount == null);

setTimeout(() => {
  if (failures.length) {
    console.log("FAILURES: " + JSON.stringify(failures));
    process.exit(1);
  }
  console.log("all pane checks passed");
  process.exit(0);
}, 20);
