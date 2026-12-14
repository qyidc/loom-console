/* Loom Console 前端逻辑
 * 页面: 模型包 / 对话 / 算子工作台 / 监控 / 日志 / 设置
 */
"use strict";

/* ------------------------------- 小工具 ------------------------------- */
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => Array.from(el.querySelectorAll(s));

function esc(s) {
  return String(s == null ? "" : s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}
function fmtBytes(n) {
  if (!n && n !== 0) return "-";
  const u = ["B", "KB", "MB", "GB", "TB"];
  let i = 0;
  while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
  return (i === 0 ? n.toFixed(0) : n.toFixed(1)) + " " + u[i];
}
function fmtUptime(sec) {
  if (!sec) return "-";
  const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = Math.floor(sec % 60);
  return (h ? h + "h " : "") + (m ? m + "m " : "") + s + "s";
}
function nowTs() {
  const d = new Date();
  const p = (x) => String(x).padStart(2, "0");
  return `${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
}
function ctxLabel(n) {
  if (!n) return "-";
  if (n >= 1048576) return (n / 1048576).toFixed(1).replace(/\.0$/, "") + "M";
  return Math.round(n / 1024) + "K";
}

function pkgKey(p) {
  return String((p && p.path) || "").toLowerCase().replace(/\\/g, "/").replace(/\/+$/, "");
}

function loadedPkgKeys() {
  const serve = S.serve;
  const out = new Set();
  if (!serve || serve.phase !== "running") return out;
  // 以引擎实际注册的模型 id 为准（多个模型逐一映射），pkg 仅作兜底：
  // 管理器重启/切换模型后 SERVE.pkg 可能是陈旧路径，不能据此判断哪个卡片在运行。
  for (const m of serve.models || []) {
    const mid = String(m.id || "").toLowerCase();
    if (!mid) continue;
    const hit = (S.packages || []).find(
      (p) => String(p.id || "").toLowerCase() === mid || pkgKey(p).split("/").pop() === mid
    );
    if (hit) out.add(pkgKey(hit));
  }
  if (!out.size && serve.pkg) out.add(pkgKey({ path: serve.pkg }));
  return out;
}

function loadedPkgKey() {
  const s = loadedPkgKeys();
  return s.size ? [...s][0] : "";
}

function isPkgLoaded(p) {
  const k = pkgKey(p);
  return !!k && loadedPkgKeys().has(k);
}

function focusPackage(path) {
  switchTab("packages");
  const key = pkgKey({ path });
  setTimeout(() => {
    const card = $$(".pkg-card").find((c) => pkgKey({ path: c.dataset.path }) === key);
    if (!card) return;
    card.classList.add("focus");
    card.scrollIntoView({ block: "center", behavior: "smooth" });
    setTimeout(() => card.classList.remove("focus"), 1600);
  }, 60);
}

async function api(path, opts = {}) {
  // 硬超时：任何接口卡住都不能让整页停在骨架屏
  const { timeoutMs = 20000, ...rest } = opts;
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), timeoutMs);
  try {
    const r = await fetch(path, {
      headers: { "Content-Type": "application/json" },
      ...rest,
      signal: rest.signal || ctrl.signal,
    });
    const ct = r.headers.get("content-type") || "";
    if (!ct.includes("json")) return { ok: r.ok, status: r.status, data: await r.text() };
    return r.json();
  } finally {
    clearTimeout(timer);
  }
}

/* ------------------------------- 状态 ------------------------------- */
const S = {
  tab: "packages",
  packages: [],
  serve: null,
  version: "",
  devices: [],
  memTotal: 0,
  memAvail: 0,
  vramTotal: 0,
  gpuName: "",
  theme: "dark",
  apiInfo: null,
  ggufFiles: [],
  genTemplates: [],
  genChecked: null,
  kernelFiles: [],
  kernelSamples: [],
  kernelTemplates: [],
  curFile: "templates/row_scale.loom",
  curContent: "",
  dirty: false,
  chatBusy: false,
  lastMetrics: null,
  engines: null,
  tpsHistory: [],
  chat: {
    messages: [],
    temperature: 0.7,
    top_p: 0.95,
    max_tokens: -1,
    thinking: true,
    reasoning_effort: "auto",
  },
};

/* ------------------------------- 初始化 ------------------------------- */
async function init() {
  renderVersion();
  try {
    bindEvents();
    await loadConfig().catch((e) => console.warn("loadConfig failed:", e));
    applyTheme(S.theme);
    await refreshAll();
    setInterval(pollServe, 2000);
    setInterval(() => {
      if (S.tab === "monitor") pollMetrics();
      if (S.tab === "logs") pollLogs();
    }, 2000);
    pollMetrics();
  } catch (e) {
    console.error(e);
    showCrash("初始化失败: " + e.message);
  }
}

function renderVersion() {
  const v = S.appVersion || "—";
  const a = $("#app-ver"); if (a) a.textContent = "v" + v;
  const b = $("#side-ver"); if (b) b.textContent = "v" + v;
}

async function refreshAll() {
  const [ver, dev, pkgs, serve] = await Promise.all([
    api("/api/version").catch(() => ({})),
    api("/api/devices").catch(() => ({})),
    api("/api/packages").catch(() => ({})),
    api("/api/serve/status").catch(() => ({})),
  ]);
  S.version = ver.data || "";
  S.appVersion = ver.app_version || "";
  renderVersion();
  S.devices = dev.data || [];
  S.memTotal = dev.mem_total_gb || 0;
  S.memAvail = dev.mem_avail_gb || 0;
  S.vramTotal = dev.vram_total_gb || 0;
  S.gpuName = dev.gpu_name || "";
  S.packages = pkgs.data || [];
  S.serve = serve.data || null;
  renderPackages();
  renderInfoBar();
  renderServePill();
  const _dev = S.serve && S.serve.device && S.serve.device.includes("://") ? S.serve.device : "rdna://0";
  $("#cl-device").value = _dev;
  await Promise.all([loadKernels(), loadGgufFiles(), loadGenTemplates()]);
}


function renderHidden(list) {
  const box = $("#hidden-list");
  if (!box) return;
  if (!list.length) { box.textContent = "无"; return; }
  box.innerHTML = "";
  list.forEach((path) => {
    const row = document.createElement("div");
    row.className = "hidden-row";
    row.setAttribute("style", "display:flex;align-items:center;gap:10px;margin:6px 0;padding:6px 10px;border:1px solid rgba(0,0,0,.08);border-radius:8px;background:rgba(0,0,0,.03)");
    const sp = document.createElement("span");
    sp.className = "hidden-path";
    sp.title = path; sp.textContent = path;
    sp.setAttribute("style", "flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:11.5px;font-family:ui-monospace,Consolas,monospace");
    const b = document.createElement("button");
    b.className = "btn ghost sm"; b.dataset.h = path; b.textContent = "恢复显示";
    b.setAttribute("style", "flex:none;padding:4px 10px;font-size:12px");
    row.appendChild(sp); row.appendChild(b);
    box.appendChild(row);
  });
  box.querySelectorAll("[data-h]").forEach((b) => {
    b.addEventListener("click", async () => {
      const r = await api("/api/models/unhide", { method: "POST", body: JSON.stringify({ path: b.dataset.h }) });
      if (r.ok) { toast("已恢复显示"); await loadConfig(); await refreshAll(); }
      else toast("恢复失败：" + (r.error || ""), false);
    });
  });
}


/* ---------------------------- 组件与更新 ---------------------------- */
/* ------------------------------ 引擎状态 ------------------------------ */
async function loadEngines() {
  const r = await api("/api/engines");
  if (!r.ok) return;
  const d = r.data || {};
  S.engines = d;
  const e = d.engines || {};
  const loom = e.loom || {}, llama = e.llama || {};
  const l1 = $("#eng-loom-state"), l2 = $("#eng-llama-state"), hint = $("#eng-hint");
  if (l1) l1.textContent = loom.ready ? ("已安装 " + (loom.version_text || loom.version || "")).slice(0, 90) : "未安装";
  if (l2) l2.textContent = llama.ready ? ("已安装 " + (llama.version_text || llama.version || "")).slice(0, 90) : "未安装";
  const pr = d.progress || {};
  if (hint) {
    if (pr.active) {
      const pct = pr.total ? Math.round((pr.got / pr.total) * 100) : 0;
      hint.textContent = "正在" + (pr.phase || "下载") + " … " +
        (pr.total ? pct + "%（" + (pr.got / 1048576).toFixed(1) + "/" + (pr.total / 1048576).toFixed(1) + " MB）" : "");
    } else if (pr.error) {
      hint.textContent = "上次下载失败：" + pr.error;
    } else {
      hint.textContent = "首次启动会自动下载缺失的引擎；也可在此手动更新到最新版。";
    }
  }
}

async function installEngine(which) {
  const r = await api("/api/engines/install", { method: "POST", body: { which } });
  toast(r.ok ? ("已开始下载 " + which + " 引擎") : ((r.error || "启动失败")), r.ok);
  setTimeout(loadEngines, 800);
  const timer = setInterval(async () => {
    await loadEngines();
    const pr = (S.engines && S.engines.progress) || {};
    if (!pr.active) { clearInterval(timer); await loadEngines(); }
  }, 1500);
}

async function loadComponents() {
  const r = await api("/api/components");
  if (!r.ok) return;
  renderComponents(r.data || {});
}

function _verTag(el, cur, latest, updatable) {
  if (!el) return;
  el.textContent = updatable ? "可升级" : (cur && latest ? "已是最新" : "—");
  el.className = "tag " + (updatable ? "warn" : (cur && latest ? "ok" : ""));
}

function renderComponents(d) {
  const lemon = (d.lemonade && d.lemonade.reachable);
  const rows = [["loom", "loom-serve"], ["llama", "llama-server"]];
  rows.forEach(([k]) => {
    const c = d[k] || {};
    const curEl = $("#comp-" + k + "-cur");
    const latEl = $("#comp-" + k + "-latest");
    const stEl = $("#comp-" + k + "-state");
    const btn = $("#btn-comp-" + k);
    if (curEl) curEl.textContent = c.version || "未检测到";
    if (latEl) latEl.textContent = c.latest || (lemon ? "—" : "需 Lemonade");
    _verTag(stEl, c.version, c.latest, c.updatable);
    if (btn) {
      btn.disabled = !c.updatable || !lemon;
      btn.textContent = c.updatable ? "升级到 " + (c.latest || "") : "已是最新";
    }
  });
  const msg = $("#comp-msg");
  if (msg) msg.textContent = lemon ? "" : "Lemonade 未运行，无法自动检查/升级（启动 Lemonade 后点“检查更新”）";
}

async function upgradeComponent(name) {
  const label = name === "loom" ? "loom-serve" : "llama-server";
  if (!confirmDialog("升级 " + label + "？\n\n\nLemonade 会下载并安装最新后端，期间该引擎不可用（模型需要重新加载）。")) return;
  toast("开始升级 " + label + "…");
  const r = await api("/api/components/upgrade", { component: name });
  if (!r.ok) { toast("升级失败：" + (r.error || "接口错误")); return; }
  toast(label + " 升级请求已提交，完成后版本号会更新");
  // 轮询几轮，看版本是否变化
  let cur = null;
  for (let i = 0; i < 40; i++) {
    await new Promise((res) => setTimeout(res, 3000));
    const rr = await api("/api/components");
    if (!rr.ok) continue;
    const v = ((rr.data || {})[name] || {}).version;
    if (i === 0) cur = v;
    if (v && !((rr.data || {})[name] || {}).updatable) { renderComponents(rr.data || {}); toast(label + " 已升级到 " + v); return; }
  }
  toast(label + " 升级仍在进行，稍后点“检查更新”确认");
}

async function loadConfig() {
  const r = await api("/api/config");
  if (!r.ok) return;
  const c = r.data || {};
  $("#cfg-loom-dir").value = c.loom_dir || "";
  $("#cfg-manager-port").value = c.manager_port || 8788;
  $("#cfg-serve-port").value = c.serve_port || 18080;
  $("#cfg-device").value = c.device || "rdna://0";
  $("#cfg-pkg-dirs").value = (c.package_dirs || []).join("\n");
  if ($("#cfg-repo")) $("#cfg-repo").value = c.repo || "hf";
  if ($("#cfg-ms-token")) $("#cfg-ms-token").value = c.ms_token || "";
  if ($("#cfg-gen-dir")) $("#cfg-gen-dir").value = c.generated_dir || "";
  if ($("#cfg-memory")) $("#cfg-memory").value = (c.serve && c.serve.memory_bytes_gb) || 0;
  if ($("#cfg-engine")) $("#cfg-engine").value = c.default_engine || "loom";
  if ($("#cfg-stability")) $("#cfg-stability").checked = !!(c.serve && c.serve.stability_mode);
  if ($("#cfg-spec")) $("#cfg-spec").checked = !!c.speculative;
  if ($("#cfg-llama")) $("#cfg-llama").value = c.llama_server || "";
  if ($("#cfg-download-dir")) $("#cfg-download-dir").value = c.download_dir || "";
  if ($("#cfg-gen-ctx")) $("#cfg-gen-ctx").value = String(c.gen_context || 32768);
  if ($("#cfg-mtcap")) $("#cfg-mtcap").value = String((c.chat && c.chat.max_tokens_cap != null) ? c.chat.max_tokens_cap : 32768);
  renderHidden(c.hidden_packages || []);
  loadEngines();
  S.theme = c.theme === "light" ? "light" : "dark";
  loadComponents();
  if (c.chat) {
    if (c.chat.temperature != null) S.chat.temperature = c.chat.temperature;
    if (c.chat.top_p != null) S.chat.top_p = c.chat.top_p;
    if (c.chat.max_tokens != null) S.chat.max_tokens = c.chat.max_tokens;
    if (c.chat.thinking != null) S.chat.thinking = c.chat.thinking;
  }
  syncParamUI();
}

/* ------------------------------- 主题 / 提示 ------------------------------- */
function applyTheme(t) {
  S.theme = t === "light" ? "light" : "dark";
  document.documentElement.setAttribute("data-theme", S.theme);
  const btn = $("#btn-theme");
  if (btn) btn.textContent = S.theme === "light" ? "☀" : "🌙";
}
async function toggleTheme() {
  const next = S.theme === "light" ? "dark" : "light";
  applyTheme(next);
  try { await api("/api/config", { method: "POST", body: JSON.stringify({ theme: next }) }); } catch (e) { /* ignore */ }
}
let _toastTimer = null;
function toast(msg, ok = true, ms = 3600) {
  const el = $("#toast");
  if (!el) return;
  el.textContent = msg;
  el.classList.toggle("err", !ok);
  el.classList.remove("hidden");
  clearTimeout(_toastTimer);
  _toastTimer = setTimeout(() => el.classList.add("hidden"), ms);
}
async function loadApiInfo() {
  const r = await api("/api/api-info").catch(() => null);
  if (!r || !r.ok) return;
  S.apiInfo = r.data;
  if (S.tab === "monitor") renderApiInfo();
}
function renderApiInfo() {
  const box = $("#api-info-body");
  if (!box) return;
  const a = S.apiInfo || {};
  const row = (k, v) => `<div class="kv"><span class="k">${k}</span><span class="v"><code>${esc(String(v ?? "-"))}</code></span></div>`;
  box.innerHTML =
    row("Base URL（推荐）", a.base_url) +
    row("对话接口", a.chat_url) +
    row("模型名", a.model) +
    row("上下文", a.context_length ? a.context_length.toLocaleString() + " tokens" : "-") +
    row("最大输出", a.max_output_tokens ? a.max_output_tokens.toLocaleString() + " tokens" : "-") +
    row("直连 loom-serve", a.raw_base_url || "-") +
    row("鉴权", a.auth_note || "无需鉴权") +
    (a.pool_limit_gb ? row("弹性池上限", a.pool_limit_gb + " GB（受系统内存限制）") : "") +
    '<div class="actions"><button class="btn small ghost" id="btn-copy-api">复制 Base URL</button></div>';
  const cp = $("#btn-copy-api");
  if (cp) cp.onclick = () => {
    const txt = (S.apiInfo && S.apiInfo.base_url) || "";
    try { navigator.clipboard.writeText(txt); } catch (e) { /* ignore */ }
    toast("已复制：" + txt);
  };
}

/* ------------------------------- 事件绑定 ------------------------------- */
function bindEvents() {
  $$("#tabs .tab").forEach((b) => b.addEventListener("click", () => switchTab(b.dataset.tab)));
  $("#btn-settings").addEventListener("click", () => switchTab("settings"));
  $("#btn-check-ver")?.addEventListener("click", async () => {
    try {
      const r = await api("/api/version");
      toast("当前版本 v" + (r.app_version || "?") + "（自动检查更新需连发布页）");
    } catch (e) { toast("检查失败: " + e.message); }
  });
  if ($("#btn-download")) $("#btn-download").addEventListener("click", openDownloadModal);
  if ($("#btn-multi")) $("#btn-multi").addEventListener("click", openMultiModal);
  if ($("#dl-close")) $("#dl-close").addEventListener("click", closeDownloadModal);
  if ($("#dl-search")) $("#dl-search").addEventListener("click", searchRepos);
  if ($("#dl-query")) $("#dl-query").addEventListener("keydown", (e) => { if (e.key === "Enter") searchRepos(); });
  if ($("#multi-close")) $("#multi-close").addEventListener("click", closeMultiModal);
  if ($("#multi-start")) $("#multi-start").addEventListener("click", startMulti);
  $("#btn-theme")?.addEventListener("click", toggleTheme);
  $("#btn-refresh-models").addEventListener("click", () => refreshAll());
  $("#cl-start-empty").addEventListener("click", () => startServe(null));
  $("#pkg-grid")?.addEventListener("click", onPkgGridClick);
  $("#model-list")?.addEventListener("click", onPkgListClick);

  // chat
  $("#btn-params").addEventListener("click", () => $("#params-panel").classList.toggle("hidden"));
  $("#btn-params-reset").addEventListener("click", resetParams);
  $("#btn-send").addEventListener("click", sendMessage);
  $("#btn-stop").addEventListener("click", stopChat);
  $("#input").addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); sendMessage(); }
  });
  bindParamInputs();

  // kernels
  $("#btn-kb-refresh")?.addEventListener("click", loadKernels);
  $("#btn-gguf-refresh").addEventListener("click", loadGgufFiles);
  $("#gguf-files").addEventListener("click", (e) => {
    const el = e.target.closest("[data-gguf]");
    if (el) setGenPath(el.dataset.gguf);
  });
  $("#tpl-files").addEventListener("click", (e) => {
    const el = e.target.closest("[data-tpl]");
    if (el) $("#gen-template").value = el.dataset.tpl;
  });
  $("#btn-gen-check").addEventListener("click", checkGguf);
  $("#btn-gen-generate").addEventListener("click", generateFromForm);
  $("#btn-gen-import").addEventListener("click", () => {
    const p = $("#gen-path").value.trim();
    if (p) importPath(p);
    else openImportModal();
  });
  $("#btn-import-gguf").addEventListener("click", openImportModal);
  $("#btn-gen-gguf").addEventListener("click", () => {
    switchTab("kernels");
    setTimeout(() => $("#gen-path").focus(), 60);
  });
  $("#kb-files")?.addEventListener("click", (e) => {
    const el = e.target.closest("[data-kfile]");
    if (el) openKernel(el.dataset.kfile);
  });
  $("#kb-samples")?.addEventListener("click", (e) => {
    const el = e.target.closest("[data-ksample]");
    if (el) openSample(el.dataset.ksample, el.dataset.kpkg);
  });
  $("#btn-kb-save").addEventListener("click", () => saveKernel());
  $("#btn-kb-saveas").addEventListener("click", saveKernelAs);
  $("#btn-kb-compile").addEventListener("click", compileKernel);
  $("#btn-kb-check").addEventListener("click", checkKernel);
  $("#btn-kb-run").addEventListener("click", runKernel);
  $("#btn-kb-clear").addEventListener("click", () => { $("#kb-console").textContent = "（输出）"; });
  $("#kb-editor").addEventListener("input", () => { S.dirty = true; $("#kb-current").classList.add("dirty"); });
  document.addEventListener("keydown", (e) => {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "s") {
      e.preventDefault();
      if (S.tab === "kernels") saveKernel();
    }
  });

  // logs / settings
  $("#btn-refresh-logs").addEventListener("click", pollLogs);
  $("#btn-cfg-save").addEventListener("click", saveSettings);
  const bl = $("#btn-install-loom"), bm = $("#btn-install-llama");
  if (bl) bl.addEventListener("click", () => installEngine("loom"));
  if (bm) bm.addEventListener("click", () => installEngine("llama"));
  if ($("#btn-comp-check")) $("#btn-comp-check").addEventListener("click", async () => { await loadComponents(); toast("已刷新组件版本"); });
  if ($("#btn-comp-loom")) $("#btn-comp-loom").addEventListener("click", () => upgradeComponent("loom"));
  if ($("#btn-comp-llama")) $("#btn-comp-llama").addEventListener("click", () => upgradeComponent("llama"));
  $("#btn-cfg-shutdown").addEventListener("click", shutdownManager);
}

/* ------------------------------- Tab ------------------------------- */
function switchTab(name) {
  S.tab = name;
  $$("#tabs .tab").forEach((b) => b.classList.toggle("active", b.dataset.tab === name));
  $$(".tab-panel").forEach((p) => p.classList.toggle("active", p.id === "tab-" + name));
  if (name === "monitor") pollMetrics();
  if (name === "logs") pollLogs();
  if (name === "settings") loadConfig();
}

/* ------------------------------- 模型包 ------------------------------- */
function renderPackages() {
  const grid = $("#pkg-grid");
  const list = $("#model-list");
  if (!S.packages.length) {
    grid.innerHTML = "";
    $("#pkg-empty").classList.remove("hidden");
    list.innerHTML = '<div class="hint">未发现模型包</div>';
    S._pkgSig = "";
    return;
  }
  $("#pkg-empty").classList.add("hidden");
  const running = !!(S.serve && S.serve.phase === "running");
  const loadedKey = loadedPkgKey();
  const vramBudget = S.vramTotal ? S.vramTotal * 1024 ** 3 : 0;
  const ramBudget = S.memTotal ? S.memTotal * 1024 ** 3 : 0;
  // 引擎运行时用真实弹性池上限（/v1/status），否则用显存/内存估算
  const poolLimit = S.serve?.pool_limit_bytes || 0;
  const budget = poolLimit || (vramBudget && ramBudget ? Math.min(vramBudget, ramBudget) : (vramBudget || ramBudget));
  const budgetName = poolLimit ? "池上限 " + fmtBytes(poolLimit) : "显存/内存 " + fmtBytes(budget);

  const gridHtml = S.packages
    .map((p) => {
      const loaded = isPkgLoaded(p);
      const mem = p.memory_bytes || 0;
      const fits = !budget || !mem || mem <= budget;
      const feat = [];
      if (p.features?.thinking) feat.push("思考");
      if (p.features?.tools) feat.push("工具调用");
      if (p.features?.speculative) feat.push("投机:" + p.features.speculative);
      if (p.features?.image) feat.push("视觉");
      const gen = p.can_generate && p.has_weights && !p.has_program;
      const noWeights = !p.has_weights;
      const memLabel = mem
        ? (p.memory_source === "card"
            ? `官方评估 ${fmtBytes(mem)}（1M 上下文）`
            : `运行约 ${fmtBytes(mem)}（按 ${ctxLabel(p.memory_est_ctx || 32768)} 上下文估算）`)
        : "";
      const loadDisabled = false;
      return `
      <div class="pkg-card ${loaded ? "loaded" : ""}" data-path="${esc(p.path)}">
        <div class="pkg-head">
          <div class="pkg-name" title="${esc(p.id)}">${esc(p.name)}</div>
          ${loaded ? '<span class="pkg-badge on">运行中</span>' : ""}
        </div>
        <div class="pkg-rev">${esc(p.id)} ${p.rev ? `<span class="muted">rev ${esc(p.rev.slice(0, 8))}</span>` : '<span class="muted">本地导入</span>'}</div>
        <div class="pkg-size">
          <span class="k">${p.has_weights ? "权重" : "程序包"}</span>
          <span class="v">${esc(p.size_label)}</span>
          ${p.context ? `<span class="k">上下文</span><span class="v">${ctxLabel(p.context)}</span>` : ""}
        </div>
        <div class="pkg-status">
          <span class="st ${p.has_program ? "ok" : "bad"}">算子 ${p.has_program ? "✓" : "✗"}</span>
          <span class="st ok">配置 ✓</span>
          <span class="st ${noWeights ? "bad" : "ok"}">权重 ${noWeights ? "✗" : "✓"}</span>
          ${p.arch ? `<span class="st dim">${esc(p.arch)}</span>` : ""}
          ${p.quant ? `<span class="st dim">${esc(p.quant)}</span>` : ""}
        </div>
        ${memLabel ? `<div class="pkg-mem ${fits ? (mem > budget * 0.85 ? "warn" : "") : "warn"}" title="loom-serve 弹性池受系统内存上限约束">${memLabel}${fits ? (mem > budget * 0.85 ? " · 池余量偏小，长输出可能失败" : "") : " · 超出 " + budgetName}</div>` : ""}
        ${feat.length ? `<div class="pkg-feats">${feat.map((f) => `<span class="tag">${esc(f)}</span>`).join("")}</div>` : ""}
        <div class="pkg-actions">
          <button class="btn small ${loaded ? "danger" : "primary"}" data-act="${loaded ? "stop" : "load"}" data-path="${esc(p.path)}" >${loaded ? "卸载" : "加载"}</button>
          ${gen ? `<button class="btn small" data-act="generate" data-path="${esc(p.path)}">生成算子</button>` : ""}
          ${p.has_program ? `<button class="btn small ghost" data-act="sample">样例</button>` : ""}
          <button class="btn small ghost danger" data-act="del" data-path="${esc(p.path)}" title="删除该模型包目录">删除</button>
        </div>
      </div>`;
    })
    .join("");

  const listHtml = S.packages
    .map((p) => {
      const on = isPkgLoaded(p);
      const loadDisabled = false;
      return `
      <div class="model-row ${on ? "on" : ""}" data-path="${esc(p.path)}">
        <button class="mrow-main" data-act="focus" data-path="${esc(p.path)}" title="${esc(p.path)}">
          <span class="mrow-name">${esc(p.name)}</span>
          <span class="mrow-meta">${esc(p.size_label)}${p.context ? " · " + ctxLabel(p.context) : ""}${p.has_program ? "" : " · 缺算子"}</span>
        </button>
        <button class="btn mini ${on ? "danger" : "primary"}" data-act="${on ? "stop" : "load"}" data-path="${esc(p.path)}" >${on ? "卸载" : "加载"}</button>
        <button class="btn mini ghost" data-act="del" data-path="${esc(p.path)}" title="删除">删除</button>
      </div>`;
    })
    .join("");

  const sig = gridHtml + "\u0000" + listHtml;
  if (sig !== S._pkgSig) {
    S._pkgSig = sig;
    grid.innerHTML = gridHtml;
    list.innerHTML = listHtml;
  }
}

function onPkgGridClick(e) {
  const btn = e.target.closest("[data-act]");
  if (!btn) return;
  const path = btn.dataset.path;
  if (btn.dataset.act === "load") startServe(path);
  else if (btn.dataset.act === "stop") stopServe(btn.dataset.path);
  else if (btn.dataset.act === "sample") switchTab("kernels");
  else if (btn.dataset.act === "generate") generateFromPackage(path);
  else if (btn.dataset.act === "del") deletePackage(path);
}

function onPkgListClick(e) {
  const btn = e.target.closest("[data-act]");
  if (!btn) return;
  const act = btn.dataset.act;
  if (act === "load") startServe(btn.dataset.path);
  else if (act === "stop") stopServe(btn.dataset.path);
  else if (act === "focus") focusPackage(btn.dataset.path);
  else if (act === "del") deletePackage(btn.dataset.path);
}


async function confirmDialog(message, okLabel) {
  // 统一风格的确认框（替代原生 confirm）
  try {
    return await new Promise((resolve) => {
    const mask = document.createElement("div");
    mask.className = "modal-overlay show";
    mask.innerHTML = `
      <div class="modal" role="dialog" aria-modal="true" style="width:min(520px,92vw)">
        <div class="modal-head"><span class="modal-title">请确认</span></div>
        <div class="modal-body" style="white-space:pre-wrap;color:var(--text2);font-size:13px">${esc(message)}</div>
        <div class="modal-foot">
          <button class="btn ghost" data-r="0">取消</button>
          <button class="btn danger" data-r="1">${esc(okLabel || "确定")}</button>
        </div>
      </div>`;
    const close = (r) => { mask.remove(); resolve(r); };
    mask.addEventListener("click", (e) => {
      const b = e.target.closest("[data-r]");
      if (b) close(b.dataset.r === "1");
      else if (e.target === mask) close(false);
    });
    document.body.appendChild(mask);
    });
  } catch (e) {
    return confirm(message);
  }
}

async function deletePackage(path) {
  const pkg0 = (S.packages || []).find((p) => p.path === path) || {};
  const name = pkg0.name || (path || "").split(/[\\/]/).pop();
  const pkg = pkg0;
  const external = pkg.external === true;
  const msg = external
    ? `确定从列表移除「${name}」？\n目录：${path}\n\n该目录位于外部路径（不在 packages/ 下），只会移除配置信息，不会删除模型文件。`
    : `确定删除模型包「${name}」？\n目录：${path}\n（删除后无法恢复）`;
  if (!(await confirmDialog(msg, external ? "确定移除" : "确定删除"))) return;
  const r = await api("/api/models/delete", { method: "POST", body: JSON.stringify({ path }) });
  if (r.ok) {
    toast(r.removed_files === false ? "已从列表移除 " + name : "已删除 " + name);
    await refreshAll();
  }
  else toast("删除失败：" + (r.error || ""), false, 5000);
}

/* ------------------------------- 下载 / 多模型 ------------------------------- */
let _dlTimer = null;

async function openDownloadModal() {
  $("#dl-modal").classList.remove("hidden");
  try { const p = await api("/api/models/download/progress"); const d = (p.ok && p.data) || {}; if (d.active || d.error) watchDownload(); } catch (e) {}
  $("#dl-query").focus();
}
function closeDownloadModal() {
  $("#dl-modal").classList.add("hidden");
  if (_dlTimer) { clearInterval(_dlTimer); _dlTimer = null; }
}
async function searchRepos() {
  const q = $("#dl-query").value.trim();
  if (!q) return;
  const src = $("#dl-source").value;
  $("#dl-repos").innerHTML = '<div class="muted" style="padding:8px">搜索中…</div>';
  const r = await api(`/api/repos/search?repo=${encodeURIComponent(src)}&q=${encodeURIComponent(q)}`);
  const rows = (r.ok && r.data) || [];
  const note = r && r.note ? `<div class="muted" style="padding:6px 8px;font-size:12px">${esc(r.note)}</div>` : "";
  if (!rows.length) {
    const msg = (r && r.error) ? esc(r.error) : "没有结果（可检查网络/代理）";
    $("#dl-repos").innerHTML = note + `<div class="muted" style="padding:8px">${msg}</div>`;
    return;
  }
  $("#dl-repos").innerHTML = note + rows.map((x) => `
    <div class="dl-repo" data-id="${esc(x.id)}">
      <div class="dl-repo-name">${esc(x.name || x.id)}</div>
      <div class="dl-repo-meta">${esc(x.id)} · ↓${x.downloads ?? "-"} ♥${x.likes ?? "-"}</div>
    </div>`).join("");
  $$("#dl-repos .dl-repo").forEach((el) => el.onclick = () => listRepoFiles(el.dataset.id));
}
async function listRepoFiles(repo) {
  const src = $("#dl-source").value;
  $("#dl-files").innerHTML = '<div class="muted" style="padding:8px">读取文件列表…</div>';
  const r = await api(`/api/repos/files?repo=${encodeURIComponent(src)}&name=${encodeURIComponent(repo)}`);
  const rows = ((r.ok && r.data) || []).filter((x) => /\.gguf$/i.test(x.path || ""));
  if (!rows.length) { $("#dl-files").innerHTML = '<div class="muted" style="padding:8px">该仓库没有 .gguf 文件</div>'; return; }
  $("#dl-files").innerHTML = `
    <div class="dl-files-head"><b>${esc(repo)}</b><span class="muted">选择文件下载（下载完成后自动生成算子包）</span></div>
    ${rows.map((x) => `
      <div class="dl-file">
        <span class="dl-file-name">${esc(x.path)}</span>
        <span class="muted">${x.size ? (x.size / 1073741824).toFixed(1) + " GB" : ""}</span>
        <button class="btn small primary" data-file="${esc(x.path)}">下载</button>
      </div>`).join("")}`;
  $$("#dl-files .dl-file button").forEach((b) => b.onclick = () => startDownload(repo, b.dataset.file));
}
async function startDownload(repo, file) {
  const src = $("#dl-source").value;
  const r = await api("/api/models/download", { method: "POST", body: JSON.stringify({ source: src, repo, file }) });
  if (!r.ok) { toast("下载启动失败：" + (r.error || ""), false, 5000); return; }
  $("#dl-progress").classList.remove("hidden");
  toast("开始下载：" + file);
  watchDownload();
}

// 轮询下载进度；页面刷新后打开弹窗也会自动恢复显示正在进行的下载
function watchDownload() {
  if (_dlTimer) clearInterval(_dlTimer);
  $("#dl-progress").classList.remove("hidden");
  _dlTimer = setInterval(async () => {
    const p = await api("/api/models/download/progress");
    const d = (p.ok && p.data) || {};
    const pct = d.total ? Math.min(100, (d.got / d.total) * 100) : 0;
    $("#dl-bar").style.width = pct.toFixed(1) + "%";
    if (d.active) {
      const gb = (x) => (x / 1073741824).toFixed(2);
      const spd = d.speed ? `${d.speed >= 1048576 ? (d.speed / 1048576).toFixed(1) + " MB/s" : (d.speed / 1024).toFixed(0) + " KB/s"}` : "—";
      let eta = "";
      if (d.speed > 0 && d.total > d.got) {
        const sec = Math.round((d.total - d.got) / d.speed);
        eta = sec >= 60 ? ` · 剩余 ${Math.floor(sec / 60)} 分 ${sec % 60} 秒` : ` · 剩余 ${sec} 秒`;
      }
      const totalTxt = d.total ? `${gb(d.total)} GB` : "?";
      const name = (d.relpath || d.file || "").split(/[\\/]/).pop();
      $("#dl-text").textContent =
        `${name ? name + " · " : ""}${gb(d.got)} / ${totalTxt}（${pct.toFixed(1)}%）· ${spd}${eta}`
        + (d.pkg === "importing" ? " · 正在生成算子包…" : "");
    } else {
      clearInterval(_dlTimer); _dlTimer = null;
      if (d.error) { $("#dl-text").textContent = "失败：" + d.error; toast("下载失败：" + d.error, false, 6000); }
      else { $("#dl-text").textContent = "完成" + (d.pkg ? " → " + d.pkg : ""); toast("下载完成" + (d.pkg ? "：" + d.pkg : "")); await refreshAll(); }
    }
  }, 900);
}

function openMultiModal() {
  const rows = S.packages.map((p) => `
    <label class="multi-row">
      <input type="checkbox" value="${esc(p.path)}" ${isPkgLoaded(p) ? "checked" : ""} />
      <span class="mrow-name">${esc(p.name)}</span>
      <span class="muted">${esc(p.size_label)} · ${esc(p.arch || "")} ${p.quant || ""}</span>
    </label>`).join("");
  $("#multi-list").innerHTML = rows || '<div class="muted">没有模型包</div>';
  $("#multi-modal").classList.remove("hidden");
}
function closeMultiModal() { $("#multi-modal").classList.add("hidden"); }
async function startMulti() {
  const pkgs = $$("#multi-list input:checked").map((x) => x.value);
  if (!pkgs.length) { toast("至少勾选一个模型", false); return; }
  $("#multi-start").disabled = true;
  try {
    const r = await api("/api/serve/start", { method: "POST", body: JSON.stringify({ packages: pkgs }) });
    if (r.ok) { toast("已启动，加载 " + pkgs.length + " 个模型"); closeMultiModal(); await refreshAll(); }
    else toast("启动失败：" + (r.error || ""), false, 6000);
  } finally { $("#multi-start").disabled = false; }
}

function renderInfoBar() {
  $("#pk-version").textContent = S.version || "未知";
  $("#pk-device").textContent = S.devices.map((d) => d.uri).join("; ") || "-";
  const vram = S.vramTotal ? `${S.vramTotal} GB 显存` : "";
  const mem = S.memTotal ? `${S.memTotal} GB 内存` : "";
  $("#pk-budget").textContent = [vram, mem].filter(Boolean).join(" / ") || "-";
  $("#pk-phase").textContent = S.serve ? S.serve.phase : "未启动";
  $("#dashboard-link").href = `http://127.0.0.1:${S.serve?.port || 18080}/dashboard/`;
}

function renderServePill() {
  const pill = $("#conn-pill");
  const dot = $("#engine-phase-dot");
  const st = $("#engine-status");
  if (!S.serve || S.serve.phase === "stopped") {
    pill.textContent = "未加载模型";
    pill.className = "pill";
    dot.className = "dot";
    st.textContent = S.serve?.phase === "failed" ? "上次启动失败（查看日志）" : "未启动";
    st.title = S.serve?.log_tail || "";
    return;
  }
  if (S.serve.phase === "running") {
    pill.textContent = (S.serve.engine === "llama" ? "llama 运行中" : "引擎运行中");
    pill.className = "pill ok";
    dot.className = "dot ok";
  } else if (S.serve.phase === "starting") {
    pill.textContent = "启动中…";
    pill.className = "pill warn";
    dot.className = "dot warn";
  } else {
    pill.textContent = "启动失败";
    pill.className = "pill err";
    dot.className = "dot err";
  }
  const modelLabel = S.serve.pkg ? "已载模型" : (S.serve.models && S.serve.models.length ? "已接管" : "空引擎");
  st.textContent = `${S.serve.phase} · pid ${S.serve.pid || "-"} · ${modelLabel} · 端口 ${S.serve.port || "-"}`;
  st.title = S.serve.log_tail || "";
}

/* ------------------------------- Serve 控制 ------------------------------- */
async function startServe(packagePath) {
  showCrash("");
  if (packagePath && S.serve && S.serve.phase === "running") {
    const p = (S.packages || []).find((x) => x.path === packagePath);
    if (p && isPkgLoaded(p)) { toast("该模型正在运行"); switchTab("chat"); return; }
    if (!(await confirmDialog("加载新模型将停止当前运行的模型，继续？", "继续加载"))) return;
  }
  const device = $("#cl-device").value.trim() || undefined;
  $("#pk-phase").textContent = "启动中…";
  let r = await api("/api/serve/start", {
    method: "POST",
    body: JSON.stringify({ package: packagePath, device }),
  });
  // 内存/多模型守卫：服务端返回 can_force 时让用户确认后强制加载
  if (!r.ok && r.can_force && (await confirmDialog(r.error + "\n\n仍要强制加载？", "强制加载"))) {
    r = await api("/api/serve/start", {
      method: "POST",
      body: JSON.stringify({ package: packagePath, device, force: true }),
    });
  }
  if (!r.ok) {
    toast("加载失败：" + (r.error || "未知错误"), false, 8000);
    if (S.tab === "monitor") {
      showCrash("加载失败：" + (r.error || "未知错误"), r.log_tail);
    }
    await pollServe();
    return;
  }
  await pollServe();
  if (packagePath) switchTab("chat");
  setTimeout(pollServe, 1500);
  setTimeout(pollServe, 4000);
}

async function stopServe(pkgPath) {
  const models = (S.serve && S.serve.phase === "running" && S.serve.models) || [];
  let r;
  if (pkgPath && models.length > 1) {
    const mid = pkgPath.replace(/[\\/]+$/, "").split(/[\\/]/).pop();
    r = await api("/api/serve/unload", { method: "POST", body: JSON.stringify({ model: mid }) }).catch(() => null);
    if (r && r.ok) toast("已卸载模型 " + mid);
  }
  if (!r) {
    r = await api("/api/serve/stop", { method: "POST", body: "{}" }).catch(() => null);
    if (r && r.ok) toast("已卸载模型");
  }
  await pollServe();
  await api("/api/packages?force=1").catch(() => null);
  renderPackages();
}

async function pollServe() {
  try {
    const [serve, loom] = await Promise.all([api("/api/serve/status").catch(() => null), api("/api/loom/status").catch(() => null)]);
    if (serve?.ok) S.serve = serve.data;
    if (loom?.ok && loom.data?.data?.length) {
      const m = loom.data.data[0];
      if (m && (m.status === "ready" || m.phase === "ready" || m.state === "ready")) {
        S.loomModel = m;
      }
    }
    renderServePill();
    renderInfoBar();
    renderPackages();
    updateSendState();
    checkServeHealth();
  } catch (e) { /* ignore */ }
}

function showCrash(msg, detail, opts) {
  const b = $("#crash-banner");
  if (!msg) { b.classList.add("hidden"); b.textContent = ""; b.dataset.kind = ""; return; }
  b.classList.remove("hidden");
  b.dataset.kind = (opts && opts.kind) || "";
  b.innerHTML = `<strong>⚠ ${esc(msg)}</strong>${detail ? `<pre>${esc(detail)}</pre>` : ""}`;
  if (opts && opts.action) {
    const btn = document.createElement("button");
    btn.className = "btn danger small";
    btn.textContent = opts.action;
    btn.onclick = () => restartServe();
    b.appendChild(btn);
  }
}

/* 引擎健康检查：模型注册失败（常见于 GPU 驱动 DATA_LOSS）时给出可恢复提示 */
function checkServeHealth() {
  const b = $("#crash-banner");
  if (S.tab !== "monitor" && b && b.dataset.kind === "engine") return;
  if (S.serve?.phase !== "running") {
    if (b && b.dataset.kind === "engine") showCrash("");
    return;
  }
  const bad = (S.serve?.models || []).find(
    (m) => m.registration && m.registration !== "ready" && m.registration !== "preparing");
  if (bad && bad.error) {
    const msg = `模型 ${bad.id} 当前不可用（${bad.error.message || "错误码 " + bad.error.code}）`;
    if (S.tab === "monitor") showCrash(msg + "。通常是 GPU 驱动瞬时错误，重启引擎即可恢复。", "", { kind: "engine", action: "重启引擎" });
  } else if (b && b.dataset.kind === "engine") {
    showCrash("");
  }
}

async function restartServe() {
  if (!confirm("重启引擎？当前模型会先卸载再重新加载，约需 1 分钟。")) return;
  toast("正在重启引擎…", "info", 20000);
  const r = await api("/api/serve/restart", {
    method: "POST",
    body: JSON.stringify({ device: S.serve?.device || "rdna://0" }),
  }).catch(() => null);
  if (r && r.ok) toast("引擎已重启");
  else toast("重启失败：" + ((r && r.error) || "未知错误"), false, 8000);
  await pollServe();
  await loadMetrics();
}

/* ------------------------------- 对话 ------------------------------- */
function updateSendState() {
  const ready = S.serve?.phase === "running";
  $("#btn-send").disabled = !ready || S.chatBusy;
  const empty = $("#chat-empty");
  empty.classList.toggle("hidden", S.chat.messages.length > 0 || ready);
  const eH2 = empty.querySelector("h2"), eP = empty.querySelector("p");
  const adoptedModel = (S.serve?.models || [])[0];
  if (ready && adoptedModel) {
    if (eH2) eH2.textContent = "模型已就绪";
    const ctxn = adoptedModel.context_length ? ctxLabel(adoptedModel.context_length) : "";
    if (eP) eP.textContent = `${adoptedModel.id} 已在运行（${S.serve.adopted ? "接管" : "已加载"}）${ctxn ? "，上下文 " + ctxn : ""}。超出上下文的请求会被自动裁剪。`;
  } else {
    if (eH2) eH2.textContent = "从左侧加载模型，开始对话";
    if (eP) eP.textContent = "点击模型卡片上的「加载」按钮即可启动 loom-serve 并载入模型。支持流式输出与思考过程。";
  }
}

function bindParamInputs() {
  const temps = [
    ["temperature", (v) => (S.chat.temperature = parseFloat(v))],
    ["top_p", (v) => (S.chat.top_p = parseFloat(v))],
    ["max_tokens", (v) => (S.chat.max_tokens = parseInt(v || "-1", 10))],
    ["thinking", (v) => (S.chat.thinking = v === "on" ? true : v === "off" ? false : "auto")],
    ["reasoning_effort", (v) => (S.chat.reasoning_effort = v)],
  ];
  temps.forEach(([id, set]) => {
    const el = $("#p-" + id);
    if (!el) return;
    el.addEventListener("input", () => {
      set(el.value);
      syncParamUI();
    });
  });
}

function syncParamUI() {
  const set = (id, v) => { const el = $("#v-" + id); if (el) el.textContent = v; };
  const t = $("#p-temperature"); if (t) t.value = S.chat.temperature; set("temperature", S.chat.temperature);
  const tp = $("#p-top_p"); if (tp) tp.value = S.chat.top_p; set("top_p", S.chat.top_p);
  const mt = $("#p-max_tokens"); if (mt) mt.value = S.chat.max_tokens;
  const th = $("#p-think");
  if (th) th.value = S.chat.thinking === true ? "on" : S.chat.thinking === false ? "off" : "auto";
  const re = $("#p-reasoning_effort"); if (re) re.value = S.chat.reasoning_effort;
}

function resetParams() {
  S.chat.temperature = 0.7;
  S.chat.top_p = 0.95;
  S.chat.max_tokens = -1;
  S.chat.thinking = true;
  S.chat.reasoning_effort = "auto";
  syncParamUI();
}

function renderMessages() {
  const box = $("#messages");
  box.innerHTML = S.chat.messages
    .map((m, i) => {
      if (m.role === "user") {
        return `<div class="msg user"><div class="bubble">${esc(m.content)}</div></div>`;
      }
      if (m.role === "assistant") {
        const think = m.reasoning
          ? `<details class="think-box" ${m.open ? "open" : ""}><summary>🧠 思考过程</summary><pre>${esc(m.reasoning)}</pre></details>`
          : "";
        return `<div class="msg assistant" data-idx="${i}">${think}<div class="bubble">${m.content ? esc(m.content) : '<span class="typing">▍</span>'}</div></div>`;
      }
      return "";
    })
    .join("");
  box.querySelectorAll("details.think-box").forEach((d) => {
    d.addEventListener("toggle", () => {
      const idx = parseInt(d.closest(".msg").dataset.idx, 10);
      if (S.chat.messages[idx]) S.chat.messages[idx].open = d.open;
    });
  });
  const sc = $("#chat-scroll");
  sc.scrollTop = sc.scrollHeight;
}

let chatAbort = null;

async function sendMessage() {
  if (S.chatBusy) return;
  const input = $("#input");
  const text = input.value.trim();
  if (!text || S.serve?.phase !== "running") return;
  input.value = "";
  input.style.height = "";
  S.chat.messages.push({ role: "user", content: text });
  const assistant = { role: "assistant", content: "", reasoning: "", open: true };
  S.chat.messages.push(assistant);
  S.chatBusy = true;
  updateSendState();
  renderMessages();

  chatAbort = new AbortController();
  const payload = {
    messages: S.chat.messages
      .filter((m) => m.role === "user" || (m.role === "assistant" && m.content))
      .map((m) => ({ role: m.role, content: m.content })),
    temperature: S.chat.temperature,
    top_p: S.chat.top_p,
    max_tokens: S.chat.max_tokens,
    thinking: S.chat.thinking,
    stream: true,
  };
  if (S.chat.reasoning_effort !== "auto") payload.reasoning_effort = S.chat.reasoning_effort;

  let first = true;
  try {
    const resp = await fetch("/api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
      signal: chatAbort.signal,
    });
    if (!resp.ok || !resp.body) {
      const t = await resp.text().catch(() => "");
      throw new Error(t.slice(0, 2000) || "HTTP " + resp.status);
    }
    const reader = resp.body.getReader();
    const dec = new TextDecoder();
    let buf = "";
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      buf += dec.decode(value, { stream: true });
      let idx;
      while ((idx = buf.indexOf("\n\n")) >= 0) {
        const block = buf.slice(0, idx);
        buf = buf.slice(idx + 2);
        for (const line of block.split("\n")) {
          if (!line.startsWith("data:")) continue;
          const data = line.slice(5).trim();
          if (!data || data === "[DONE]") continue;
          let j;
          try { j = JSON.parse(data); } catch { continue; }
          const delta = j.choices?.[0]?.delta || {};
          if (delta.reasoning_content) assistant.reasoning += delta.reasoning_content;
          if (delta.content) assistant.content += delta.content;
          if (delta.tool_calls) assistant.tool_calls = delta.tool_calls;
          scheduleStreamRender();
          first = false;
        }
      }
    }
  } catch (e) {
    if (e.name !== "AbortError") {
      assistant.content += `\n\n[错误] ${e.message}`;
      renderMessages();
    }
  } finally {
    S.chatBusy = false;
    chatAbort = null;
    updateSendState();
    renderMessages();
  }
}

