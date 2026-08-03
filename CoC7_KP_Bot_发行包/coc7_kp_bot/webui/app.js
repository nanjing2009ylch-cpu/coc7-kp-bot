"use strict";

const $ = (id) => document.getElementById(id);

const dom = {
  connectionChip: $("connection-chip"),
  setupProgress: $("setup-progress"),
  builtinModuleBtn: $("builtin-module-btn"),
  mainAiEnabled: $("main-ai-enabled"),
  mainAiEndpoint: $("main-ai-endpoint"),
  mainAiModel: $("main-ai-model"),
  mainAiKey: $("main-ai-key"),
  rememberAi: $("remember-ai"),
  mainSaveAiBtn: $("main-save-ai-btn"),
  moduleFile: $("module-file"),
  moduleImportBtn: $("module-import-btn"),
  moduleLintSampleBtn: $("module-lint-sample-btn"),
  plotFile: $("plot-file"),
  plotMergeMode: $("plot-merge-mode"),
  plotImportBtn: $("plot-import-btn"),
  playerId: $("player-id"),
  cardFile: $("card-file"),
  cardImportBtn: $("card-import-btn"),
  createPlayerBtn: $("create-player-btn"),
  rulekbFile: $("rulekb-file"),
  rulekbImportBtn: $("rulekb-import-btn"),
  actionPlayerId: $("action-player-id"),
  actionSkill: $("action-skill"),
  actionText: $("action-text"),
  actionSendBtn: $("action-send-btn"),
  gmNodeId: $("gm-node-id"),
  gmNodeBtn: $("gm-node-btn"),
  gmFlagName: $("gm-flag-name"),
  gmFlagToggle: $("gm-flag-toggle"),
  gmFlagBtn: $("gm-flag-btn"),
  gmDoomValue: $("gm-doom-value"),
  gmDoomBtn: $("gm-doom-btn"),
  gmDoomRow: $("gm-doom-row"),
  quickDoom: $("quick-doom"),
  sessionPath: $("session-path"),
  saveBtn: $("save-btn"),
  loadBtn: $("load-btn"),
  reportExportBtn: $("report-export-btn"),
  commandInput: $("command-input"),
  commandSendBtn: $("command-send-btn"),
  metricModule: $("metric-module"),
  metricNode: $("metric-node"),
  metricDayTurn: $("metric-day-turn"),
  metricDoom: $("metric-doom"),
  metricDoomCard: $("metric-doom-card"),
  metricHint: $("metric-hint"),
  playersView: $("players-view"),
  npcsView: $("npcs-view"),
  cluesView: $("clues-view"),
  flagsView: $("flags-view"),
  transcriptView: $("transcript-view"),
  logView: $("log-view"),
  monitorView: $("monitor-view"),
};

const state = {
  snapshot: null,
  defaults: {},
  samples: { modules: [], cards: [] },
  logTail: [],
  monitorTail: [],
  runtime: {},
  aiFormDirty: false,
};

async function api(path, options = {}) {
  const opts = {
    ...options,
    headers: {
      "Content-Type": "application/json",
      ...(options.headers || {}),
    },
  };

  const resp = await fetch(path, opts);
  const data = await resp.json();
  if (!resp.ok) {
    throw new Error(data.error || `HTTP ${resp.status}`);
  }
  return data;
}

function setConnection(text, kind = "info") {
  dom.connectionChip.textContent = text;
  if (kind === "ok") {
    dom.connectionChip.style.borderColor = "#2ec4b6";
  } else if (kind === "error") {
    dom.connectionChip.style.borderColor = "#ef476f";
  } else {
    dom.connectionChip.style.borderColor = "#26435a";
  }
}

