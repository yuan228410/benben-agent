// 删掉新建会话之后，同工作区其它会话消息区空白。
//
// removeSession 删掉当前这一格时，会切到 __pending__（"还没发消息的新会话"
// 状态）。syncEmptyState 把 curPaneKey 等于 "__pending__" 当成"没有任何会话"，
// 于是藏掉整个 #log-wrap——而 #log 里装着所有会话格子，藏了就是每一格都看不见。
//
// 而 MutationObserver 盯着的是 #log，切到 __pending__ 不往 #log 里增删节点，
// 所以没有任何回调能把 #log-wrap 放回来。侧栏里那些有内容的会话点了也没用：
// 它们的格子里没有消息时不会重建容器，切回来还是空白，刷新才恢复。
//
// Run: node web_js_delete_new_session_test.js <path-to-benben-web.js>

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
    style: {
      _v: {},
      setProperty(k, v) { this._v[k] = v; },
      getPropertyValue(k) { return this._v[k] || ""; },
      removeProperty(k) { delete this._v[k]; },
    },
    classList: { add() {}, remove() {}, toggle() {}, contains() { return false; } },
    addEventListener() {},
    removeEventListener() {},
    dispatchEvent() { return true; },
    appendChild(child) {
      this.childNodes.push(child);
      this.children.push(child);
      return child;
    },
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
    animate() { return { cancel() {}, finished: Promise.resolve() }; },
  };
  Object.defineProperty(target, "childElementCount", {
    get() { return this.children.length; },
  });
  return new Proxy(target, {
    get(obj, prop) {
      if (prop in obj) return obj[prop];
      if (prop === Symbol.toPrimitive) return () => "";
      if (prop === "then") return undefined;
      return () => fakeEl();
    },
    set(obj, prop, value) {
      if (prop === "textContent") {
        obj.textContent = value;
        obj.children.length = 0;
        obj.childNodes.length = 0;
        return true;
      }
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

const storage = { getItem() { return null; }, setItem() {}, removeItem() {}, clear() {} };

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
  getComputedStyle() { return { getPropertyValue() { return ""; } }; },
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
      if (this.onload) this.onload({ target: { result: "data:image/png;base64," } });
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

const { paneFor, switchToPane } = sandbox;
const logWrap = document.getElementById("log-wrap");
const emptyState = document.getElementById("empty-state");

check("harness exposes the functions under test",
  typeof paneFor === "function" && typeof switchToPane === "function");

// 场景：工作区里有两个会话，aaaa1111 有历史内容，bbbb2222 是刚新建还没发消息
// 的那个。用户新建后直接把它删掉。
// sessionRows 是脚本作用域的 let，沙箱外赋不进去，只能让真实入口去填它。
sandbox.sessionRows = undefined;
paneFor("aaaa1111");
paneFor("bbbb2222");

// 用户此刻在刚新建的会话上（removeSession 的 wasCurrent 分支会走到这里）。
switchToPane("bbbb2222");

// 删掉它：removeSession 把 currentSession 置空，等价于切到 "__pending__"。
switchToPane("__pending__");

check(
  "删掉新建的会话后，日志区必须还可见",
  logWrap.hidden === false,
  "log-wrap.hidden=" + logWrap.hidden
);
check(
  "删掉新建的会话后，不能出现整屏空状态",
  emptyState.hidden === true,
  "empty-state.hidden=" + emptyState.hidden
);

// 切回那个有内容的会话，必须照样看得到。
switchToPane("aaaa1111");
check(
  "切回有内容的会话，日志区仍然可见",
  logWrap.hidden === false,
  "log-wrap.hidden=" + logWrap.hidden
);

// 另一半，也是更根本的一条：别的会话格子必须还挂在 #log 里。
// removeSession 曾经把 logEl 指回根容器 #log 再 renderHistory([])，
// 而 renderHistory 第一句是 logEl.textContent = ""，一句就把 #log 下所有
// 会话格子清空了；sessionPanes 里的条目还在，paneFor 看 Map 有值就不再重建
// DOM，于是切回去永久空白，只有刷新才恢复。
// sessionRows 是脚本作用域的 let，只能靠真实入口驱动，这里直接查 DOM 结构。
const logRoot = document.getElementById("log");
const livePanes = Array.from(logRoot.children || []).length;
check(
  "删掉当前会话后，其他会话格子仍挂在 #log 下",
  livePanes >= 1,
  "#log 子节点数=" + livePanes
);

// 源码层面守住这条：removeSession 里不能再出现 renderHistory([]) 配 logEl
// 指回根容器的组合。
check(
  "removeSession 不再把 logEl 指回根容器后清空",
  !/logEl = logRootEl;\s*\n\s*renderHistory\(\[\]\)/.test(String(js)),
  "仍然能在源码里看到那个组合"
);

if (failures.length) {
  console.log("");
  console.log("FAILED: " + failures.join(", "));
  process.exit(1);
}
console.log("");
console.log("JS_RUNTIME_OK");