let _streamPending = false;
function scheduleStreamRender() {
  if (_streamPending) return;
  _streamPending = true;
  requestAnimationFrame(() => {
    _streamPending = false;
    updateStreamingMessage();
  });
}

function updateStreamingMessage() {
  const box = $("#messages");
  if (!box) return;
  const idx = S.chat.messages.length - 1;
  const m = S.chat.messages[idx];
  if (!m) return;
  const el = box.querySelector(`.msg[data-idx="${idx}"]`);
  if (!el) { renderMessages(); return; }
  let think = el.querySelector("details.think-box");
  if (m.reasoning) {
    if (!think) {
      think = document.createElement("details");
      think.className = "think-box";
      think.open = !!m.open;
      think.innerHTML = "<summary>🧠 思考过程</summary><pre></pre>";
      el.insertBefore(think, el.firstChild);
    }
    const pre = think.querySelector("pre");
    if (pre && pre.textContent !== m.reasoning) pre.textContent = m.reasoning;
  } else if (think) {
    think.remove();
  }
  const bubble = el.querySelector(".bubble");
  if (bubble) {
    const want = m.content ? esc(m.content) : '<span class="typing">▍</span>';
    if (bubble.innerHTML !== want) bubble.innerHTML = want;
  }
  const sc = $("#chat-scroll");
  if (sc && sc.scrollHeight - sc.scrollTop - sc.clientHeight < 200) sc.scrollTop = sc.scrollHeight;
}