function renderSnapshot() {
  const snap = state.snapshot;
  if (!snap || !snap.ready) {
    dom.setupProgress.textContent = "第 1 步：先保存 AI 配置，再加载模组和角色。";
    dom.metricModule.textContent = "未加载";
    dom.metricNode.textContent = "-";
    dom.metricDayTurn.textContent = "0 / 0";
    dom.metricDoom.textContent = "0 / 0";
    dom.metricDoomCard.hidden = true;
    dom.gmDoomRow.hidden = true;
    dom.quickDoom.hidden = true;
    dom.metricHint.textContent = "-";
    dom.playersView.innerHTML = '<div class="empty">暂无玩家</div>';
    dom.npcsView.innerHTML = '<div class="empty">暂无NPC</div>';
    dom.cluesView.innerHTML = '<div class="empty">暂无线索</div>';
    dom.flagsView.innerHTML = '<div class="empty">暂无Flags</div>';
    return;
  }

  dom.metricModule.textContent = `${snap.module_title} (${snap.module_id})`;
  dom.metricNode.textContent = `${snap.current_node_id} @ ${snap.current_location_id}`;
  dom.metricDayTurn.textContent = `${snap.day_count} / ${snap.turn}`;
  const doomEnabled = Boolean(snap.doom_enabled);
  dom.metricDoomCard.hidden = !doomEnabled;
  dom.gmDoomRow.hidden = !doomEnabled;
  dom.quickDoom.hidden = !doomEnabled;
  if (doomEnabled) dom.metricDoom.textContent = `${snap.doom_clock} / ${snap.doom_max}`;
  dom.metricHint.textContent = snap.hint_enabled ? "开启" : "关闭";

  renderPlayers(snap.players || {});
  renderNpcs(snap.npcs || {});
  renderSimpleList(dom.cluesView, snap.discovered_clues || [], "暂无线索");
  renderSimpleList(dom.flagsView, snap.flags || [], "暂无Flags");

  if (state.defaults.session_path && !dom.sessionPath.value.trim()) {
    dom.sessionPath.value = state.defaults.session_path;
  }
  const playerCount = Object.keys(snap.players || {}).length;
  dom.setupProgress.textContent = playerCount
    ? `已就绪：${snap.module_title} · ${playerCount} 个角色。现在可以直接写自然语言行动。`
    : `模组已就绪：${snap.module_title}。第 3 步创建或导入角色。`;
}

function renderPlayers(players) {
  const ids = Object.keys(players);
  if (ids.length === 0) {
    dom.playersView.innerHTML = '<div class="empty">暂无玩家</div>';
    dom.actionPlayerId.innerHTML = '<option value="">请先绑定角色</option>';
    dom.actionSkill.innerHTML = '<option value="">不进行检定</option>';
    return;
  }

  const html = ids
    .map((pid) => {
      const p = players[pid];
      const st = p.status || {};
      const skills = p.skills || {};
      const coreSkills = ["侦查", "聆听", "说服", "图书馆使用"]
        .map((k) => `${k}:${skills[k] ?? "-"}`)
        .join(" · ");
      return `
      <div class="list-item">
        <div class="head">
          <span class="name">${escapeHtml(p.investigator_name || pid)}</span>
          <span class="meta">${escapeHtml(pid)}</span>
        </div>
        <div class="meta">HP:${st.hp} SAN:${st.san} MP:${st.mp} LUCK:${st.luck}</div>
        <div class="meta">${escapeHtml(coreSkills)}</div>
      </div>`;
    })
    .join("");
  dom.playersView.innerHTML = html;

  const selectedPlayer = dom.actionPlayerId.value;
  dom.actionPlayerId.innerHTML = ids
    .map((pid) => `<option value="${escapeHtml(pid)}">${escapeHtml(players[pid].investigator_name || pid)} · ${escapeHtml(pid)}</option>`)
    .join("");
  dom.actionPlayerId.value = ids.includes(selectedPlayer) ? selectedPlayer : ids[0];
  const selected = players[dom.actionPlayerId.value] || {};
  const selectedSkill = dom.actionSkill.value;
  const skills = Object.keys(selected.skills || {}).sort();
  dom.actionSkill.innerHTML = '<option value="">不进行检定</option>' + skills
    .map((skill) => `<option value="${escapeHtml(skill)}">${escapeHtml(skill)} (${selected.skills[skill]})</option>`)
    .join("");
  if (skills.includes(selectedSkill)) dom.actionSkill.value = selectedSkill;
}

function renderNpcs(npcs) {
  const ids = Object.keys(npcs);
  if (ids.length === 0) {
    dom.npcsView.innerHTML = '<div class="empty">暂无NPC</div>';
    return;
  }
  const html = ids
    .map((nid) => {
      const n = npcs[nid];
      return `
      <div class="list-item">
        <div class="head">
          <span class="name">${escapeHtml(n.name || nid)}</span>
          <span class="meta">${escapeHtml(nid)}</span>
        </div>
        <div class="meta">HP:${n.hit_points} · ${escapeHtml(n.location_id)} · ${escapeHtml(n.status)}</div>
      </div>`;
    })
    .join("");
  dom.npcsView.innerHTML = html;
}

