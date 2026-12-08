// 切会话时内容整块消失的回归测试。
//
// syncEmptyState 用「当前 pane 有几个子元素」判断要不要藏 #log-wrap。
// switchToPane 会先调用它、之后调用方才 renderHistory 填内容，于是中间存在
// 一个窗口：pane 还是空的，而 #log-wrap 已经被藏起来了。
//
// 大多数情况下 renderHistory 紧接着执行，MutationObserver 又把 #log-wrap
// 放回来，所以看不出来。但只要调用方因为「这一格正在跑」跳过 renderHistory，
// #log-wrap 就永远藏着——用户看到整块空白，刷新后重新走一遍恢复流程才好。
//
// Run: node web_js_blank_pane_test.js <path-to-benben-web.js>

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
    classList: {
      add() {},
      remove() {},
      toggle() {},
      contains() { return false; },
    },
    addEventListener() {},
    removeEventListener() {},
    dispatchEvent() { return true; },
    // 这里要真的记账，syncEmptyState 靠 childElementCount 判断有没有内容。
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
    animate() {
      return { cancel() {}, finished: Promise.resolve() };
    },
  };
  // textContent 的 setter 要清空子节点，模拟真实 DOM 的替换语义。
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

const { paneFor, switchToPane, syncEmptyState } = sandbox;
const logWrap = document.getElementById("log-wrap");
const emptyState = document.getElementById("empty-state");

check("harness exposes the functions under test",
  typeof paneFor === "function" &&
  typeof switchToPane === "function" &&
  typeof syncEmptyState === "function");

// 这一步模拟 openSession 的真实顺序：先 switchToPane 切到一格还没渲染过
// 的会话，此时 pane 是空的。绝不能因此把整个 #log-wrap 藏掉。
const pane = paneFor("aaaaaaaa");
switchToPane("aaaaaaaa");

check(
  "切换到一个还没渲染过的会话，不隐藏日志区",
  logWrap.hidden === false,
  "log-wrap.hidden=" + logWrap.hidden
);

// 反过来，pane 里确实有内容时也不该藏。
pane.el.appendChild(fakeEl("div"));
switchToPane("aaaaaaaa");
syncEmptyState();
check(
  "有内容的会话保持可见",
  logWrap.hidden === false,
  "log-wrap.hidden=" + logWrap.hidden
);

// 切到另一个同样没内容的会话，仍然要可见。
paneFor("bbbbbbbb");
switchToPane("bbbbbbbb");
check(
  "切到另一个空会话，日志区仍然可见",
  logWrap.hidden === false,
  "log-wrap.hidden=" + logWrap.hidden
);

// 另一半：真的一个会话都不剩时，空状态必须照常出现，日志区要藏起来。
// 修空白问题不能把这个反向行为弄丢。
// 注意：curPaneKey 是脚本作用域里的 let，沙箱外改不到，只能走真实入口。
// switchToPane("__pending__") 就是「还没选任何会话」的状态。
//
// 上面那两格会话必须先真的删掉——removeSession 会把它们的 pane 一起清掉。
// 只切到 "__pending__" 而把格子留着，工作区里其实还有会话，那时藏掉日志区
// 才是 bug（切回去就是空白）。这里模拟的是「最后一个会话也被删了」。
// sessionPanes 是脚本作用域的 const，得在脚本上下文里才碰得到。
vm.runInNewContext("sessionPanes.clear()", sandbox);
paneFor("__pending__");
switchToPane("__pending__");
check(
  "没有任何会话时显示空状态",
  emptyState.hidden === false,
  "empty-state.hidden=" + emptyState.hidden
);
check(
  "没有任何会话时藏起日志区",
  logWrap.hidden === true,
  "log-wrap.hidden=" + logWrap.hidden
);

if (failures.length) {
  console.log("");
  console.log("FAILED: " + failures.join(", "));
  process.exit(1);
}
console.log("");
console.log("JS_RUNTIME_OK");