function stopChat() {
  if (chatAbort) chatAbort.abort();
}

/* ------------------------------- 算子工作台 ------------------------------- */
async function loadKernels() {
  const [files, samples, tpls] = await Promise.all([
    api("/api/kernels").catch(() => ({})),
    api("/api/kernels/samples").catch(() => ({})),
    api("/api/kernels/templates").catch(() => ({})),
  ]);
  S.kernelFiles = files.data || [];
  S.kernelSamples = samples.data || [];
  S.kernelTemplates = tpls.data || [];
  renderKernelList();
  if (!S.curContent) {
    // 优先打开 compile 能直接通过的 kernel 模板（command 程序需 loomc 专用构建）
    const prefer = (S.kernelTemplates || []).find((t) => /row_scale|embedding/.test(t.path)) || (S.kernelTemplates || [])[0];
    const kernelPref = (S.kernelTemplates || []).find((t) => /row_scale/.test(t.path)) || prefer;
    if (kernelPref) openKernel(kernelPref.path);
  }
}

function renderKernelList() {
  const boxFiles = $("#kb-files");
  const boxSamples = $("#kb-samples");
  if (boxFiles) {
    const items = S.kernelFiles.filter((f) => f.kind !== "output" || f.path.endsWith(".hsaco"));
    boxFiles.innerHTML =
      items.map((f) => `<button class="kfile ${f.path === S.curFile ? "on" : ""}" data-kfile="${esc(f.path)}"><span>${esc(f.path)}</span><span class="muted">${fmtBytes(f.size)}</span></button>`).join("") ||
      '<div class="hint">工作区暂无文件</div>';
  }
  if (boxSamples) {
    boxSamples.innerHTML =
      S.kernelSamples
        .map((s) => `<button class="kfile sample" data-ksample="${esc(s.path)}" data-kpkg="${esc(s.pkg)}" title="${esc(s.path)}"><span>${esc(shortPath(s.path))}</span><span class="muted">${fmtBytes(s.size)}</span></button>`)
        .join("") || '<div class="hint">模型包内暂无 .loom 样例</div>';
  }
}

