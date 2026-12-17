// 设置面板里"连接"和"模型"两个下拉框必须讲同一件事。
//
// 这里守的是一组会串起来的回归：
//
// 1. 连接下拉改的是"新会话的默认连接"，模型下拉必须跟着显示那条连接的
//    模型列表。以前模型列表是按当前会话去拿的，于是刚切到 minimax，模型
//    下拉里却还是 deepseek 的。
// 2. 连接配置里的模型名如果不在网关返回的列表里（换服务商忘了改模型名
//    就会留下这种组合），发请求必然被拒：unknown model。所以要自动换成
//    列表里真实存在的那个，并把连接配置一起改掉。
// 3. 改模型下拉要写回连接配置，而不是只改当前那一格会话。
// 4. 「全局默认」那一行必须显示 config.json 里 active 的连接和它的模型。
//
// Run: node web_js_model_sync_test.js <path-to-benben-web.js>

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
  let _text = "";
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
    appendChild(child) { this.children.push(child); return child; },
    append() {}, prepend() {}, insertBefore(child) { this.children.push(child); return child; },
    removeChild(child) { return child; }, remove() {},
    replaceChildren() { this.children = []; this.childElementCount = 0; },
    setAttribute() {}, removeAttribute() {}, getAttribute() { return null; },
    hasAttribute() { return false; }, focus() {}, blur() {}, click() {},
    scrollIntoView() {}, scrollTo() {},
    closest() { return null; }, matches() { return false; },
    querySelector() { return fakeEl(); }, querySelectorAll() { return []; },
    getContext() { return {}; }, toDataURL() { return ""; }, cloneNode() { return fakeEl(); },
    contains() { return false; },
    animate() { return { cancel() {}, finished: Promise.resolve() }; },
  };
  // 真实浏览器里 el.textContent = "" 会清掉所有子节点。下拉框重建选项时
  // 靠的就是这个，不实现的话 children 会一直累积，断言看到的就不是界面上的样子。
  Object.defineProperty(target, "textContent", {
    get() { return _text; },
    set(value) {
      _text = String(value);
      if (_text === "") this.children = [];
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

// ---- 服务端假象 -------------------------------------------------------
//
// 连接和模型列表都在这里：deepseek 有 deepseek-*，minimax 有 MiniMax-*。
// minimax 的默认模型故意写成 deepseek-flash——就是那种"换了服务商忘了改
// 模型名"的残留配置。
const CONNECTIONS = [
  {
    name: "deepseek", provider: "deepseek", base_url: "https://api.deepseek.com/v1",
    api_format: "openai-chat-completions", model: "deepseek-flash",
    key_hint: "sk-****0001", has_key: true, active: false, runtime: false,
  },
  {
    name: "minimax", provider: "minimax", base_url: "https://api.minimaxi.com/anthropic",
    api_format: "anthropic-messages", model: "deepseek-flash",
    key_hint: "sk-****0002", has_key: true, active: true, runtime: true,
  },
];
const MODEL_LISTS = {
  deepseek: ["deepseek-chat", "deepseek-flash", "deepseek-reasoner"],
  minimax: ["MiniMax-M2", "MiniMax-M3", "MiniMax-M3.1-Flash", "MiniMax-M4"],
};

const calls = [];
// 记下服务端侧的"当前状态"，模拟 config.json 真的被改了。
const server = {
  active: "minimax",
  models: { deepseek: "deepseek-flash", minimax: "deepseek-flash" },
  session: { connection: "minimax", model: "deepseek-flash" },
};

function jsonResponse(body) {
  return Promise.resolve({
    ok: true, status: 200, body: null,
    text() { return Promise.resolve(JSON.stringify(body)); },
  });
}

function connectionsPayload() {
  return {
    connections: CONNECTIONS.map((c) => Object.assign({}, c, {
      model: server.models[c.name],
      active: server.active === c.name,
      runtime: server.active === c.name,
    })),
    active: server.active,
    runtime: server.active,
    protocols: ["openai-chat-completions", "openic-responses", "anthropic-messages"],
    presets: {},
    env_overrides: [],
  };
}

function fetchStub(url, options) {
  const target = String(url);
  const method = (options && options.method) || "GET";
  const body = options && options.body ? JSON.parse(options.body) : null;
  calls.push({ url: target, method: method, body: body });

  if (target.indexOf("/api/model/capabilities/batch") >= 0) {
    const items = (body && body.items) || [];
    return jsonResponse({
      updated: items.filter((item) => !item.remove).map((item) => ({
        key: String(item.provider || "custom").toLowerCase() + "/" + String(item.model).toLowerCase(),
        name: item.model,
        context_window: item.context_window,
        max_output_tokens: item.max_output_tokens,
        input: item.input,
        output: item.output,
        input_known: true,
        output_known: true,
        supports_tools: item.supports_tools,
        supports_reasoning: item.supports_reasoning,
        notes: item.notes || "",
        source: "models.json",
        updated: "2026-01-01",
      })),
      removed: items.filter((item) => item.remove)
        .map((item) => String(item.provider || "custom").toLowerCase() + "/" + String(item.model).toLowerCase()),
    });
  }
  if (target.indexOf("/api/model/capabilities") >= 0) {
    return jsonResponse({
      providers: [{
        provider: "deepseek",
        connections: ["deepseek"],
        models: [
          {
            key: "deepseek/deepseek-chat", provider: "deepseek", model: "deepseek-chat",
            connections: ["deepseek"], editable_connection: "deepseek",
            configured: true, locked: false, needs_model_info: false,
            info: {
              key: "deepseek/deepseek-chat", name: "deepseek-chat",
              context_window: 64000, max_output_tokens: 4096,
              input: ["text"], output: ["text"], input_known: true, output_known: true,
              supports_tools: true, supports_reasoning: false,
              notes: "saved", source: "models.json", updated: "2026-01-01",
            },
          },
          {
            key: "deepseek/deepseek-new", provider: "deepseek", model: "deepseek-new",
            connections: ["deepseek"], editable_connection: "deepseek",
            configured: false, locked: false, needs_model_info: true,
            info: {
              key: "deepseek/deepseek-new", name: "deepseek-new",
              context_window: 128000, max_output_tokens: 8192,
              input: ["text"], output: ["text"], input_known: false, output_known: false,
              supports_tools: true, supports_reasoning: null,
              api_format: "openai-responses",
              notes: "", source: "fallback", updated: "2026-01-01",
            },
          },
        ],
      }],
      errors: [],
    });
  }
  if (target.indexOf("/api/session/models") >= 0) {
    const rows = [];
    for (const name of Object.keys(MODEL_LISTS)) {
      const provider = name;
      for (const model of MODEL_LISTS[name]) {
        const configured = model === "deepseek-chat" || model === "MiniMax-M2";
        rows.push({
          connection: name,
          provider: provider,
          model: model,
          configured: configured,
          needs_model_info: !configured,
          has_key: true,
          source: configured ? "models.json" : "remote",
        });
      }
    }
    rows.push({
      connection: "gwm",
      provider: "custom",
      model: "gwm-fast",
      configured: true,
      needs_model_info: false,
      has_key: true,
      source: "models.json",
    });
    return jsonResponse({
      models: rows,
      current: server.session,
      errors: [],
    });
  }
  if (target.indexOf("/api/connections/models") >= 0) {
    const name = body && body.name;
    return jsonResponse({ models: MODEL_LISTS[name] || [] });
  }
  if (target.indexOf("/api/connections/use") >= 0) {
    server.active = body.name;
    return jsonResponse({ active: body.name, model: server.models[body.name] });
  }
  if (target.indexOf("/api/connections/update-model") >= 0) {
    server.models[body.name] = body.model;
    return jsonResponse({ ok: true, connection: body.name, model: body.model });
  }
  if (target.indexOf("/api/models") >= 0) {
    const m = target.match(/[?&]connection=([^&]+)/);
    const name = m ? decodeURIComponent(m[1]) : server.active;
    return jsonResponse({
      models: MODEL_LISTS[name] || [],
      current: server.models[name],
      connection: name,
      info: { key: server.models[name], name: server.models[name] },
    });
  }
  if (target.indexOf("/api/connections") >= 0) return jsonResponse(connectionsPayload());
  if (target.indexOf("/api/runtime") >= 0) {
    return jsonResponse({ busy: false, waiting: false, session: "aaaaaaaa", model: server.models[server.active], workspace: "/tmp" });
  }
  if (target.indexOf("/api/sessions") >= 0) return jsonResponse({ sessions: [], total: 0 });
  if (target.indexOf("/api/state") >= 0) return jsonResponse({ session: "aaaaaaaa", model: server.models[server.active] });
  if (target.indexOf("/api/model/info") >= 0) {
    return jsonResponse({ provider: "minimax", connection: "minimax", model: "x", info: {}, needs_model_info: false });
  }
  if (target.indexOf("/api/model") >= 0 && method === "POST") {
    server.session = {
      connection: body.connection || server.session.connection,
      model: body.model,
    };
    return jsonResponse({
      connection: server.session.connection,
      model: server.session.model,
      info: {},
      needs_model_info: false,
    });
  }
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

const connEl = el("connection-select");
const modelEl = el("model");
const statusEl = el("status");
const connDefaultEl = el("conn-default");
const settingsDefaultEl = el("settings-default");

function options() { return modelEl.children.map((o) => o.value); }
function labels() { return modelEl.children.map((o) => o.textContent); }

(async function run() {
  // ---- 1. 全局默认那一行 --------------------------------------------
  await ctx.refreshConnections();
  check(
    "全局默认显示 active 连接和它的模型",
    connDefaultEl.textContent === "全局默认：minimax · deepseek-flash",
    JSON.stringify(connDefaultEl.textContent),
  );
  check(
    "设置面板里也显示全局默认",
    settingsDefaultEl.textContent === connDefaultEl.textContent,
    JSON.stringify(settingsDefaultEl.textContent),
  );

  // ---- 2. 切连接后模型列表来自那条连接 ------------------------------
  server.active = "deepseek";
  connEl.value = "minimax";
  await connEl.onchange();
  await new Promise((r) => setTimeout(r, 50));

  const minimaxModels = MODEL_LISTS.minimax;
  check(
    "切到 minimax 后模型列表是 minimax 的",
    options().every((o) => minimaxModels.indexOf(o) >= 0 || o === "deepseek-flash"),
    JSON.stringify(options()),
  );
  check(
    "模型列表里不残留 deepseek 专属模型",
    options().indexOf("deepseek-chat") < 0 && options().indexOf("deepseek-reasoner") < 0,
    JSON.stringify(options()),
  );

  // ---- 3. 配置里的无效模型被自动纠正 ---------------------------------
  check(
    "无效模型被换成列表里真实存在的那个",
    server.models.minimax === minimaxModels[0],
    "配置里还是 " + server.models.minimax,
  );
  check(
    "模型下拉选中的是纠正后的模型",
    modelEl.value === minimaxModels[0],
    JSON.stringify(modelEl.value),
  );
  check(
    "纠正写回了连接配置",
    calls.some((c) => c.url.indexOf("/api/connections/update-model") >= 0
      && c.body && c.body.name === "minimax" && c.body.model === minimaxModels[0]),
    JSON.stringify(calls.filter((c) => c.url.indexOf("update-model") >= 0)),
  );
  check(
    "状态栏说明了纠正",
    String(statusEl.textContent).indexOf("不在该连接的模型列表里") >= 0,
    JSON.stringify(statusEl.textContent),
  );

  // ---- 4. 改模型下拉会写回连接配置 -----------------------------------
  server.active = "minimax";
  server.models.minimax = minimaxModels[0];
  await ctx.refreshConnections();
  modelEl.value = "MiniMax-M4";
  await modelEl.onchange();
  await new Promise((r) => setTimeout(r, 50));
  check(
    "改模型下拉写回连接配置",
    server.models.minimax === "MiniMax-M4",
    "配置里是 " + server.models.minimax,
  );
  check(
    "改模型下拉没有去动会话级的 /api/model",
    !calls.some((c) => c.method === "POST" && c.url.indexOf("/api/model") >= 0),
    JSON.stringify(calls.filter((c) => c.method === "POST")),
  );

  // ---- 5. 不在列表里的模型会被标出来 ---------------------------------
  ctx.setModelOptions(["MiniMax-M2", "MiniMax-M4"], "deepseek-flash");
  check(
    "不在列表里的模型带标记",
    labels().some((t) => t.indexOf("deepseek-flash") >= 0 && t.indexOf("不在当前列表") >= 0),
    JSON.stringify(labels()),
  );

  // ---- 6. 主页底部的单一模型下拉：提供者、能力状态和切换请求 --------
  vm.runInContext("currentSession = 'aaaaaaaa'", ctx);
  server.session = { connection: "minimax", model: "MiniMax-M4" };
  await ctx.loadSessionPicker();
  const sessionModelEl = el("session-model");
  const sessionOptions = [];
  for (const group of sessionModelEl.children) {
    for (const option of group.children || []) {
      sessionOptions.push({
        value: option.value,
        label: option.textContent,
        group: group.label,
      });
    }
  }
  const sessionLabels = sessionOptions.map((item) => item.label);
  check(
    "会话模型下拉按连接分组",
    sessionModelEl.children.length === 3
      && sessionModelEl.children[0].label === "deepseek"
      && sessionModelEl.children[1].label === "minimax"
      && sessionModelEl.children[2].label === "gwm",
    JSON.stringify(sessionModelEl.children.map((group) => group.label)),
  );
  check(
    "会话模型选项体现提供者",
    sessionLabels.some((text) => text.indexOf("deepseek / deepseek-chat") >= 0)
      && sessionLabels.some((text) => text.indexOf("minimax / MiniMax-M4") >= 0),
    JSON.stringify(sessionLabels),
  );
  check(
    "自定义连接不显示 custom",
    sessionLabels.some((text) => text.indexOf("gwm / gwm-fast") >= 0)
      && !sessionLabels.some((text) => text.indexOf("gwm · custom") >= 0)
      && !sessionLabels.some((text) => text.indexOf("gwm (custom)") >= 0),
    JSON.stringify(sessionLabels),
  );
  check(
    "会话模型用图标区分已配置和未配置",
    sessionLabels.some((text) => text.indexOf("✓") >= 0)
      && sessionLabels.some((text) => text.indexOf("○") >= 0)
      && !sessionLabels.some((text) =>
        text.indexOf("已配置") >= 0 || text.indexOf("未配置") >= 0),
    JSON.stringify(sessionLabels),
  );
  check(
    "会话模型下拉选中当前模型",
    sessionModelEl.value === JSON.stringify(["minimax", "MiniMax-M4"]),
    JSON.stringify(sessionModelEl.value),
  );

  calls.length = 0;
  sessionModelEl.value = JSON.stringify(["deepseek", "deepseek-chat"]);
  await sessionModelEl.onchange();
  await new Promise((r) => setTimeout(r, 50));
  const sessionSwap = calls.find((c) =>
    c.method === "POST" && c.url.indexOf("/api/model") >= 0);
  check(
    "切换会话模型同时提交连接和模型",
    sessionSwap && sessionSwap.body
      && sessionSwap.body.connection === "deepseek"
      && sessionSwap.body.model === "deepseek-chat"
      && sessionSwap.body.session === "aaaaaaaa",
    JSON.stringify(sessionSwap),
  );
  check(
    "切换会话模型不写回连接配置",
    !calls.some((c) => c.url.indexOf("/api/connections/update-model") >= 0),
    JSON.stringify(calls.filter((c) => c.url.indexOf("update-model") >= 0)),
  );

  // ---- 7. 模型能力表格按 provider 分组，未设置需先加入，移除需保存 ----
  calls.length = 0;
  await ctx.loadModelCapabilities();
  let capRows = ctx.capAllRows();
  const savedRow = capRows.find((row) => row.model === "deepseek-chat");
  const newRow = capRows.find((row) => row.model === "deepseek-new");
  check(
    "模型能力按 provider 分组",
    capRows.length === 2 && savedRow && newRow,
    JSON.stringify(capRows.map((row) => row.key)),
  );
  check(
    "已保存的默认进入已设置",
    savedRow.configured === true && savedRow.included === true,
    JSON.stringify([savedRow.configured, savedRow.included]),
  );
  check(
    "未配置模型默认未设置",
    savedRow.configured === true && newRow.configured === false
      && savedRow.included === true && newRow.included === false,
    JSON.stringify([savedRow.configured, newRow.configured, savedRow.included, newRow.included]),
  );
  check(
    "模型协议草稿来自模型能力",
    savedRow.draft.api_format === ""
      && newRow.draft.api_format === "openai-responses",
    JSON.stringify([savedRow.draft.api_format, newRow.draft.api_format]),
  );
  ctx.capAddRow(newRow);
  check(
    "未设置模型加入后进入已设置",
    newRow.included === true && newRow.dirty === true,
    JSON.stringify([newRow.included, newRow.dirty]),
  );
  calls.length = 0;
  await ctx.saveModelCapabilities();
  const addBatch = calls.find((c) => c.url.indexOf("/api/model/capabilities/batch") >= 0);
  check(
    "只保存加入的模型",
    addBatch && addBatch.body.items.length === 1
      && addBatch.body.items[0].model === "deepseek-new"
      && addBatch.body.items[0].api_format === "openai-responses"
      && !addBatch.body.items[0].remove,
    JSON.stringify(addBatch),
  );
  ctx.openModelInfoModal({
    context_window: 64000, max_output_tokens: 4096,
    input: ["text"], output: ["text"], api_format: "anthropic-messages",
  }, "deepseek", "deepseek-new", "deepseek");
  check(
    "模型能力弹窗回填协议",
    el("mi-api-format").value === "anthropic-messages",
    JSON.stringify(el("mi-api-format").value),
  );
  ctx.closeModelInfoModal();
  check(
    "保存后转为已配置",
    newRow.configured === true && newRow.dirty === false,
    JSON.stringify([newRow.configured, newRow.dirty]),
  );
  ctx.capRemoveRow(newRow);
  check(
    "移除后回到未设置",
    newRow.included === false && newRow.removePending === true,
    JSON.stringify([newRow.included, newRow.removePending]),
  );
  calls.length = 0;
  await ctx.saveModelCapabilities();
  const removeBatch = calls.find((c) => c.url.indexOf("/api/model/capabilities/batch") >= 0);
  check(
    "移除也通过批量保存",
    removeBatch && removeBatch.body.items.length === 1
      && removeBatch.body.items[0].model === "deepseek-new"
      && removeBatch.body.items[0].remove === true,
    JSON.stringify(removeBatch),
  );

  // ---- 8. 模型列表原始数据汇总表 --------------------------------
  const openaiLike = ctx.rawModelSummaryRow({
    id: "C6-Carbon-4", object: "model", created: 1626777600,
    owned_by: "openai", supported_endpoint_types: ["openai", "gemini"],
  });
  check(
    "原始模型表提取 OpenAI 风格字段",
    openaiLike.id === "C6-Carbon-4"
      && openaiLike.owner === "openai"
      && openaiLike.endpoints === "openai, gemini"
      && /^\d{4}-\d{2}-\d{2}$/.test(openaiLike.created)
      && openaiLike.name === "none"
      && openaiLike.inputLimit === "none"
      && openaiLike.outputLimit === "none",
    JSON.stringify(openaiLike),
  );
  const minimaxLike = ctx.rawModelSummaryRow({
    id: "MiniMax-M3.1-Flash", object: "model", created: 1789556118,
    owned_by: "minimax",
  });
  check(
    "原始模型表缺失字段显示 none",
    minimaxLike.endpoints === "none"
      && minimaxLike.name === "none"
      && minimaxLike.inputLimit === "none",
    JSON.stringify(minimaxLike),
  );
  const geminiLike = ctx.rawModelSummaryRow({
    name: "models/gemini-2.5-pro", displayName: "Gemini 2.5 Pro",
    supportedGenerationMethods: ["generateContent", "countTokens"],
    inputTokenLimit: 1048576, outputTokenLimit: 65536,
  });
  check(
    "原始模型表提取 Gemini 风格字段",
    geminiLike.id === "models/gemini-2.5-pro"
      && geminiLike.name === "Gemini 2.5 Pro"
      && geminiLike.endpoints === "generateContent, countTokens"
      && geminiLike.created === "none"
      && geminiLike.inputLimit === "1048576"
      && geminiLike.outputLimit === "65536",
    JSON.stringify(geminiLike),
  );
  check(
    "原始模型表识别 models 数组",
    ctx.extractRawModelRows({ models: [{ name: "models/gemini-2" }] }).length === 1,
  );
  const rawCount = ctx.renderRawModelsTable({ data: [
    { id: "z-model", owned_by: "openai", created: 1626777600 },
    { id: "a-model", owned_by: "openai" },
  ] });
  check(
    "原始模型表渲染行并按 ID 排序",
    rawCount === 2
      && el("raw-models-tbody").children.length === 2
      && el("raw-models-tbody").children[0].children[0].textContent === "a-model"
      && el("raw-models-table-wrap").hidden === false
      && el("raw-models-summary").textContent === "共 2 个模型",
    JSON.stringify([rawCount, el("raw-models-tbody").children.length]),
  );

  console.log();
  if (failures) {
    console.log("FAILURES: " + failures);
    process.exit(1);
  }
  console.log("all model-sync checks passed");
})();
