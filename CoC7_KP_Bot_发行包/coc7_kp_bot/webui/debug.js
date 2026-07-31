"use strict";

const $ = (id) => document.getElementById(id);
const dom = {
  chip: $("debug-connection-chip"), diagnose: $("diagnose-btn"), diagnosticList: $("diagnostic-list"),
  hint: $("hint-enabled"), failForward: $("fail-forward-enabled"), saveSession: $("save-session-config-btn"), sessionStatus: $("session-config-status"),
  aiEnabled: $("ai-enabled"), aiEndpoint: $("ai-endpoint"), aiModel: $("ai-model"), aiKey: $("ai-api-key"), aiKeyState: $("ai-key-state"), saveAi: $("save-ai-config-btn"),
  quality: $("quality-btn"), qualityMetrics: $("quality-metrics"), qualityNotices: $("quality-notices"),
  player: $("debug-player-id"), action: $("debug-action"), actionButton: $("debug-action-btn"), snapshot: $("state-snapshot-btn"),
  log: $("debug-log-view"), logFilter: $("log-filter"), output: $("debug-output"), copy: $("copy-output-btn"),
  engine: $("health-engine"), engineDetail: $("health-engine-detail"), module: $("health-module"), moduleDetail: $("health-module-detail"), rulebook: $("health-rulebook"), narrator: $("health-narrator"), narratorDetail: $("health-narrator-detail"),
};

const state = { snapshot: null, runtime: null, logs: [], diagnostics: null };

async function api(path, options = {}) {
  const response = await fetch(path, { ...options, headers: { "Content-Type": "application/json", ...(options.headers || {}) } });
  const payload = await response.json();
  if (!response.ok || payload.ok === false) throw new Error(payload.error || `HTTP ${response.status}`);
  return payload;
}

function setChip(text, kind = "info") {
  dom.chip.textContent = text;
  dom.chip.dataset.kind = kind;
}

function output(value) {
  dom.output.textContent = typeof value === "string" ? value : JSON.stringify(value, null, 2);
}

function updateSummary() {
  const snap = state.snapshot || {};
  const runtime = state.runtime || {};
  const ready = Boolean(snap.ready);
  dom.engine.textContent = ready ? "就绪" : "未就绪";
  dom.engine.dataset.state = ready ? "ok" : "warn";
  dom.engineDetail.textContent = ready ? `第 ${snap.day_count} 天 / 回合 ${snap.turn}` : "请先加载模组";
  dom.module.textContent = ready ? (snap.module_title || "已加载") : "-";
  dom.moduleDetail.textContent = ready ? `${snap.current_node_id} @ ${snap.current_location_id}` : "无活动会话";
  dom.rulebook.textContent = String(runtime.rule_chunks || snap.rule_chunks || 0);
  dom.narrator.textContent = runtime.ai_enabled ? "AI" : "本地";
  dom.narratorDetail.textContent = runtime.ai_enabled ? (runtime.ai_model || "兼容接口") : "规则叙事";
  if (ready && Object.keys(snap.players || {}).length && !dom.player.value.trim()) dom.player.value = Object.keys(snap.players)[0];
}

function fillConfig() {
  const runtime = state.runtime || {};
  dom.hint.checked = Boolean(runtime.hint_enabled);
  dom.failForward.checked = Boolean(runtime.fail_forward_enabled);
  dom.aiEnabled.checked = Boolean(runtime.ai_enabled);
  dom.aiEndpoint.value = runtime.ai_endpoint || "";
  dom.aiModel.value = runtime.ai_model || "";
  dom.aiKey.value = "";
  dom.aiKeyState.textContent = runtime.ai_key_configured ? "密钥已在当前进程配置" : "未配置密钥";
  dom.sessionStatus.textContent = runtime.engine_ready ? "可修改" : "等待模组";
}

function renderDiagnostics() {
  const checks = state.diagnostics?.checks || [];
  if (!checks.length) { dom.diagnosticList.innerHTML = '<div class="empty">尚未运行诊断</div>'; return; }
  dom.diagnosticList.innerHTML = checks.map((check) => `<div class="diagnostic-row ${escapeHtml(check.status)}"><span class="check-dot"></span><div><strong>${escapeHtml(check.name)}</strong><small>${escapeHtml(check.detail)}</small></div><span class="check-status">${escapeHtml(check.status)}</span></div>`).join("");
}

function renderQuality() {
  const quality = state.diagnostics?.checks?.find((check) => check.quality)?.quality;
  if (!quality) { dom.qualityMetrics.innerHTML = '<div class="empty">加载模组后可检测</div>'; dom.qualityNotices.innerHTML = ""; return; }
  const metrics = quality.metrics || {};
  dom.qualityMetrics.innerHTML = Object.entries(metrics).filter(([key]) => key !== "terminal_nodes").map(([key, value]) => `<div><span>${escapeHtml(key.replaceAll("_", " "))}</span><strong>${escapeHtml(String(value))}</strong></div>`).join("");
  const notices = [...(quality.errors || []).map((text) => ({ type: "error", text })), ...(quality.warnings || []).map((text) => ({ type: "warn", text }))];
  dom.qualityNotices.innerHTML = notices.length ? notices.map((notice) => `<div class="notice ${notice.type}">${escapeHtml(notice.text)}</div>`).join("") : '<div class="notice ok">质量门禁通过</div>';
}