function renderSimpleList(el, items, emptyText) {
  if (!items || items.length === 0) {
    el.innerHTML = `<div class="empty">${emptyText}</div>`;
    return;
  }
  el.innerHTML = items.map((x) => `<div class="list-item"><span class="meta">${escapeHtml(String(x))}</span></div>`).join("");
}

function renderLog() {
  const logs = state.logTail || [];
  if (logs.length === 0) {
    dom.logView.innerHTML = '<div class="empty">暂无记录</div>';
    return;
  }
  const html = logs
    .slice()
    .reverse()
    .map((entry) => {
      const time = new Date(entry.ts * 1000).toLocaleTimeString();
      return `
      <div class="log-entry">
        <div class="title">[${escapeHtml(entry.kind)}] ${escapeHtml(entry.title)} <span class="meta">${time}</span></div>
        <div class="content">${escapeHtml(entry.content)}</div>
      </div>`;
    })
    .join("");
  dom.logView.innerHTML = html;
}

function renderMonitor() {
  const events = state.monitorTail || [];
  if (events.length === 0) {
    dom.monitorView.innerHTML = '<div class="empty">等待 QQ 或控制台行动...</div>';
    return;
  }

  const html = events
    .slice()
    .reverse()
    .map((event) => {
      const time = new Date((event.ts || 0) * 1000).toLocaleTimeString();
      const trace = event.telemetry || {};
      const progress = trace.progress || {};
      const check = trace.check || {};
      const stateInfo = event.state || {};
      const summary = [
        `来源: ${event.source || "qq_bridge"} · 群: ${event.stream_id || "-"} · 用户: ${event.user_id || "-"}`,
        `输入: ${event.command || "-"}`,
        check.skill ? `检定: ${check.skill} / ${check.roll ?? "-"} / ${check.success ? "成功" : "失败"}` : "检定: 未触发",
        progress.summary ? `推进: ${progress.summary}` : "推进: 指令或会话事件",
        stateInfo.ready !== false ? `状态: 节点 ${stateInfo.current_node_id || "-"} · 地点 ${stateInfo.current_location_id || "-"} · 回合 ${stateInfo.turn || "-"}` : "状态: 引擎未就绪",
        trace.rules ? `规则命中:\n${trace.rules}` : "",
      ].filter(Boolean).join("\n");
      return `<div class="monitor-entry"><div class="title">[${escapeHtml(event.source || "runtime")}] ${escapeHtml(time)}</div><pre>${escapeHtml(summary)}</pre></div>`;
    })
    .join("");
  dom.monitorView.innerHTML = html;
}

function setTranscript(text) {
  dom.transcriptView.textContent = text || "无输出";
}

async function refreshAll() {
  try {
    const [payload, config] = await Promise.all([
      api("/api/state", { method: "GET", headers: {} }),
      api("/api/config", { method: "GET", headers: {} }),
    ]);
    state.snapshot = payload.state;
    state.logTail = payload.log_tail || [];
    state.monitorTail = payload.monitor_tail || [];
    state.samples = payload.samples || state.samples;
    state.defaults = payload.defaults || {};
    state.runtime = config.runtime || {};
    fillMainAiConfig();
    renderSnapshot();
    renderLog();
    renderMonitor();
    setConnection("已连接 WebUI", "ok");
  } catch (err) {
    setConnection(`连接失败: ${err.message}`, "error");
  }
}

function fillMainAiConfig() {
  if (state.aiFormDirty) return;
  const runtime = state.runtime || {};
  if (document.activeElement !== dom.mainAiEndpoint) dom.mainAiEndpoint.value = runtime.ai_endpoint || dom.mainAiEndpoint.value;
  if (document.activeElement !== dom.mainAiModel) dom.mainAiModel.value = runtime.ai_model || dom.mainAiModel.value;
  dom.mainAiEnabled.checked = Boolean(runtime.ai_enabled);
}

async function saveMainAiConfig() {
  try {
    const payload = await api("/api/config", {
      method: "POST",
      body: JSON.stringify({
        ai_enabled: dom.mainAiEnabled.checked,
        ai_endpoint: dom.mainAiEndpoint.value.trim(),
        ai_model: dom.mainAiModel.value.trim(),
        ai_api_key: dom.mainAiKey.value.trim(),
        remember_ai_config: dom.rememberAi.checked,
      }),
    });
    if (!payload.ok) throw new Error(payload.error || "配置未保存");
    state.aiFormDirty = false;
    dom.mainAiKey.value = "";
    setTranscript("AI KP 配置已保存。API Key 不会显示在页面上。");
    await refreshAll();
  } catch (err) {
    setTranscript(`AI 配置失败: ${err.message}`);
  }
}