function shortPath(p) {
  const parts = String(p).replace(/\\/g, "/").split("/");
  return parts.slice(-2).join("/");
}

async function openKernel(rel) {
  if (S.dirty && !confirm("当前文件未保存，丢弃修改？")) return;
  const r = await api("/api/kernels/file?path=" + encodeURIComponent(rel));
  if (!r.ok) { alert(r.error || "读取失败"); return; }
  S.curFile = rel;
  S.curContent = r.content;
  S.dirty = false;
  $("#kb-editor").value = r.content;
  $("#kb-current").textContent = rel;
  $("#kb-current").classList.remove("dirty");
  renderKernelList();
}

async function openSample(path, pkg) {
  if (S.dirty && !confirm("当前文件未保存，丢弃修改？")) return;
  const r = await api("/api/kernels/copy_sample?path=" + encodeURIComponent(path));
  if (!r.ok) { alert(r.error || "样例读取失败"); return; }
  S.curFile = r.path;
  S.curContent = r.content;
  S.dirty = true;
  $("#kb-editor").value = r.content;
  $("#kb-current").textContent = r.path + "（来自样例）";
  $("#kb-current").classList.add("dirty");
  await loadKernels();
}

async function saveKernel() {
  if (!S.curFile) return;
  const content = $("#kb-editor").value;
  const r = await api("/api/kernels/save", { method: "POST", body: JSON.stringify({ path: S.curFile, content }) });
  if (!r.ok) { alert(r.error || "保存失败"); return; }
  S.curContent = content;
  S.dirty = false;
  $("#kb-current").classList.remove("dirty");
  await loadKernels();
}

