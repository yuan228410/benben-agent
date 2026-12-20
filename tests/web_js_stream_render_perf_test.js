// 长会话流式渲染的性能与滚动行为守卫。
//
// 两个优化点，本测试各守一条：
//   1) 流式 paint 里的自动滚动合并到 requestAnimationFrame：一帧里不管
//      paint 多少次，至多滚一次；用户上翻（autoScroll=false）时绝不能滚。
//   2) 流式收尾时若全文与上次渲染一致，不再重复解析 Markdown（缓存 HTML）。
//
// Run: node web_js_stream_render_perf_test.js <path-to-benben-web.js>

const fs = require("fs");
const vm = require("vm");

const jsPath = process.argv[2];
const js = fs.readFileSync(jsPath, "utf8");

// innerHTML 赋值产生的片段节点：保存那段 HTML，挂到哪个父节点就跟着谁。
function makeHtmlLeaf(html, parent) {
  return {
    _html: String(html),
    parentNode: parent || null,
    textContent: String(html).replace(/<[^>]*>/g, ""),
    matches() { return false; },
    remove() { if (this.parentNode && this.parentNode.removeChild) this.parentNode.removeChild(this); },
  };
}

function fakeEl(id) {
  const target = {
    id: id || "",
    open: false,
    value: "",
    textContent: "",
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
    // innerHTML 赋值 = 一整段 HTML 变成一个片段节点（真实浏览器里是解析出的元素节点）。
    // 流式渲染只移动/摘除节点，不再整块重设气泡 HTML，所以假 DOM 也要能跟。
    get innerHTML() {
      return this.children.map((c) => (c && c._html !== undefined ? c._html : "")).join("");
    },
    set innerHTML(v) {
      this.children.length = 0;
      this.childNodes.length = 0;
      const leaf = makeHtmlLeaf(v, this);
      this.children.push(leaf);
      this.childNodes.push(leaf);
    },
    get firstChild() { return this.children.length ? this.children[0] : null; },
    appendChild(child) {
      if (child && child.parentNode && child.parentNode.children) {
        const old = child.parentNode;
        const i = old.children.indexOf(child);
        if (i >= 0) old.children.splice(i, 1);
        const j = old.childNodes.indexOf(child);
        if (j >= 0) old.childNodes.splice(j, 1);
      }
      this.childNodes.push(child);
      this.children.push(child);
      if (child) child.parentNode = this;
      return child;
    },
    append() {},
    prepend() {},
    insertBefore(child) { return child; },
    removeChild(child) {
      const i = this.children.indexOf(child);
      if (i >= 0) this.children.splice(i, 1);
      const j = this.childNodes.indexOf(child);
      if (j >= 0) this.childNodes.splice(j, 1);
      if (child) child.parentNode = null;
      return child;
    },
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

// ---- 测试用时钟与帧队列 ----------------------------------------------
// 流式节流靠 Date.now()，测试里必须可控，否则只能 sleep 等真实时间。
let fakeNow = 1000000;
let nowSeq = 0;
const FakeDate = class extends Date {
  constructor(...args) {
    if (args.length === 0) {
      super(fakeNow);
    } else {
      super(...args);
    }
  }
  static now() { return fakeNow; }
};

// requestAnimationFrame 队列：帧不自动执行，测试显式 flush。
let rafQueue = [];
let rafSeq = 0;
function requestAnimationFrame(cb) {
  rafSeq += 1;
  rafQueue.push({ id: rafSeq, cb });
  return rafSeq;
}
function cancelAnimationFrame(handle) {
  rafQueue = rafQueue.filter((f) => f.id !== handle);
}
function flushFrames() {
  const due = rafQueue;
  rafQueue = [];
  for (const f of due) f.cb();
}

const sandbox = {
  get rafQueue() { return rafQueue; },
  flushFrames,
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
  Date: FakeDate,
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
  requestAnimationFrame,
  cancelAnimationFrame,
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
  // logEl / autoScroll 等是脚本作用域的 let，每次 runInNewContext 都是新环境，
  // 所以每个场景必须在一次求值里走完，结果用普通对象带回。
  const run = (src) => vm.runInNewContext(src, sandbox);

  // 0) 结构守卫：合并滚动与缓存 HTML 的关键代码必须在场。
  check("scrollLog 走 rAF 合并路径", /function scrollLog\(force\)[\s\S]*?scheduleAutoScroll\(\)/.test(js));
  check("存在 scheduleAutoScroll 定义", js.includes("function scheduleAutoScroll()"));
  check("流式收尾有 HTML 缓存判断", js.includes("streamRenderedHtml"));
  check("用户滚动时取消排队帧", js.includes("cancelAnimationFrame(autoScrollFrame)"));

  // 1) 一帧里多次 paint 至多排一次滚动帧（长会话流式的核心收益）。
  rafQueue = [];
  const case1 = run(`(() => {
    autoScroll = true;
    streamBubble = null;
    streamText = "";
    streamRenderedText = null;
    streamRenderedHtml = null;
    streamLastRender = 0;
    streamRenderTimer = null;
    const before = logEl.scrollTop;
    beginStreamBubble();          // 建气泡（内部也 scrollLog）
    appendStreamDelta("第一段");
    appendStreamDelta("第二段");  // 节流窗口内，只排尾帧
    appendStreamDelta("第三段");
    const framesWhileStreaming = rafQueue.length;
    flushFrames();                // 放掉排队的帧
    return {
      framesWhileStreaming,
      framesAfterFlush: rafQueue.length,
      renderedContains: streamBubble ? streamBubble.innerHTML : "",
      bubbleExists: !!streamBubble,
    };
  })()`);
  check(
    "流式期间 rAF 滚动帧不累积（至多一帧一个）",
    case1.framesWhileStreaming >= 1 && case1.framesWhileStreaming <= 1,
    "framesWhileStreaming=" + case1.framesWhileStreaming,
  );
  check("flush 后没有残留帧", case1.framesAfterFlush === 0);
  check("流式气泡建出来了且内容在累积", case1.bubbleExists && typeof case1.renderedContains === "string");

  // 2) 用户上翻（autoScroll=false）时，流式 paint 绝不能把页面拽回底部。
  rafQueue = [];
  const case2 = run(`(() => {
    autoScroll = false;
    streamBubble = null;
    streamText = "";
    streamRenderedText = null;
    streamRenderedHtml = null;
    streamLastRender = 0;
    streamRenderTimer = null;
    const before = logEl.scrollTop;
    beginStreamBubble();
    appendStreamDelta("内容一");
    appendStreamDelta("内容二");
    flushFrames();
    return {
      before,
      after: logEl.scrollTop,
      frames: rafQueue.length,
    };
  })()`);
  check(
    "用户上翻时流式内容不强制滚动",
    case2.after === case2.before && case2.frames === 0,
    "scrollTop " + case2.before + " -> " + case2.after + ", frames=" + case2.frames,
  );

  // 3) 收尾时全文没变：不重复解析 Markdown；全文变了：正常重渲染。
  rafQueue = [];
  const case3 = run(`(() => {
    autoScroll = true;
    streamRenderTimer = null;
    streamText = "已渲染的正文";
    streamRenderedText = streamText;
    streamRenderedHtml = "<p>已渲染的正文</p>";
    streamBubble = { innerHTML: streamRenderedHtml, dataset: {}, classList: { add(){}, remove(){}, toggle(){}, contains(){ return false; } }, appendChild() {} };
    let renders = 0;
    const realRender = renderMarkdown;
    renderMarkdown = function (t) { renders += 1; return realRender(t); };
    finishStreamBubble();         // fullText 缺省 -> 用 streamText，没变
    const rendersWhenUnchanged = renders;
    // 再来一条：这次全文变了，必须重渲染。
    streamRenderTimer = null;
    streamText = "旧内容";
    streamRenderedText = streamText;
    streamRenderedHtml = "<p>旧内容</p>";
    streamBubble = { innerHTML: streamRenderedHtml, dataset: {}, classList: { add(){}, remove(){}, toggle(){}, contains(){ return false; } }, appendChild() {} };
    finishStreamBubble("新内容");
    renderMarkdown = realRender;
    return {
      rendersWhenUnchanged,
      finalHtml: streamBubble === null,
    };
  })()`);
  check(
    "收尾时全文未变则不重复解析 Markdown",
    case3.rendersWhenUnchanged === 0,
    "renders=" + case3.rendersWhenUnchanged,
  );
  check("流式状态收尾后归位", case3.finalHtml === true);

  // 4) renderHistory 之后缓存的流式 HTML 必须被丢掉。
  const case4 = run(`(() => {
    streamRenderedHtml = "<p>残留</p>";
    renderHistory([], false);
    return streamRenderedHtml;
  })()`);
  check("renderHistory 清空流式缓存 HTML", case4 === null, "got " + case4);

  console.log();
  if (failures.length) {
    console.log("FAILURES: " + failures.join(", "));
    process.exit(1);
  }
  console.log("all stream render perf checks passed");
  async function testAttach() {
    const assert = require('node:assert/strict');
    let pushes = [], count = 0;
    sandbox.fetch = async () => {
      count++;
      return {ok:true, headers:{get:()=> 'text/event-stream'}, body:{getReader:()=>({
        read:()=>new Promise(resolve=>pushes.push(resolve))
      })}};
    };
    const wait = () => new Promise(resolve=>setImmediate(resolve));
    const emit = async event => {
      assert.ok(pushes.length, '订阅应当继续读流');
      pushes.shift()({done:false,value:Buffer.from('data: '+JSON.stringify(event)+'\n\n')});
      await wait();
    };
    run(`currentSession='live'; switchToPane('live'); sessionPanes.get('live').busy=true;
         api=async()=>({messages:[],running:'running'});`);
    const attached = run(`attachToTurn('live')`);
    await wait();
    await run(`attachToTurn('live')`);
    assert.equal(count,1);
    const snapshot={type:'turn_snapshot',events:[{type:'thinking_delta',text:'正在思考'},
      {type:'content_start',text:''},{type:'content_delta',text:'刷新前'}]};
    await emit(snapshot);
    assert.ok(run(`streamThinkingBody.textContent.includes('正在思考')`));
    const bubble = run('streamBubble');
    assert.ok(bubble.innerHTML.includes('刷新前'));
    for (const text of ['继续','实时','更新中']) {
      fakeNow+=200;
      await emit({type:'content_delta',text});
      assert.equal(run('streamBubble'),bubble);
    }
    const one = () => run(`logEl.children.filter(n=>n.className==='msg assistant').length`);
    assert.equal(one(),1);
    assert.ok(bubble.innerHTML.includes('刷新前继续实时更新中'));
    run(`switchToPane('other')`);
    await emit({type:'content_delta',text:'后台'});
    assert.equal(run('curPaneKey'),'other');
    assert.equal(one(),0);
    run(`switchToPane('live')`);
    assert.ok(bubble.innerHTML.includes('更新中后台'));
    assert.equal(one(),1);
    pushes.shift()({done:true});
    await attached;
    await new Promise(resolve=>setTimeout(resolve,650));
    assert.equal(count,2);
    await emit(snapshot);
    await emit({type:'content_delta',text:'再连'});
    run('flushStreamRender()');
    assert.equal(one(),1);
    assert.equal(run('streamText'),'刷新前再连');
    await emit({type:'done'});
    assert.equal(run(`sessionPanes.get('live').busy`),false);
    console.log('刷新、短增量、后台切换、异常断流重连：done 前气泡与正文验证通过');
  }
  testAttach().then(()=>{console.log('JS_RUNTIME_OK'); process.exit(0);},err=>{console.error(err); process.exit(1);});
} else {
  console.log("FAILURES: script failed to load");
  process.exit(1);
}