async function loadBuiltinModule() {
  try {
    const payload = await api("/api/builtin/module", {
      method: "POST",
      body: JSON.stringify({ module_name: "mad_art" }),
    });
    if (!payload.ok) throw new Error(payload.error || "模组加载失败");
    setTranscript(payload.response || "《疯狂的艺术》已加载。");
    state.snapshot = payload.state || state.snapshot;
    await refreshAll();
  } catch (err) {
    setTranscript(`模组加载失败: ${err.message}`);
  }
}

async function executeCommand(command) {
  try {
    const payload = await api("/api/command", {
      method: "POST",
      body: JSON.stringify({ command }),
    });
    setTranscript(payload.response || "");
    state.snapshot = payload.state || state.snapshot;
    await refreshAll();
  } catch (err) {
    setTranscript(`执行失败: ${err.message}`);
  }
}

async function uploadModule() {
  const file = dom.moduleFile.files[0];
  if (!file) {
    setTranscript("请先选择模组 JSON 文件。");
    return;
  }
  const content = await file.text();
  try {
    const payload = await api("/api/module/import", {
      method: "POST",
      body: JSON.stringify({ filename: file.name, content }),
    });
    const quality = payload.quality ? `质量门禁: ${payload.quality.ok ? "通过" : "阻断"}\n` : "";
    setTranscript(`${quality}${payload.lint || payload.error || ""}\n${payload.load || ""}`);
    state.snapshot = payload.state || state.snapshot;
    await refreshAll();
  } catch (err) {
    setTranscript(`模组导入失败: ${err.message}`);
  }
}

async function uploadPlot() {
  const file = dom.plotFile.files[0];
  if (!file) {
    setTranscript("请先选择情节包 JSON 文件。");
    return;
  }

  const content = await file.text();
  try {
    const payload = await api("/api/plot/import", {
      method: "POST",
      body: JSON.stringify({
        filename: file.name,
        content,
        merge_mode: dom.plotMergeMode.value,
      }),
    });
    const quality = payload.quality ? `质量门禁: ${payload.quality.ok ? "通过" : "阻断"}\n` : "";
    setTranscript(`${quality}${payload.response || payload.error || ""}`);
    state.snapshot = payload.state || state.snapshot;
    await refreshAll();
  } catch (err) {
    setTranscript(`情节导入失败: ${err.message}`);
  }
}

async function uploadCard() {
  const playerId = dom.playerId.value.trim();
  const file = dom.cardFile.files[0];
  if (!playerId) {
    setTranscript("请输入玩家ID。");
    return;
  }
  if (!file) {
    setTranscript("请先选择角色卡 JSON 文件。");
    return;
  }

  const content = await file.text();
  try {
    const payload = await api("/api/card/import", {
      method: "POST",
      body: JSON.stringify({ player_id: playerId, filename: file.name, content }),
    });
    setTranscript(payload.response || "");
    state.snapshot = payload.state || state.snapshot;
    dom.actionPlayerId.value = playerId;
    await refreshAll();
  } catch (err) {
    setTranscript(`角色卡导入失败: ${err.message}`);
  }
}

async function uploadRuleKb() {
  const file = dom.rulekbFile.files[0];
  if (!file) {
    setTranscript("请先选择规则知识库 JSON 文件。");
    return;
  }
  const content = await file.text();
  try {
    const payload = await api("/api/rulekb/import", {
      method: "POST",
      body: JSON.stringify({ filename: file.name, content }),
    });
    setTranscript(payload.response || "");
    state.snapshot = payload.state || state.snapshot;
    await refreshAll();
  } catch (err) {
    setTranscript(`规则库导入失败: ${err.message}`);
  }
}

