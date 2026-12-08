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

  // --- 场景：pane 属于别的会话，切过去必须重新渲染 ---
  // 删掉一个会话后，它的 pane 曾经留在 sessionPanes 里（只有删当前会话才清）。
  // 切到另一格时，旧判定看的是"这一格 DOM 有没有内容"，分不清"这是别人的内容"
  // 和"这是本会话还没渲染"，于是跳过 renderHistory，整格空白——磁盘上明明有
  // 消息，刷新才恢复。现在按 pane 记的 key 和消息条数判断。
  run("sessionPanes.clear()");
  // 先给 cccccccc 这一格渲染点东西，再把它当成别的会话的 pane 留着。
  const orphan = run("paneFor")("cccccccc");
  orphan.renderedCount = 3;
  orphan.el.textContent = "这是别的会话的内容";
  openResponse = {
    session: "dddddddd",
    uuid: "dddddddd",
    messages: [{ role: "assistant", text: "这个会话的消息" }],
    workspace: "/tmp",
    model: "m",
    connection: "c",
    running: "running",
  };
  await run("openSession")("dddddddd");
  await new Promise((r) => setTimeout(r, 20));

  const fresh = run("sessionPanes").get("dddddddd");
  check(
    "a pane that belongs to another session is re-rendered",
    fresh && fresh.el.textContent.indexOf("这个会话的消息") >= 0,
    fresh ? JSON.stringify(fresh.el.textContent.slice(0, 120)) : "no pane",
  );

  // --- 场景：reset 过的 pane 必须重新渲染 ---
  run("sessionPanes.clear()");
  const resetPane = run("paneFor")("eeeeeeee");
  resetPane.renderedCount = 5;
  run("switchToPane")("eeeeeeee", { reset: true });
  const afterReset = run("sessionPanes").get("eeeeeeee");
  check(
    "switchToPane(reset) clears the rendered record",
    afterReset && afterReset.renderedCount === null,
    afterReset ? "renderedCount=" + afterReset.renderedCount : "no pane",
  );
  openResponse = {
    session: "eeeeeeee",
    uuid: "eeeeeeee",
    messages: [{ role: "assistant", text: "重置后的内容" }],
    workspace: "/tmp",
    model: "m",
    connection: "c",
    running: "running",
  };
  await run("openSession")("eeeeeeee");
  await new Promise((r) => setTimeout(r, 20));
  const reRendered = run("sessionPanes").get("eeeeeeee");
  check(
    "a reset pane renders again instead of staying blank",
    reRendered && reRendered.el.textContent.indexOf("重置后的内容") >= 0,
    reRendered ? JSON.stringify(reRendered.el.textContent.slice(0, 120)) : "no pane",
  );

  // --- 场景：同一会话、消息数没变、正在跑，不能清掉流式内容 ---
  run("sessionPanes.clear()");
  const live = run("paneFor")("ffffffff");
  live.renderedCount = 2;
  openResponse = {
    session: "ffffffff",
    uuid: "ffffffff",
    messages: [{ role: "assistant", text: "流式写到一半" }],
    workspace: "/tmp",
    model: "m",
    connection: "c",
    running: "running",
  };
  live.el.textContent = "流式写到一半";
  await run("openSession")("ffffffff");
  await new Promise((r) => setTimeout(r, 20));
  const kept = run("sessionPanes").get("ffffffff");
  check(
    "an unchanged running session keeps its streamed content",
    kept && kept.el.textContent.indexOf("流式写到一半") >= 0,
    kept ? JSON.stringify(kept.el.textContent.slice(0, 120)) : "no pane",
  );

  // --- 场景：DOM 空着但 renderedCount 有值，必须重新渲染 ---
  // 这是"切过去永久空白、只有 F5 才恢复"的样子：history_view 会丢掉空消息，
  // 所以消息条数不等于渲染出的节点数。只用条数判断的话，renderedCount 可能
  // 记成一个"已渲染"的值而 DOM 其实是空的，之后每次切回来都跳过渲染。
  // 现在跳过渲染还要求 DOM 里真的有节点。
  run("sessionPanes.clear()");
  const stale = run("paneFor")("55555555");
  stale.renderedCount = 3;                       // 记着"渲染过 3 条"
  stale.el.textContent = "";                     // 但 DOM 是空的
  check(
    "the pane starts out empty despite its record",
    stale.el.childNodes.length === 0,
    "childNodes=" + stale.el.childNodes.length,
  );
  openResponse = {
    session: "55555555",
    uuid: "55555555",
    messages: [{ role: "assistant", text: "磁盘上真实的回答" }],
    workspace: "/tmp",
    model: "m",
    connection: "c",
    running: "idle",
  };
  await run("openSession")("55555555");
  await new Promise((r) => setTimeout(r, 20));
  const revived = run("sessionPanes").get("55555555");
  check(
    "an empty pane is re-rendered even when the record says otherwise",
    revived && revived.el.textContent.indexOf("磁盘上真实的回答") >= 0,
    revived ? JSON.stringify(revived.el.textContent.slice(0, 120)) : "no pane",
  );

  // 同一个场景，但服务端说还在跑：仍然要渲染，否则永远看不到内容。
  run("sessionPanes.clear()");
  const stale2 = run("paneFor")("66666666");
  stale2.renderedCount = 3;
  stale2.el.textContent = "";
  openResponse = {
    session: "66666666",
    uuid: "66666666",
    messages: [{ role: "assistant", text: "跑着也要看得见" }],
    workspace: "/tmp",
    model: "m",
    connection: "c",
    running: "running",
  };
  await run("openSession")("66666666");
  await new Promise((r) => setTimeout(r, 20));
  const revived2 = run("sessionPanes").get("66666666");
  check(
    "an empty pane is re-rendered while the session is running too",
    revived2 && revived2.el.textContent.indexOf("跑着也要看得见") >= 0,
    revived2 ? JSON.stringify(revived2.el.textContent.slice(0, 120)) : "no pane",
  );

  // --- 场景：切走时收掉旧节流帧，不串到新会话 ---
  // 定时器回调读的是全局 streamBubble/streamText，而 switchToPane 会
  // applyGlobals 换成目标会话的。旧定时器若在新会话上触发，就会拿 B 的文本
  // 去画最后一帧，A 那格攒着没画的内容丢掉，看起来像"回答缺了尾巴"。
  run("sessionPanes.clear()");
  const aPane = run("paneFor")("aaa11111");
  aPane.streamText = "已渲染";
  aPane.streamRenderedText = "已渲染";
  aPane.streamBubble = { innerHTML: "" };
  run("curPaneKey = 'aaa11111'");
  // 真实运行时全局和 pane 是同步的：流式往全局写，collectGlobals 再存回 pane。
  // 假 DOM 里 collectGlobals 会把全局值搬走，所以这里两边一起设，
  // 验的才是"切换会收掉这一格的帧、并留下它攒的文本"。
  aPane.streamRenderTimer = setTimeout(function () {}, 5000);
  aPane.streamText = "已渲染";
  aPane.streamRenderedText = "已渲染";
  run("streamText = '已渲染'");
  run("streamRenderedText = '已渲染'");
  run("switchToPane('bbb22222')");
  check(
    "switchToPane clears the outgoing pane's pending frame",
    aPane.streamRenderTimer === null,
    "timer=" + aPane.streamRenderTimer,
  );
  check(
    "the outgoing pane keeps its accumulated text",
    aPane.streamText === "已渲染" && aPane.streamRenderedText === "已渲染",
    JSON.stringify({ t: aPane.streamText, r: aPane.streamRenderedText }),
  );

  // --- 场景：renderHistory 清空 DOM 时断开实时输出引用 ---
  // liveOut.pre/detail 指着刚被移除的节点，不断开的话后续命令输出会继续
  // 写进一个不在文档里的 <pre>，界面上一个字都看不到。
  run("sessionPanes.clear()");
  run("curPaneKey = null");
  run("resetLiveOutput()");
  // 直接放一个假节点进去，避开假 DOM 对 <details> 子节点的建模差异。
  run("liveOut.pre = document.createElement('pre')");
  check(
    "live output has a node before the re-render",
    run("liveOut.pre") !== null && run("liveOut.pre") !== undefined,
  );
  run("renderHistory([], false)");
  const cleared = run("liveOut.pre");
  check(
    "renderHistory detaches the live-output node",
    cleared === null || cleared === undefined,
    "liveOut.pre still points at a removed node",
  );

  console.log();
  if (failures) {
    console.log("FAILURES: " + failures);
    process.exit(1);
  }
  console.log("all open-session checks passed");
})();