function renderLogs() {
  const filter = dom.logFilter.value;
  const rows = state.logs.filter((entry) => filter === "all" || entry.kind === filter || (filter === "upload" && entry.kind.startsWith("upload")));
  if (!rows.length) { dom.log.innerHTML = '<div class="empty">暂无匹配记录</div>'; return; }
  dom.log.innerHTML = rows.slice().reverse().map((entry) => {
    const latency = Number.isFinite(Number(entry.latency_ms)) ? ` · ${entry.latency_ms} ms` : "";
    return `<div class="log-entry"><div class="title">${escapeHtml(entry.kind)} · ${escapeHtml(entry.title)}<span class="meta">${new Date(entry.ts * 1000).toLocaleTimeString()}${escapeHtml(latency)}</span></div><div class="content">${escapeHtml(entry.content)}</div></div>`;
  }).join("");
}

async function refresh() {
  try {
    const [statePayload, configPayload] = await Promise.all([api("/api/state", { method: "GET", headers: {} }), api("/api/config", { method: "GET", headers: {} })]);
    state.snapshot = statePayload.state;
    state.logs = statePayload.log_tail || [];
    state.runtime = configPayload.runtime;
    updateSummary(); fillConfig(); renderLogs(); setChip("本地服务已连接", "ok");
  } catch (error) { setChip(`连接失败: ${error.message}`, "error"); }
}

async function diagnose() {
  try {
    dom.diagnose.disabled = true; dom.diagnose.textContent = "诊断中";
    const payload = await api("/api/debug/diagnose", { method: "POST", body: "{}" });
    state.diagnostics = payload; state.snapshot = payload.state; state.runtime = payload.runtime;
    renderDiagnostics(); renderQuality(); updateSummary(); fillConfig(); output(payload); await refresh();
  } catch (error) { output(`诊断失败: ${error.message}`); } finally { dom.diagnose.disabled = false; dom.diagnose.textContent = "运行诊断"; }
}

async function saveSessionConfig() {
  try {
    const payload = await api("/api/config", { method: "POST", body: JSON.stringify({ hint_enabled: dom.hint.checked, fail_forward_enabled: dom.failForward.checked }) });
    state.runtime = payload.runtime; state.snapshot = payload.state; fillConfig(); updateSummary(); output(payload); await refresh();
  } catch (error) { output(`会话策略更新失败: ${error.message}`); }
}

async function saveAiConfig() {
  try {
    const payload = await api("/api/config", { method: "POST", body: JSON.stringify({ ai_enabled: dom.aiEnabled.checked, ai_endpoint: dom.aiEndpoint.value.trim(), ai_model: dom.aiModel.value.trim(), ai_api_key: dom.aiKey.value.trim() }) });
    state.runtime = payload.runtime; state.snapshot = payload.state; fillConfig(); updateSummary(); output(payload); await refresh();
  } catch (error) { output(`AI KP 配置失败: ${error.message}`); }
}

async function executeAction() {
  const player = dom.player.value.trim(); const action = dom.action.value.trim();
  if (!player || !action) { output("请填写角色 ID 和行动文本。"); return; }
  try {
    const payload = await api("/api/command", { method: "POST", body: JSON.stringify({ command: `/action ${player} ${action}` }) });
    state.snapshot = payload.state; output(payload.response); updateSummary(); await refresh();
  } catch (error) { output(`行动执行失败: ${error.message}`); }
}

async function snapshot() {
  try { const payload = await api("/api/state", { method: "GET", headers: {} }); state.snapshot = payload.state; output(payload.state); updateSummary(); } catch (error) { output(`读取快照失败: ${error.message}`); }
}

function escapeHtml(value) { return String(value).replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;").replaceAll('"', "&quot;"); }

dom.diagnose.addEventListener("click", diagnose);
dom.saveSession.addEventListener("click", saveSessionConfig);
dom.saveAi.addEventListener("click", saveAiConfig);
dom.quality.addEventListener("click", diagnose);
dom.actionButton.addEventListener("click", executeAction);
dom.snapshot.addEventListener("click", snapshot);
dom.logFilter.addEventListener("change", renderLogs);
dom.copy.addEventListener("click", async () => { try { await navigator.clipboard.writeText(dom.output.textContent); dom.copy.textContent = "已复制"; setTimeout(() => { dom.copy.textContent = "复制"; }, 1200); } catch { output("浏览器未授予剪贴板权限。"); } });

refresh();
setInterval(refresh, 5000);