function escapeHtml(s) {
  return s
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

function bindEvents() {
  [dom.mainAiEndpoint, dom.mainAiModel, dom.mainAiKey].forEach((input) => {
    input.addEventListener("input", () => { state.aiFormDirty = true; });
  });
  dom.mainAiEnabled.addEventListener("change", () => { state.aiFormDirty = true; });
  dom.rememberAi.addEventListener("change", () => { state.aiFormDirty = true; });
  dom.mainSaveAiBtn.addEventListener("click", saveMainAiConfig);
  dom.builtinModuleBtn.addEventListener("click", loadBuiltinModule);
  dom.moduleImportBtn.addEventListener("click", uploadModule);
  dom.plotImportBtn.addEventListener("click", uploadPlot);
  dom.cardImportBtn.addEventListener("click", uploadCard);
  dom.rulekbImportBtn.addEventListener("click", uploadRuleKb);

  dom.moduleLintSampleBtn.addEventListener("click", () => {
    const sample = (state.samples.modules || [])[0];
    if (!sample) {
      setTranscript("没有可用示例模组。");
      return;
    }
    executeCommand(`/module lint ${sample}`);
  });

  dom.createPlayerBtn.addEventListener("click", () => {
    const id = dom.playerId.value.trim();
    const name = $("investigator-name").value.trim();
    if (!id) {
      setTranscript("请输入玩家ID。");
      return;
    }
    if (!name) {
      setTranscript("请输入角色姓名。");
      return;
    }
    api("/api/player/create", {
      method: "POST",
      body: JSON.stringify({ player_id: id, investigator_name: name }),
    }).then(async (payload) => {
      if (!payload.ok) throw new Error(payload.error || "角色创建失败");
      setTranscript(payload.response || "角色已创建并绑定。");
      state.snapshot = payload.state || state.snapshot;
      dom.actionPlayerId.value = id;
      await refreshAll();
    }).catch((err) => setTranscript(`角色创建失败: ${err.message}`));
  });

  dom.actionSendBtn.addEventListener("click", () => {
    const pid = dom.actionPlayerId.value.trim();
    const text = dom.actionText.value.trim();
    if (!pid || !text) {
      setTranscript("行动提交需要 player_id 和行动文本。");
      return;
    }
    api("/api/action", {
      method: "POST",
      body: JSON.stringify({ player_id: pid, action_text: text, skill: dom.actionSkill.value }),
    }).then(async (payload) => {
      if (!payload.ok) throw new Error(payload.error || "行动提交失败");
      setTranscript(payload.response || "");
      state.snapshot = payload.state || state.snapshot;
      dom.actionText.value = "";
      await refreshAll();
    }).catch((err) => setTranscript(`行动提交失败: ${err.message}`));
  });

  dom.actionPlayerId.addEventListener("change", () => renderPlayers(state.snapshot?.players || {}));

  dom.commandSendBtn.addEventListener("click", () => {
    const cmd = dom.commandInput.value.trim();
    if (!cmd) {
      setTranscript("请输入命令。");
      return;
    }
    executeCommand(cmd);
  });

  dom.gmNodeBtn.addEventListener("click", () => {
    const nodeId = dom.gmNodeId.value.trim();
    if (!nodeId) {
      setTranscript("请输入 node_id。");
      return;
    }
    executeCommand(`/gm node ${nodeId}`);
  });

  dom.gmFlagBtn.addEventListener("click", () => {
    const flag = dom.gmFlagName.value.trim();
    if (!flag) {
      setTranscript("请输入 flag。");
      return;
    }
    executeCommand(`/gm flag ${flag} ${dom.gmFlagToggle.value}`);
  });

  dom.gmDoomBtn.addEventListener("click", () => {
    const v = String(dom.gmDoomValue.value).trim();
    if (!v) {
      setTranscript("请输入 doom 值。");
      return;
    }
    executeCommand(`/gm doom ${v}`);
  });

  dom.saveBtn.addEventListener("click", () => {
    const path = dom.sessionPath.value.trim();
    if (!path) {
      setTranscript("请输入会话路径。");
      return;
    }
    executeCommand(`/save ${path}`);
  });

  dom.loadBtn.addEventListener("click", () => {
    const path = dom.sessionPath.value.trim();
    if (!path) {
      setTranscript("请输入会话路径。");
      return;
    }
    executeCommand(`/load ${path}`);
  });

  dom.reportExportBtn.addEventListener("click", () => {
    const path = state.defaults.report_path;
    if (!path) {
      setTranscript("没有可用的战报输出路径。");
      return;
    }
    executeCommand(`/report json ${path}`);
  });

  document.querySelectorAll(".quick-cmd").forEach((btn) => {
    btn.addEventListener("click", () => {
      const cmd = btn.dataset.cmd || "";
      executeCommand(cmd);
    });
  });
}

bindEvents();
refreshAll();
setInterval(refreshAll, 5000);
