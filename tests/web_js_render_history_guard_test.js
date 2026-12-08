// renderHistory 的清空目标不能是根容器 #log。
//
// #log 装着所有会话格子（每格一个 .session-log）。renderHistory 第一句就是
// 清空 logEl；只要哪次调用时 logEl 还指着根容器，一句就会把工作区里其它
// 会话的格子一起抹掉。而 sessionPanes 里的条目还在，paneFor 看 Map 有值就
// 不再重建 DOM，于是切回去永久空白，只有刷新才恢复。
//
// 事故现场有两个，都已修：
//   1) removeSession 删掉当前会话时把 logEl 指回根容器再 renderHistory([])
//   2) send() 空状态首发改了 currentSession 就清历史，那时还没 switchToPane
// 现在 renderHistory 自己有防线：目标是根容器时干脆不清。
//
// Run: node web_js_render_history_guard_test.js <path-to-benben-web.js>

const fs = require("fs");
const vm = require("vm");

const jsPath = process.argv[2];
const js = fs.readFileSync(jsPath, "utf8");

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
    parentNode: null,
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
      if (child) child.parentNode = this;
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
        // 真实 DOM 里清空容器会把子节点的 parentNode 摘掉。这里照做，
        // 否则测试只能靠 children 长度判断，分不清"被清掉"和"又追加了新内容"。
        for (const child of obj.children) {
          if (child) child.parentNode = null;
        }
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
  createDocumentFragment() { return fakeEl("#fragment"); },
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

let sandboxReady = true;
try {
  vm.runInNewContext(js, sandbox, { filename: "benben-web.js" });
} catch (err) {
  sandboxReady = false;
  console.error("JS_RUNTIME_ERROR");
  console.error(err && err.stack ? err.stack : String(err));
}

check("脚本能在沙箱里跑起来", sandboxReady);

if (sandboxReady) {
  // 注意：logEl / curPaneKey 是脚本作用域的 let，每次 runInNewContext 都是
  // 新的执行环境，赋值读不回来。所以每个场景必须在一次求值里走完。
  const run = (src) => vm.runInNewContext(src, sandbox);

  // 1) 直接构造事故现场：#log 下有一格别的会话，logEl 指着根容器。
  //    这时调 renderHistory 绝不能把那一格清掉——这是本测试要守住的核心。
  //    用 parentNode 判断而不是 children 长度：清空后 renderHistory 还会
  //    往容器里写新内容，长度会变，但别的会话格子必须还挂在原处。
  const case1 = run(`(() => {
    const other = paneFor("aabbccdd");
    const start = logRootEl.children.length;
    logEl = logRootEl;
    renderHistory([], false);
    return {
      start,
      withOther: logRootEl.children.length,
      after: logRootEl.children.length,
      otherAttached: other.el.parentNode === logRootEl,
    };
  })()`);
  check(
    "沙箱里能造出会话格子",
    case1.withOther > case1.start,
    case1.start + " -> " + case1.withOther
  );
  check(
    "logEl 指着根容器时，别的会话格子不会被清掉",
    case1.otherAttached === true,
    "other.el.parentNode === logRootEl -> " + case1.otherAttached
  );

  // 2) 反过来：目标是某一格时，清空必须照常发生，否则旧内容会残留。
  // 清空后 renderHistory 会写入新内容，所以这里查「旧的那两个 div 还在不在」
  // 而不是 children 长度：目标是某一格时旧内容必须被换掉。
  const case2 = run(`(() => {
    const pane = paneFor("eeee1111");
    switchToPane("eeee1111");
    logEl = pane.el;
    const old1 = document.createElement("div");
    const old2 = document.createElement("div");
    pane.el.appendChild(old1);
    pane.el.appendChild(old2);
    renderHistory([], false);
    return {
      old1Gone: old1.parentNode !== pane.el,
      old2Gone: old2.parentNode !== pane.el,
    };
  })()`);
  check(
    "目标是某一格时，旧内容仍然被清掉",
    case2.old1Gone && case2.old2Gone,
    JSON.stringify(case2)
  );

  check(
    "源码里 renderHistory 有根容器防线",
    /if \(logEl !== logRootEl\) \{\s*\n\s*logEl\.textContent = "";/
      .test(String(js)),
    "找不到那道 if"
  );

  // 3) 事故现场不能回来。注意判据是「logEl 指回根容器之后紧跟清空」，
  //    单独一句 logEl = logRootEl 是允许的——它本来就是初始状态，
  //    有上面那道防线兜着，不会清掉别人的格子。
  check(
    "removeSession 不再清空根容器",
    !/logEl = logRootEl;\s*\n\s*renderHistory\(\[\]\)/.test(String(js)),
    "仍然存在"
  );
  check(
    "send() 空状态首发不再清历史",
    !/sendSession = currentSession;\s*\n\s*renderHistory\(\[\], false\);/
      .test(String(js)),
    "仍然存在"
  );

  // 4) 删掉当前会话之后，logEl 回到根容器；此时再发一条消息，
  //    paneFor 必须给它建一个新格子并挂到 #log 上，内容才看得见。
  //    守住这条，才能说明「logEl 指向哪里」不会决定内容可见性。
  const case3 = run(`(() => {
    logEl = logRootEl;
    const before = logRootEl.children.length;
    const pane = paneFor("dead0001");
    return {
      before,
      after: logRootEl.children.length,
      attached: pane.el.parentNode === logRootEl,
    };
  })()`);
  check(
    "logEl 在根容器上时，新会话格子仍能挂进 #log",
    case3.after > case3.before && case3.attached === true,
    JSON.stringify(case3)
  );
}

if (failures.length) {
  console.log("");
  console.log("FAILED: " + failures.join(", "));
  process.exit(1);
}
console.log("");
console.log("JS_RUNTIME_OK");