async function saveKernelAs() {
  const name = prompt("保存为（工作区相对路径）", S.curFile || "templates/my_kernel.loom");
  if (!name) return;
  S.curFile = name.replace(/\\/g, "/");
  await saveKernel();
  $("#kb-current").textContent = S.curFile;
}

function appendConsole(text, clear = false) {
  const el = $("#kb-console");
  if (clear || el.textContent === "（输出）") el.textContent = "";
  el.textContent += text + "\n";
  el.scrollTop = el.scrollHeight;
}

async function compileKernel() {
  const path = S.curFile;
  if (!path) return;
  appendConsole(`\n===== compile ${path} @ ${nowTs()} =====`);
  const r = await api("/api/kernels/compile", {
    method: "POST",
    body: JSON.stringify({
      path,
      target: $("#kb-target").value,
      format: $("#kb-format").value,
    }),
  });
  let out = [r.stdout, r.stderr].filter(Boolean).join("\n");
  if (!r.ok && /command-program roots require/.test(out)) {
    out += "\n提示：该文件是 command 程序（含 command.def），不能用普通 kernel 编译；请打开 row_scale.loom 这类 kernel 模板，或点「检查」走 .loom-test 流程。";
  }
  appendConsole(out || "(无输出)");
  appendConsole(r.ok ? `✔ 产物 ${r.output}（${fmtBytes(r.output_size)}）` : `✘ 编译失败（exit ${r.returncode}）`);
  if (r.ok) loadKernels();
}

