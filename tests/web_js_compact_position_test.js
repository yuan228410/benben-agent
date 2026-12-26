// 回归测试：压缩完成后摘要块在底部；之后重新加载按真实时间位置。
//
// 三条各自正确的规则叠在一起的边角：
//   * 2dab085 重新加载会话时，压缩块按它在历史里的真实位置插（不然多次
//     压缩全挤在最后，看不出每段压的是哪一段）。
//   * d5d7ea8 done 事件后重拉 /api/open 保证和服务端一致。
//   * e8ada3b turn_snapshot 重拉。
// /api/compact 返回的那次刷新用 inplaceCompact=false 把块堆到底部；但自动
// 压缩/空闲压缩是在回合开始前触发的，回合一结束 done 立刻重拉，用 true
// 把刚堆到底部的块又换回了中间——用户看到的就是"压完没在底部"。
//
// 现在 pane.compactFresh 一次性标志：压缩后的第一次重拉仍按底部渲染，之后
// 任何加载按实际位置；刷新页面/切走再切回会 newPane，标志自然消失。
//
// Run: node web_js_compact_position_test.js <path-to-benben-web.js>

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

class Fragment {
  constructor() { this.children = []; }
}

// 和 open_session 测试同一套假 DOM，但 createElement 会把 className 记下来：
// 断言要靠它数 .compact 块在第几个位置。
function fakeEl(id) {
  const target = {
    id: id || "", open: false, value: "", className: "", hidden: false, checked: false,
    disabled: false, readOnly: false, selected: false, scrollTop: 0, scrollHeight: 0,
    clientHeight: 0, childElementCount: 0, files: [], children: [], dataset: {},
    style: {
      _v: {},
      setProperty(k, v) { this._v[k] = v; },
      getPropertyValue(k) { return this._v[k] || ""; },
      removeProperty(k) { delete this._v[k]; },
    },
    classList: { add() {}, remove() {}, toggle() {}, contains() { return false; } },
    addEventListener() {}, removeEventListener() {}, dispatchEvent() { return true; },
    appendChild(child) {
      if (child instanceof Fragment) {
        for (const grand of child.children) this.children.push(grand);
      } else {
        this.children.push(child);
      }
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
    querySelectorAll(sel) {
      // 只支持 renderHistory 用到的那一种：按 class 找直接子节点。
      const m = /^([a-z]+)?\.([a-z-]+)$/.exec(String(sel || ""));
      if (!m) return [];
      return this.children.filter((c) => c && c.className === m[2] && (!m[1] || c.tag === m[1]));
    },
    getContext() { return {}; }, toDataURL() { return ""; }, cloneNode() { return fakeEl(); },
    contains() { return false; },
    animate() { return { cancel() {}, finished: Promise.resolve() }; },
  };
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

const SID = "aaaaaaaa";
const SUMMARY_TEXT = "之前讨论了 A 和 B";
// 服务端的历史：notice（压缩摘要）在数组最前面，之后是保留的最近对话。
const AFTER_COMPACT = [
  { role: "notice", text: "上下文已压缩", summary: SUMMARY_TEXT, message_index: 0 },
  { role: "user", text: "继续", message_index: 1 },
  { role: "assistant", text: "好的", message_index: 2 },
];
let compactResponse = { session: SID, messages: AFTER_COMPACT, page: null };
let openResponse = {
  session: SID, uuid: SID, messages: AFTER_COMPACT, page: null,
  workspace: "/tmp", model: "m", connection: "c", running: "idle",
};

function jsonResponse(body) {
  return Promise.resolve({
    ok: true, status: 200, body: null,
    text() { return Promise.resolve(JSON.stringify(body)); },
  });
}
function fetchStub(url) {
  const target = String(url);
  if (target.indexOf("/api/compact") >= 0) return jsonResponse(compactResponse);
  if (target.indexOf("/api/open") >= 0) return jsonResponse(openResponse);
  if (target.indexOf("/api/runtime") >= 0) return jsonResponse({ busy: false, waiting: false, session: SID, model: "m", workspace: "/tmp" });
  if (target.indexOf("/api/sessions") >= 0) return jsonResponse({ sessions: [], total: 0, workspaces: [] });
  if (target.indexOf("/api/tasks") >= 0) return jsonResponse({ session: SID, items: [], agents: [], run: {} });
  return jsonResponse({});
}

const ctx = {
  console, document, Fragment,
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

// 日志容器里 .compact 块的位置：返回它在子节点里的下标（-1 = 没有）。
function compactIndex(pane) {
  const kids = pane.el.children;
  for (let i = 0; i < kids.length; i += 1) {
    if (kids[i] && kids[i].className === "compact") return i;
  }
  return -1;
}
function childClasses(pane) {
  return pane.el.children.map((c) => (c && c.className) || (c && c.tag) || "?").join(",");
}

(async () => {
  await new Promise((r) => setTimeout(r, 50));
  const run = (code) => vm.runInContext(code, ctx);

  run("sessionPanes.clear()");
  run("curPaneKey = null");
  run(`switchToPane('${SID}')`);
  run(`curPaneKey = '${SID}'`);
  const pane = run("sessionPanes").get(SID);
  check("pane exists", !!pane);

  // --- 1. 直接调用压缩入口（#compact 按钮和 /compact 命令走的那条） ---
  await run("compactContext(2)");
  await new Promise((r) => setTimeout(r, 100));

  const afterCompact = compactIndex(pane);
  check("compact block is at the bottom right after compaction",
    afterCompact === pane.el.children.length - 1,
    "index=" + afterCompact + " of " + pane.el.children.length + " [" + childClasses(pane) + "]");

  // --- 2. 紧接着的 done 重拉（/api/open）仍按底部 ---
  run(`inStreamPane(sessionPanes.get("${SID}"), () => renderHistory(${JSON.stringify(AFTER_COMPACT)}, true, null, null))`);
  const afterDone = compactIndex(pane);
  check("compact block stays at the bottom for the reload right after (done / turn_snapshot)",
    afterDone === pane.el.children.length - 1,
    "index=" + afterDone + " [" + childClasses(pane) + "]");

  // --- 3. 再往后任何重载按真实位置（notice 在最前） ---
  run(`inStreamPane(sessionPanes.get("${SID}"), () => renderHistory(${JSON.stringify(AFTER_COMPACT)}, true, null, null))`);
  const later = compactIndex(pane);
  check("later reloads put the block at its real position",
    later === 0,
    "index=" + later + " [" + childClasses(pane) + "]");

  // --- 4. 新 pane 没有残留标志 ---
  run("sessionPanes.delete('" + SID + "')");
  run(`switchToPane('${SID}')`);
  run(`curPaneKey = '${SID}'`);
  const fresh = run("sessionPanes").get(SID);
  check("a fresh pane has no compactFresh flag", fresh && !fresh.compactFresh, fresh && fresh.compactFresh);

  console.log();
  if (failures) {
    console.log("FAILURES: " + failures);
    process.exit(1);
  }
  console.log("all compact-position checks passed");
})();
