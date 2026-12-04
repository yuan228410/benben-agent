// 验证一轮对话结束后，停止按钮确实换回"发送"。
//
// 这里防的是作用域类错误：doneEvent / failed 如果声明在 try 里面，finally
// 就够不到它们，抛 ReferenceError 之后 syncSessionControls() 根本不会执行，
// 按钮会一直停在"停止"。这种错误 node --check 发现不了，只有真跑一遍才暴露。
//
// Run: node web_js_send_settle_test.js <path-to-benben-web.js>

const fs = require("fs");
const vm = require("vm");

const js = fs.readFileSync(process.argv[2], "utf8");

let failures = 0;
function check(name, cond, detail) {
  if (cond) {
    console.log("ok   " + name);
  } else {
    console.log("FAIL " + name + (detail === undefined ? "" : " " + detail));
    failures += 1;
  }
}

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
    scrollTop: 0,
    scrollHeight: 0,
    clientHeight: 0,
    childElementCount: 0,
    files: [],
    children: [],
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
    appendChild(child) { this.children.push(child); return child; },
    append() {},
    prepend() {},
    insertBefore(child) { return child; },
    removeChild(child) { return child; },
    remove() {},
    replaceChildren() { this.children = []; this.childElementCount = 0; },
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
    toDataURL() { return ""; },
    cloneNode() { return fakeEl(); },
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
  addEventListener() {},
  removeEventListener() {},
  body: fakeEl("body"),
  documentElement: fakeEl("html"),
  head: fakeEl("head"),
  readyState: "complete",
  title: "",
  cookie: "",
  hidden: false,
};
document.body.parentNode = document.documentElement;
document.documentElement.parentNode = document;

const storage = {
  store: {},
  getItem(k) { return k in this.store ? this.store[k] : null; },
  setItem(k, v) { this.store[k] = String(v); },
  removeItem(k) { delete this.store[k]; },
};

// 一次 SSE 响应：一条 content，一条 done。done 是收尾标志，前端据此
// 把按钮从"停止"切回"发送"。
function sseResponse() {
  const events = [
    { type: "content_start", text: "1" },
    { type: "content", text: "好的" },
    {
      type: "done", session: "deadbeef", ok: true, stopped: false,
      usage: {}, truncated: false,
    },
  ];
  const payload = events
    .map((e) => "data: " + JSON.stringify(e) + "\n\n")
    .join("");
  const bytes = Buffer.from(payload, "utf8");
  let sent = false;
  return {
    ok: true,
    status: 200,
    body: {
      getReader() {
        return {
          read() {
            if (sent) return Promise.resolve({ done: true, value: undefined });
            sent = true;
            return Promise.resolve({ done: false, value: new Uint8Array(bytes) });
          },
          cancel() { return Promise.resolve(); },
        };
      },
    },
    text() { return Promise.resolve(""); },
  };
}

const requests = [];
function fetchStub(url, options) {
  requests.push({ url: String(url), options: options || {} });
  const target = String(url);
  if (target.indexOf("/api/chat/stream") >= 0) return Promise.resolve(sseResponse());
  // 其它端点给一个最小可用响应，避免无关的 await 挂住。
  const body =
    target.indexOf("/api/runtime") >= 0
      ? { busy: false, session: "deadbeef", model: "m", workspace: "/tmp" }
      : target.indexOf("/api/new") >= 0
        ? { pending: "aaaa1111", session: null, messages: [] }
        : target.indexOf("/api/open") >= 0
          ? { session: "deadbeef", uuid: "deadbeef", messages: [], running: false }
          : target.indexOf("/api/sessions") >= 0
            ? { sessions: [], total: 0 }
            : target.indexOf("/api/connections") >= 0
              ? { connections: [] }
              : target.indexOf("/api/models") >= 0
                ? { models: ["m"], current: "m" }
                : {};
  return Promise.resolve({
    ok: true,
    status: 200,
    body: null,
    text() { return Promise.resolve(JSON.stringify(body)); },
  });
}

const ctx = {
  console,
  document,
  window: {
    addEventListener() {},
    removeEventListener() {},
    matchMedia() { return { matches: false, addEventListener() {}, addListener() {} }; },
    innerWidth: 1200,
    innerHeight: 800,
  },
  localStorage: storage,
  navigator: { userAgent: "node" },
  location: { search: "", href: "http://localhost/" },
  fetch: fetchStub,
  setTimeout,
  clearTimeout,
  setInterval() { return 0; },
  clearInterval() {},
  requestAnimationFrame(fn) { return setTimeout(fn, 0); },
  cancelAnimationFrame() {},
  AbortController,
  TextDecoder,
  TextEncoder,
  URLSearchParams,
  URL,
  Promise,
  Map,
  Set,
  Date,
  Math,
  JSON,
  Object,
  Array,
  String,
  Number,
  Boolean,
  Error,
  RegExp,
  Intl,
  Uint8Array,
  Buffer,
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
  // 等初始化那串 await 跑完。
  await new Promise((r) => setTimeout(r, 50));

  const stopEl = el("stop");
  const sendEl = el("send");
  const inputEl = el("input");

  // 配置成"已有一个会话"，模拟用户直接发消息。
  // currentSession 是顶层 let，挂不到 ctx 上，得在同作用域里赋值。
  vm.runInContext("currentSession = 'deadbeef'", ctx);
  inputEl.value = "你好";

  let threw = null;
  try {
    await ctx.send();
  } catch (err) {
    threw = err;
  }
  check("send() finished without throwing", threw === null,
        threw && (threw.message + "\n" + threw.stack));
  check("a chat stream request was made",
        requests.some((r) => r.url.indexOf("/api/chat/stream") >= 0),
        requests.map((r) => r.url));

  // 核心断言：这一轮收到 done 之后，按钮必须换回"发送"。
  check("stop button hidden after the turn", stopEl.hidden === true,
        "hidden=" + stopEl.hidden);
  check("send button enabled after the turn", sendEl.disabled === false,
        "disabled=" + sendEl.disabled);

  console.log();
  if (failures) {
    console.log("FAILURES: " + failures);
    process.exit(1);
  }
  console.log("all send-settle checks passed");
})();
