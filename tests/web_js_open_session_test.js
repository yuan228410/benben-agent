// 回归测试：点开会话时，消息区不能因为本地 busy 标志卡住而一直空白。
//
// openSession 以前这么写：
//
//     const pane = sessionPanes.get(currentSession);
//     if (!(pane && pane.busy)) {
//       renderHistory(data.messages, true);
//     }
//
// 本地那个 busy 标志只在本页发起的那一轮里可靠。审批超时之后服务端早就
// 收工了（/api/open 会回 running="idle"），本地的 busy 却还卡在 true，于是
// renderHistory 被跳过，消息区一片空白。来回切没用（busy 一直 true），
// 刷新一下才恢复——pane 全清了，busy 也就复位了。
//
// 现在以服务端说的为准：/api/open 返回 running=idle 就照常渲染历史。
//
// Run: node web_js_open_session_test.js <path-to-benben-web.js>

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

// fragment 单独一类。不能靠读元素上的属性来判断：假 DOM 的 get 兜底对
// 任何未知属性都返回一个函数（真值），那样每个子节点都会被当成 fragment，
// 摊平时一个也加不进去。
class Fragment {
  constructor() {
    this.children = [];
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
    appendChild(child) {
      // fragment 挂到父节点时，它的子节点会摊平进父节点——真实 DOM 就是
      // 这么做的，renderHistory 靠它一次性把整个历史装上去。
      if (child instanceof Fragment) {
        for (const grand of child.children) this.children.push(grand);
        this.childElementCount = this.children.length;
        return child;
      }
      this.children.push(child);
      this.childElementCount = this.children.length;
      return child;
    },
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
  let ownText = "";
  let ownHtml = "";
  Object.defineProperty(target, "innerHTML", {
    get() { return ownHtml; },
    set(value) {
      ownHtml = String(value === null || value === undefined ? "" : value);
      // 真实 DOM 里 innerHTML 里的文字也出现在 textContent 里。这里把标签
      // 剥掉，好让断言能读到消息正文。
      ownText = ownHtml.replace(/<[^>]*>/g, "");
    },
    enumerable: true,
    configurable: true,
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
  // renderHistory 先在离屏 fragment 上建好整个历史，最后一次性挂载。
  // 桩里得有个真的 fragment：appendChild 进去的东西，最后整体挂到父节点。
  createDocumentFragment() {
    const frag = new Fragment();
    frag.appendChild = (child) => { frag.children.push(child); return child; };
    frag.append = (child) => { frag.children.push(child); };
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

// /api/open 的返回由测试自己控制。注意历史里的正文字段叫 text
// （服务端 history_view 就是这么输出的），不是 content。
let openResponse = {
  session: "aaaaaaaa",
  uuid: "aaaaaaaa",
  messages: [{ role: "assistant", text: "历史的回答" }],
  workspace: "/tmp",
  model: "m",
  connection: "c",
  running: "idle",
};

function jsonResponse(body) {
  return Promise.resolve({
    ok: true, status: 200, body: null,
    text() { return Promise.resolve(JSON.stringify(body)); },
  });
}

function fetchStub(url) {
  const target = String(url);
  if (target.indexOf("/api/open") >= 0) return jsonResponse(openResponse);
  if (target.indexOf("/api/runtime") >= 0) {
    return jsonResponse({ busy: false, waiting: false, session: "aaaaaaaa", model: "m", workspace: "/tmp" });
  }
  if (target.indexOf("/api/sessions") >= 0) {
    return jsonResponse({ sessions: [], total: 0, workspaces: [] });
  }
  return jsonResponse({});
}

const ctx = {
  console, document,
  // Fragment 要能被沙箱里的页面脚本认出来（appendChild 里用 instanceof
  // 判断），所以得放进沙箱，不能只留在本文件的模块作用域。
  Fragment,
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

  // --- 场景：本地 busy 卡住，服务端说已经闲下来了 ---
  // 这正是"审批超时后点开会话，消息区空白"的样子。
  run("currentSession = null");
  run("sessionPanes.clear()");
  // 先造一个 busy 的 pane，模拟卡住的那一格。
  run("paneFor('aaaaaaaa').busy = true");
  run("curPaneKey = 'aaaaaaaa'");

  openResponse = {
    session: "aaaaaaaa",
    uuid: "aaaaaaaa",
    messages: [{ role: "assistant", text: "历史的回答" }],
    workspace: "/tmp",
    model: "m",
    connection: "c",
    running: "idle",
  };

  await run("openSession")("aaaaaaaa");
  await new Promise((r) => setTimeout(r, 20));

  const pane = run("sessionPanes").get("aaaaaaaa");
  check("the stale busy flag is cleared", pane && pane.busy === false,
    pane ? "busy=" + pane.busy : "no pane");
  check(
    "the history is rendered even though the local flag said busy",
    pane && pane.el.textContent.indexOf("历史的回答") >= 0,
    pane ? JSON.stringify(pane.el.textContent) : "no pane",
  );

  // --- 场景：服务端说还在跑，那就不该清掉已有内容 ---
  run("sessionPanes.clear()");
  run("paneFor('bbbbbbbb').busy = true");
  run("curPaneKey = 'bbbbbbbb'");
  openResponse = {
    session: "bbbbbbbb",
    uuid: "bbbbbbbb",
    messages: [{ role: "assistant", content: "正在写的内容" }],
    workspace: "/tmp",
    model: "m",
    connection: "c",
    running: "running",
  };
  await run("openSession")("bbbbbbbb");
  await new Promise((r) => setTimeout(r, 20));

  const running = run("sessionPanes").get("bbbbbbbb");
  check("a running session stays busy", running && running.busy === true,
    running ? "busy=" + running.busy : "no pane");

  // --- 场景：服务端说在等确认 ---
  run("sessionPanes.clear()");
  openResponse = {
    session: "cccccccc",
    uuid: "cccccccc",
    messages: [{ role: "assistant", content: "等你确认" }],
    workspace: "/tmp",
    model: "m",
    connection: "c",
    running: "waiting",
  };
  await run("openSession")("cccccccc");
  await new Promise((r) => setTimeout(r, 20));

  const waiting = run("sessionPanes").get("cccccccc");
  check("a waiting session is busy and waiting",
    waiting && waiting.busy === true && waiting.waiting === true,
    waiting ? "busy=" + waiting.busy + " waiting=" + waiting.waiting : "no pane");

  console.log();
  if (failures) {
    console.log("FAILURES: " + failures);
    process.exit(1);
  }
  console.log("all open-session checks passed");
})();