async function checkKernel() {
  const path = S.curFile;
  if (!path) return;
  appendConsole(`\n===== check ${path} @ ${nowTs()} =====`);
  const r = await api("/api/kernels/check", { method: "POST", body: JSON.stringify({ path }) });
  appendConsole([r.stdout, r.stderr].filter(Boolean).join("\n") || "(无输出)");
  appendConsole(r.ok ? "✔ 检查通过" : `✘ 检查失败（exit ${r.returncode}）`);
}

async function runKernel() {
  const path = S.curFile;
  if (!path) return;
  const lines = $("#kb-inputs").value.split("\n").map((l) => l.trim()).filter(Boolean);
  const inputs = lines.map((l) => {
    const i = l.indexOf(":");
    const kind = i > 0 ? l.slice(0, i).trim() : "value";
    const spec = i > 0 ? l.slice(i + 1).trim() : l.trim();
    return { kind, spec };
  });
  appendConsole(`\n===== run ${path} @ ${nowTs()} =====`);
  const r = await api("/api/kernels/run", {
    method: "POST",
    body: JSON.stringify({
      path,
      device: $("#kb-device").value || "rdna://0",
      root: $("#kb-root").value.trim(),
      workgroups: $("#kb-wg").value.trim(),
      inputs,
    }),
  });
  appendConsole([r.stdout, r.stderr].filter(Boolean).join("\n") || "(无输出)");
  appendConsole(r.ok ? "✔ 运行成功" : `✘ 运行失败（exit ${r.returncode}）`);
}

/* ------------------------------- GGUF 生成算子包 ------------------------------- */
async function loadGgufFiles() {
  const r = await api("/api/models/gguf-files").catch(() => null);
  S.ggufFiles = (r && r.data) || [];
  renderGgufFiles();
}

function renderGgufFiles() {
  const box = $("#gguf-files");
  if (!box) return;
  box.innerHTML =
    (S.ggufFiles || [])
      .map(
        (f) => `<button class="kfile ${f.main ? "main" : "aux"}" data-gguf="${esc(f.path)}" title="${esc(f.path)}">
          <span class="kfile-name">${esc(f.name)}</span>
          <span class="muted">${esc(f.size_label)}${f.main ? "" : " · 辅助"}</span>
        </button>`
      )
      .join("") || '<div class="hint">未发现本机 GGUF 文件</div>';
}

async function loadGenTemplates() {
  const r = await api("/api/models/templates").catch(() => null);
  S.genTemplates = (r && r.data) || [];
  renderGenTemplates();
}

function renderGenTemplates() {
  const sel = $("#gen-template");
  if (!sel) return;
  const cur = sel.value;
  sel.innerHTML =
    '<option value="">自动匹配同架构模板</option>' +
    (S.genTemplates || [])
      .map((t) => `<option value="${esc(t.path)}">${esc(t.name)} · ${esc(t.arch || "?")}${t.has_weights ? "" : " · 仅程序"}</option>`)
      .join("");
  if (cur) sel.value = cur;

  const box = $("#tpl-files");
  if (box) {
    box.innerHTML =
      (S.genTemplates || [])
        .map(
          (t) => `<button class="kfile" data-tpl="${esc(t.path)}" title="${esc(t.path)}">
            <span class="kfile-name">${esc(t.name)}</span>
            <span class="muted">${esc(t.arch || "?")}${t.has_weights ? "" : " · 仅程序"}</span>
          </button>`
        )
        .join("") || '<div class="hint">没有可用模板包</div>';
  }
}

function setGenPath(p) {
  $("#gen-path").value = p || "";
  $("#gen-info").classList.add("hidden");
  $("#gen-info").innerHTML = "";
  S.genChecked = null;
}

function genConsole(text, clear = false) {
  const el = $("#gen-console");
  if (!el) return;
  if (clear || el.textContent === "（等待操作）") el.textContent = "";
  el.textContent += text + "\n";
  el.scrollTop = el.scrollHeight;
}

async function checkGguf() {
  const path = $("#gen-path").value.trim();
  if (!path) { genConsole("请先选择或填写 GGUF 路径"); return; }
  genConsole(`\n===== inspect ${path} @ ${nowTs()} =====`);
  const r = await api("/api/models/inspect?path=" + encodeURIComponent(path)).catch((e) => ({ ok: false, error: e.message }));
  if (!r || !r.ok) {
    genConsole("✘ 检查失败：" + ((r && r.error) || "未知错误"));
    return;
  }
  S.genChecked = { path, tpl: r.template ? r.template.path : "" };
  const m = r.meta || {};
  const info = $("#gen-info");
  info.classList.remove("hidden");
  info.innerHTML = `
    <div class="gi-title">${esc(m.name || PathName(path))}</div>
    <div class="gi-grid">
      <span class="k">架构</span><span class="v">${esc(m.arch || "?")}</span>
      <span class="k">层数</span><span class="v">${esc(m.layers ?? "-")}</span>
      <span class="k">上下文</span><span class="v">${ctxLabel(m.context)}</span>
      <span class="k">量化</span><span class="v">${esc(m.quant || "?")}</span>
      <span class="k">专家</span><span class="v">${esc(m.experts || "-")} / 激活 ${esc(m.experts_used || "-")}</span>
      <span class="k">MTP</span><span class="v">${m.mtp ? "内置" : "无"}</span>
      <span class="k">模板</span><span class="v">${esc(r.template ? r.template.name : "未找到")}</span>
    </div>
    ${r.reason ? `<div class="gi-warn">${esc(r.reason)}</div>` : ""}
    <div class="gi-ok ${r.can_generate ? "yes" : "no"}">${r.can_generate ? "✔ 可直接生成算子包" : "✘ 当前无法生成"}</div>`;
  if (r.template) $("#gen-template").value = r.template.path;
  genConsole(
    r.can_generate
      ? `✔ 可生成：模板 ${r.template ? r.template.name : "-"}（${r.template ? r.template.arch : ""}）`
      : `✘ ${r.reason || "不可生成"}`
  );
  if (!r.can_generate && r.reason) genConsole("提示：可先用「仅导入」导入权重，或在模板下拉中手动指定同架构模板包。");
}

function PathName(p) {
  return String(p || "").replace(/\\/g, "/").split("/").pop();
}

async function generateFromForm() {
  const path = $("#gen-path").value.trim();
  if (!path) { genConsole("请先选择或填写 GGUF 路径"); return; }
  const template = $("#gen-template").value || undefined;
  const name = $("#gen-name").value.trim() || undefined;
  const force = !!($("#gen-force") && $("#gen-force").checked);
  // 来源是已有模型包（卡片上的「生成算子」）→ 带上包目录，服务端原地升级而不是新建卡片
  let pkg = S.genPackage || undefined;
  if (pkg && !String(path).toLowerCase().startsWith(String(pkg).toLowerCase())) pkg = undefined;
  genConsole(`\n===== generate ${PathName(path)} @ ${nowTs()} =====`);
  genConsole("正在生成（复制模板程序 → 改写 llm_config/model.json → 硬链接权重）…");
  const r = await api("/api/models/generate", {
    method: "POST",
    body: JSON.stringify({ path, template, name, package: pkg, force }),
  }).catch((e) => ({ ok: false, error: e.message }));
  if (r && Array.isArray(r.logs) && r.logs.length) {
    r.logs.forEach((line) => genConsole("· " + line));
  }
  if (!r || !r.ok) {
    genConsole("✘ 生成失败：" + ((r && r.error) || "未知错误"));
    if (r && r.can_force) genConsole("若确认要用这个权重，勾选上方「允许量化不匹配」后再点一次。");
    if (r && r.warnings) genConsole("警告：" + r.warnings.join("；"));
    return;
  }
  genConsole(`✔ 已生成：${r.dir}`);
  genConsole(`   层数 ${r.meta.layers} · 上下文 ${ctxLabel(r.meta.context)} · 模板 ${r.template ? r.template.name : "-"}`);
  const warns = r.warnings || [];
  if (warns.length) genConsole("警告：" + warns.join("；"));
  if (warns.length || /embed/i.test(r.meta.name || "") || /embed/i.test(r.meta.arch || "")) {
    genConsole("注意：这是用同架构模板复用生成的算子包；若服务类型（chat/embedding）或量化格式与模板不一致，加载时可能被引擎拒绝。");
    genConsole("包已出现在「模型包」页，可先尝试加载；失败时请看日志里的具体原因。");
  } else {
    genConsole("包已出现在「模型包」页，可直接加载。");
  }
  await refreshAll();
  switchTab("packages");
}

async function generateFromPackage(pkgPath) {
  const pkg = (S.packages || []).find((p) => p.path === pkgPath);
  const gguf = (pkg && pkg.gguf_path) || "";
  S.genPackage = pkgPath || null;
  switchTab("kernels");
  if (gguf) {
    $("#gen-path").value = gguf;
    await checkGguf();          // 自动检查并展示架构/模板，用户确认后再点「生成算子包」
  } else {
    genConsole("✘ 该模型包内找不到主 GGUF，无法生成算子包");
  }
}

async function importPath(path) {
  genConsole(`\n===== import ${path} @ ${nowTs()} =====`);
  const r = await api("/api/models/import", { method: "POST", body: JSON.stringify({ path }) }).catch((e) => ({ ok: false, error: e.message }));
  if (!r || !r.ok) { genConsole("✘ 导入失败：" + ((r && r.error) || "未知错误")); return; }
  genConsole("✔ 已导入：" + r.dir + "（可点击卡片上的「生成算子」补全算子程序）");
  await refreshAll();
}

/* 导入本地模型弹窗 */
function openImportModal() {
  closeImportModal();
  const ov = document.createElement("div");
  ov.id = "import-overlay";
  ov.className = "modal-overlay";
  ov.innerHTML = `
    <div class="modal">
      <div class="modal-head">导入本地 GGUF <button class="icon-btn" id="import-close">✕</button></div>
      <div class="model-desc" style="margin:6px 0 10px">输入任意本地 GGUF 路径，或从下方已检测文件中选择。导入只建立包目录并链接权重，不生成算子。</div>
      <input id="import-path" class="field wide" placeholder="C:\\path\\to\\model.gguf" />
      <div class="import-list">
        ${(S.ggufFiles || [])
          .filter((f) => f.main)
          .map((f) => `<button class="kfile" data-import="${esc(f.path)}"><span class="kfile-name">${esc(f.name)}</span><span class="muted">${esc(f.size_label)}</span></button>`)
          .join("") || '<div class="hint">未检测到主 GGUF 文件，可直接输入路径</div>'}
      </div>
      <div class="modal-actions">
        <button class="btn ghost" id="import-cancel">取消</button>
        <button class="btn primary" id="import-ok">导入</button>
      </div>
    </div>`;
  document.body.appendChild(ov);
  ov.addEventListener("click", (e) => { if (e.target === ov) closeImportModal(); });
  $("#import-close").onclick = closeImportModal;
  $("#import-cancel").onclick = closeImportModal;
  $("#import-ok").onclick = () => {
    const p = $("#import-path").value.trim();
    if (!p) return;
    closeImportModal();
    importPath(p);
  };
  ov.addEventListener("click", (e) => {
    const b = e.target.closest("[data-import]");
    if (b) $("#import-path").value = b.dataset.import;
  });
}

function closeImportModal() {
  const ov = $("#import-overlay");
  if (ov) ov.remove();
}

/* ------------------------------- GGUF 生成算子包 结束 ------------------------------- */
/* ------------------------------- 监控 ------------------------------- */
async function pollMetrics() {
  const [r, srv, dash] = await Promise.all([
    api("/api/metrics").catch(() => null),
    api("/api/serve/metrics").catch(() => null),
    api("/api/engine/dashboard").catch(() => null),
  ]);
  renderEnginePanel(dash ? (dash.data || (dash.ok ? dash : null)) : null);
  const sm = srv ? (srv.data || (srv.ok ? srv : null)) : null;
  if (sm) {
    S.tpsHistory = (S.tpsHistory || []).concat([Number(sm.output_tps) || 0]).slice(-40);
  }
  renderThroughput(sm);
  if (!r || !r.ok) {
    if (S.tab === "monitor") renderGauges({ cpu: "-", mem: "-", gpu: "-" });
    return;
  }
  const m = r.data || {};
  S.lastMetrics = m;
  renderGauges(m);
  renderMonitorCards(m);
  if (!S.apiInfo) loadApiInfo();
}

function renderThroughput(m) {
  const box = $("#throughput-body");
  if (!box) return;
  if (!m) {
    box.innerHTML = '<div class="model-desc">引擎未运行或暂无指标</div>';
    return;
  }
  const hist = S.tpsHistory || [];
  const max = Math.max(1, ...hist);
  const w = 240, h = 36;
  const n = Math.max(hist.length, 2);
  const pts = hist.length
    ? hist.map((v, i) => `${((i / (n - 1)) * w).toFixed(1)},${(h - 3 - (v / max) * (h - 8)).toFixed(1)}`).join(" ")
    : "";
  const kv = (k, v) => `<div class="kv"><span class="k">${k}</span><span class="v">${v}</span></div>`;
  box.innerHTML = `
    <div class="tp-top">
      <div class="tp-big"><span class="tp-num">${m.output_tps ?? 0}</span><span class="tp-unit">tok/s 输出</span></div>
      <div class="tp-big dim"><span class="tp-num">${m.input_tps ?? 0}</span><span class="tp-unit">tok/s 输入</span></div>
    </div>
    <svg class="tp-spark" viewBox="0 0 ${w} ${h}" preserveAspectRatio="none">
      ${pts ? `<polygon class="tp-area" points="0,${h} ${pts} ${w},${h}" fill="url(#tpGrad)" stroke="none"></polygon><polyline class="tp-line" points="${pts}" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linejoin="round" stroke-linecap="round"></polyline>` : ""}
      <defs><linearGradient id="tpGrad" x1="0" y1="0" x2="0" y2="1">
        <stop offset="0%" stop-color="currentColor" stop-opacity="0.28"></stop>
        <stop offset="100%" stop-color="currentColor" stop-opacity="0.02"></stop>
      </linearGradient></defs>
    </svg>
    ${kv("累计输出 tokens", (m.output_tokens || 0).toLocaleString())}
    ${kv("累计输入 tokens", (m.input_tokens || 0).toLocaleString())}
    ${kv("请求数", (m.requests || 0).toLocaleString() + (m.completed != null ? "（完成 " + m.completed + "）" : ""))}
    ${kv("平均延迟", m.avg_latency_s != null ? (m.avg_latency_s * 1000).toFixed(0) + " ms" : "-")}
    ${kv("活跃 / 排队", (m.active ?? 0) + " / " + (m.queued ?? 0))}`;
}

function renderGauges(m) {
  const num = (v) => (typeof v === "number" && Number.isFinite(v) ? v : null);
  const pct = (v) => (v == null ? null : Math.max(0, Math.min(100, Math.round(v))));
  const cpuPct = pct(num(m.cpu));
  const memPct = m.mem_total_mb && num(m.mem_avail_mb) != null ? pct(100 - (100 * m.mem_avail_mb) / m.mem_total_mb) : null;
  const vramTotal = num(m.vram_total_mb) || (S.vramTotal ? S.vramTotal * 1024 : 0);
  const vramUsed = num(m.vram_used_mb) != null ? m.vram_used_mb : ((num(m.gpu_dedicated_mb) || 0) + (num(m.gpu_shared_mb) || 0));
  const vramPct = vramTotal > 0 ? pct((100 * vramUsed) / vramTotal) : null;
  const npuText = (m.npu || "").trim();
  const gb = (mb) => (mb ? (mb / 1024).toFixed(1) + " GB" : "-");
  const gauge = (label, value, unit, sub, ringText) => {
    const p = value == null ? 0 : value;
    const dash = ((p / 100) * 301.6).toFixed(1);
    const rv = ringText != null ? ringText : (value == null ? "-" : value);
    return `<div class="gauge">
      <div class="ring">
        <svg viewBox="0 0 120 120" width="104" height="104">
          <circle class="ring-bg" cx="60" cy="60" r="48"></circle>
          <circle class="ring-val" cx="60" cy="60" r="48" style="stroke-dasharray:${dash} 301.6"></circle>
        </svg>
        <div class="ring-txt"><span class="rv">${rv}</span><span class="ru">${value == null ? "" : unit}</span></div>
      </div>
      <div class="gauge-label">${label}</div>
      <div class="gauge-sub">${esc(sub || "")}</div>
    </div>`;
  };
  $("#gauges").innerHTML = [
    gauge("CPU", cpuPct, "%", m.cpu != null ? m.cpu + "% 利用率" : "无数据"),
    gauge("内存", memPct, "%", (gb(m.mem_avail_mb) + " / " + gb(m.mem_total_mb))),
    gauge("显存", vramPct, "%", (gb(vramUsed) + " / " + (vramTotal ? (vramTotal / 1024).toFixed(0) + " GB" : "-"))),
    gauge("NPU", npuText ? null : null, "", npuText || "未检测到", npuText ? "AIE" : "—"),
  ].join("");
}

function fmtGB(bytes) { return (Number(bytes || 0) / 1024 ** 3).toFixed(1); }
function fmtTok(n) { return Number(n || 0).toLocaleString("zh-CN"); }

function renderEnginePanel(d) {
  const el = $("#engine-panel");
  if (!el) return;
  if (!d || !d.running) {
    el.innerHTML = '<div class="empty">引擎未启动' + (d && d.error ? "（" + esc(d.error) + "）" : "") + "</div>";
    return;
  }
  const t = d.throughput || {};
  const a = d.activity || {};
  const pool = (d.pools || [])[0] || {};
  const pct = pool.limit ? Math.min(100, Math.round((Number(pool.committed || 0) / Number(pool.limit)) * 100)) : 0;
  const rows = (d.models || []).map((m) => {
    const reg = m.registration || "?";
    const cls = reg === "ready" ? "ok" : (reg === "preparing" ? "warn" : "err");
    const ctx = m.context_length ? (m.context_length >= 1048576 ? "1M" : Math.round(m.context_length / 1024) + "K") : "-";
    return "<tr><td>" + esc(m.id) + '</td><td><span class="ep-reg ' + cls + '">' + esc(reg) + "</span></td><td>" +
      ctx + "</td><td>" + (m.max_output_tokens ? fmtTok(m.max_output_tokens) : "-") + "</td></tr>";
  }).join("");
  const devs = (d.devices || []).map((v) => esc(v.name) + "（" + esc(v.driver) + " / " + esc(v.backend) + "）").join("；");
  el.innerHTML =
    '<div class="ep-grid">' +
      '<div class="ep-tile"><div class="ep-k">输出吞吐</div><div class="ep-v">' + (t.output_tps || 0) +
        '<span>tok/s</span></div><div class="ep-s">输入 ' + (t.input_tps || 0) + " tok/s · " +
        (t.requests_per_s || 0) + ' 请求/s</div></div>' +
      '<div class="ep-tile"><div class="ep-k">请求与队列</div><div class="ep-v">' + (a.active || 0) +
        '<span>/ ' + (a.queued || 0) + '</span></div><div class="ep-s">活跃 / 排队 · 完成 ' + fmtTok(a.completed) +
        " · 平均 " + (t.avg_latency_s != null ? Number(t.avg_latency_s).toFixed(1) + "s" : "-") + "</div></div>" +
      '<div class="ep-tile"><div class="ep-k">弹性内存池</div><div class="ep-v">' + fmtGB(pool.committed) +
        '<span>/ ' + fmtGB(pool.limit) + ' GB</span></div>' +
        '<div class="ep-bar"><i style="width:' + pct + '%"></i></div>' +
        '<div class="ep-s">缓存 ' + fmtGB(pool.cached) + " · 峰值 " + fmtGB(pool.peak) + " GB</div></div>" +
    "</div>" +
    '<table class="ep-table"><thead><tr><th>模型</th><th>状态</th><th>上下文</th><th>输出上限（引擎）</th></tr></thead><tbody>' +
      (rows || '<tr><td colspan="4" class="ep-empty">未注册模型</td></tr>') + "</tbody></table>" +
    '<div class="ep-foot">设备：' + (devs || "-") + " · 工作线程 " + (d.worker_count || "-") +
      " · 连接上限 " + (d.connection_capacity || "-") + "</div>";
}

function renderMonitorCards(m) {
  const gb = (mb) => (mb ? (mb / 1024).toFixed(1) + " GB" : "-");
  const vramTotal = m.vram_total_mb ? gb(m.vram_total_mb) : (S.vramTotal ? S.vramTotal + " GB" : "-");
  const vramUsed = gb(m.vram_used_mb || ((m.gpu_dedicated_mb || 0) + (m.gpu_shared_mb || 0)) || null);
  const npu = (m.npu || "").trim() || "未检测到";
  const pool = m.pool_limit_gb ? m.pool_limit_gb + " GB（系统内存）" : "-";
  const err = S.serve && S.serve.error;
  $("#server-card").innerHTML = `
    <div class="card-title">loom-serve <span class="tag">${esc(S.serve?.phase || "未启动")}</span></div>
    <div class="kv"><span class="k">端口</span><span class="v">${esc(String(S.serve?.port || "-"))}</span></div>
    <div class="kv"><span class="k">PID</span><span class="v">${esc(String(S.serve?.pid || "-"))}</span></div>
    <div class="kv"><span class="k">运行时长</span><span class="v">${S.serve?.started_at ? fmtUptime(Date.now() / 1000 - S.serve.started_at) : "-"}</span></div>
    <div class="kv"><span class="k">版本</span><span class="v">${esc(S.version || "-")}</span></div>
    ${(() => { const ins = (S.serve && S.serve.instances) || []; if (!ins.length) return '<div class="kv"><span class="k">实例</span><span class="v">无</span></div>';
      const txt = ins.map((x) => `pid ${x.pid}${x.main ? "（主）" : "（外部 " + (x.listen || "?") + "）"}`).join("，");
      const bad = ins.filter((x) => !x.main).length;
      return `<div class="kv"><span class="k">实例</span><span class="v" ${bad ? 'style="color:var(--danger)"' : ""}>${esc(ins.length + " 个：" + txt)}</span></div>`; })()}
    ${err ? `<div class="kv"><span class="k">错误</span><span class="v" style="color:var(--danger)">${esc(String(err).slice(0, 120))}</span></div>` : ""}`;
  $("#device-card").innerHTML = `
    <div class="card-title">设备 <span class="tag">GPU</span></div>
    ${(S.devices || []).map((d) => `<div class="kv"><span class="k">${esc(d.uri)}</span><span class="v">${esc(d.desc)}</span></div>`).join("") || '<div class="model-desc">未检测到设备</div>'}
    <div class="kv"><span class="k">显存池上限</span><span class="v">${pool}</span></div>`;
  $("#hardware-card").innerHTML = `
    <div class="card-title">主机</div>
    <div class="kv"><span class="k">内存</span><span class="v">${gb(m.mem_avail_mb)} / ${gb(m.mem_total_mb)}</span></div>
    <div class="kv"><span class="k">显存（专用）</span><span class="v">${gb(m.gpu_dedicated_mb)}</span></div>
    <div class="kv"><span class="k">显存（共享）</span><span class="v">${gb(m.gpu_shared_mb)}</span></div>
    <div class="kv"><span class="k">显存合计</span><span class="v">${vramUsed} / ${vramTotal}</span></div>
    <div class="kv"><span class="k">NPU</span><span class="v">${esc(npu)}</span></div>
    <div class="kv"><span class="k">采样时间</span><span class="v">${nowTs()}</span></div>`;
  renderApiInfo();
}

/* ------------------------------- 日志 ------------------------------- */
async function pollLogs() {
  const r = await api("/api/serve/log?n=400").catch(() => null);
  const view = $("#log-view");
  if (!r || !r.ok) return;
  view.textContent = r.data || (S.serve?.running
    ? "（已接管的 loom-serve 实例没有日志文件；由管理器启动的实例会在此显示实时输出）"
    : "（暂无日志）");
  if ($("#log-autoscroll").checked) view.scrollTop = view.scrollHeight;
}

/* ------------------------------- 设置 ------------------------------- */
async function saveSettings() {
  const dirs = $("#cfg-pkg-dirs").value.split(/\r?\n/).map((s) => s.trim()).filter(Boolean);
  const payload = {
    loom_dir: $("#cfg-loom-dir").value.trim(),
    manager_port: parseInt($("#cfg-manager-port").value || "8788", 10),
    serve_port: parseInt($("#cfg-serve-port").value || "18080", 10),
    device: $("#cfg-device").value.trim(),
    package_dirs: dirs,
    repo: $("#cfg-repo") ? $("#cfg-repo").value : "hf",
    ms_token: $("#cfg-ms-token") ? $("#cfg-ms-token").value.trim() : "",
    generated_dir: $("#cfg-gen-dir") ? $("#cfg-gen-dir").value.trim() : "",
    gen_context: $("#cfg-gen-ctx") ? parseInt($("#cfg-gen-ctx").value, 10) : 32768,
    serve: { memory_bytes_gb: $("#cfg-memory") ? parseInt($("#cfg-memory").value || "0", 10) : 0 },
    chat: { max_tokens_cap: $("#cfg-mtcap") ? parseInt($("#cfg-mtcap").value.trim() || "0", 10) : 32768 },
    default_engine: $("#cfg-engine") ? $("#cfg-engine").value : "loom",
    serve: { stability_mode: !!($("#cfg-stability") || {}).checked },
    speculative: !!($("#cfg-spec") || {}).checked,
    llama_server: $("#cfg-llama") ? $("#cfg-llama").value.trim() : "",
    download_dir: $("#cfg-download-dir") ? $("#cfg-download-dir").value.trim() : "",
  };
  const r = await api("/api/config", { method: "POST", body: JSON.stringify(payload) });
  if (!r.ok) { alert("保存失败"); return; }
  alert("已保存（引擎端口等修改在下次启动生效）");
  await refreshAll();
}

async function shutdownManager() {
  if (!confirm("确定退出 Loom 管理台？")) return;
  await api("/api/manager/shutdown", { method: "POST", body: "{}" }).catch(() => null);
  setTimeout(() => { document.body.innerHTML = '<div style="display:grid;place-items:center;height:100vh;color:#93a897;font-family:Segoe UI,sans-serif">管理器已退出，可关闭此窗口。</div>'; }, 400);
}

/* ------------------------------- 启动 ------------------------------- */
window.addEventListener("DOMContentLoaded", init);
