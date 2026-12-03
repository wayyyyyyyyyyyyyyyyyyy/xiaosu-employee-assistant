// 管理后台总控：运营统计、知识库管理、日志筛选/Trace 瀑布图与多模型设置

import { apiFetch, createNode, el, openDrawer, openSourceDrawer, showToast } from "./api.js";
import { initChat } from "./chat.js";

const STATUS_BADGE = {
  indexed: ["已索引", "ok"],
  pending: ["解析中", "warn"],
  failed: ["解析失败", "bad"],
};

async function refreshStats() {
  const st = await (await apiFetch("/admin/stats")).json();
  el("st-docs").textContent = `${st.indexed_docs} / ${st.doc_count} 篇`;
  el("st-chunks").textContent = `共 ${st.chunk_count} 段可检索原文`;
  el("st-turns").textContent = `${st.total_turns} / 今日 ${st.today_turns}`;
  const rate = st.total_turns ? Math.round((st.tool_turns / st.total_turns) * 100) : 0;
  el("st-tools").textContent = `工具触发率 ${rate}%`;
  el("st-unanswered").textContent = `${st.unanswered_turns} 条`;
  el("st-tokens").textContent = `${st.total_tokens} tok`;
  el("st-cost").textContent = `估算累计 ￥${Number(st.total_cost_cny || 0).toFixed(4)}`;

  for (const ch of ["feishu", "dingtalk"]) {
    const info = (st.im || {})[ch] || { connected: false, detail: "未配置" };
    const pill = el(`pill-${ch}`);
    const label = ch === "feishu" ? "飞书" : "钉钉";
    pill.textContent = `${label}：${info.connected ? "在线" : "离线"}`;
    pill.className = info.connected ? "pill on" : "pill off";
    pill.title = info.detail || "";
  }
}

async function loadDocs() {
  const docs = await (await apiFetch("/admin/docs")).json();
  const box = el("doc-list");
  box.replaceChildren();
  if (!docs.length) {
    box.append(createNode("div", "知识库暂无文档，请上传第一份文件。", "panel muted"));
    return;
  }
  for (const d of docs) {
    const row = createNode("div", undefined, "doc-row");
    const ext = (d.filename.split(".").pop() || "FILE").toUpperCase();
    const main = createNode("div", undefined, "doc-main");
    const title = createNode("div", d.filename, "doc-title");
    title.onclick = () => {
      if (d.status === "indexed") openSourceDrawer(d.id, 0, d.filename);
    };
    const sub = createNode("div", d.error || `${d.chunk_count} 个可引用段落 · SHA256:${d.sha256.slice(0, 8)}`, "muted small");
    main.append(title, sub);

    const [stText, stCls] = STATUS_BADGE[d.status] || [d.status, "warn"];
    const chip = createNode("span", stText, `chip ${stCls}`);
    const delBtn = createNode("button", "删除", "btn small-btn ghost");
    delBtn.onclick = async () => {
      if (!confirm(`确认删除文档「${d.filename}」？删除后将立即停止参与问答。`)) return;
      try {
        await apiFetch(`/admin/docs/${d.id}`, { method: "DELETE" });
        showToast(`已删除 ${d.filename}`);
        await Promise.all([loadDocs(), refreshStats()]);
      } catch (err) {
        showToast(err.message, true);
      }
    };
    row.append(createNode("span", ext, "ext-tag"), main, chip, delBtn);
    box.append(row);
  }
}

async function uploadFiles(fileList) {
  if (!fileList || !fileList.length) return;
  const msgs = [];
  for (const file of fileList) {
    const form = new FormData();
    form.append("file", file);
    try {
      const res = await (await apiFetch("/admin/docs", { method: "POST", body: form })).json();
      if (res.unchanged) msgs.push(`${file.name}（内容无变化，跳过重建）`);
      else if (res.status === "failed") msgs.push(`${file.name}（解析失败：${res.error}）`);
      else msgs.push(`${file.name}（已索引 ${res.chunk_count} 段）`);
    } catch (err) {
      msgs.push(`${file.name}（失败：${err.message}）`);
    }
  }
  showToast(msgs.join("；"));
  await Promise.all([loadDocs(), refreshStats()]);
}

function showTraceDrawer(logItem) {
  const wrap = createNode("div");
  wrap.append(
    createNode("p", `提问：${logItem.question}`, "log-q"),
    createNode("p", `模型：${logItem.model} ｜ 状态：${logItem.status} ｜ 耗时：${Math.round(logItem.latency_ms || 0)}ms`, "muted small")
  );
  const trace = logItem.trace || {};
  const spans = trace.spans || [];
  if (!spans.length) {
    wrap.append(createNode("p", "该条记录无详细 Span 数据。", "muted"));
  } else {
    for (const s of spans) {
      const row = createNode("div", undefined, "span-row");
      row.append(
        createNode("span", `[${s.kind}] ${s.name}`),
        createNode("span", `${s.duration_ms} ms (${s.status})`, "muted")
      );
      wrap.append(row);
    }
  }
  openDrawer(`链路追踪 · #${logItem.n}`, wrap);
}

async function loadLogs() {
  const params = new URLSearchParams();
  for (const [k, id] of [["channel", "flt-channel"], ["status", "flt-status"], ["tool", "flt-tool"], ["query", "flt-query"]]) {
    const v = el(id).value.trim();
    if (v) params.set(k, v);
  }
  const rows = await (await apiFetch("/admin/logs?" + params.toString())).json();
  const box = el("log-list");
  box.replaceChildren();
  if (!rows.length) {
    box.append(createNode("div", "当前筛选条件下暂无对话记录。", "panel muted"));
    return;
  }
  for (const item of rows) {
    const r = item.result || {};
    const row = createNode("article", undefined, "log-row");
    const head = createNode("div", undefined, "log-head");
    head.append(
      createNode("span", `${item.stamp} · ${item.channel} · 用户 ${item.actor}`),
      createNode("span", `状态:${item.status} ｜ 工具:${(r.tools || []).join(" → ") || "无"} ｜ Tokens:${r.tokens ?? "-"} ｜ 耗时:${Math.round(item.latency_ms || 0)}ms`)
    );
    const traceBtn = createNode("button", "查看链路 Trace", "btn small-btn ghost");
    traceBtn.onclick = () => showTraceDrawer(item);
    row.append(head, createNode("div", item.question, "log-q"), createNode("div", r.text || "", "log-a"), traceBtn);
    box.append(row);
  }
}

async function loadSettings() {
  const s = await (await apiFetch("/admin/settings")).json();
  el("chat-model-badge").textContent = s.model;
  el("model-select").replaceChildren(
    ...s.models.map((m) => {
      const opt = createNode("option", `${m.label}${m.configured ? "" : " [未配 Key]"}`);
      opt.value = m.id;
      opt.selected = m.id === s.model;
      return opt;
    })
  );
  el("model-hint").textContent = `当前激活模型：${s.model} ｜ 故障自动降级：${s.enable_fallback ? "已开启" : "已关闭"}`;

  const detailBox = el("im-status-detail");
  detailBox.replaceChildren();
  for (const [ch, info] of Object.entries(s.im || {})) {
    const row = createNode("div", undefined, "im-detail-item");
    row.append(
      createNode("strong", ch === "feishu" ? "飞书（WebSocket 长连接）" : "钉钉（Stream 长连接）"),
      createNode("span", info.detail, info.connected ? "chip ok" : "chip warn")
    );
    detailBox.append(row);
  }
}

async function switchTab(tabName) {
  document.querySelectorAll(".tab").forEach((b) => b.classList.toggle("sel", b.dataset.tab === tabName));
  document.querySelectorAll(".view").forEach((v) => { v.hidden = v.id !== `tab-${tabName}`; });
  if (tabName === "docs") await loadDocs();
  if (tabName === "logs") await loadLogs();
  if (tabName === "settings") await loadSettings();
}

function bindEvents() {
  document.querySelectorAll(".tab").forEach((b) => {
    b.onclick = () => switchTab(b.dataset.tab).catch((e) => showToast(e.message, true));
  });
  el("drawer-close").onclick = () => { el("drawer").hidden = true; };

  el("doc-upload").onchange = async (e) => {
    await uploadFiles(e.target.files);
    e.target.value = "";
  };
  const dz = el("drop-zone");
  dz.ondragover = (e) => { e.preventDefault(); dz.classList.add("drag"); };
  dz.ondragleave = () => dz.classList.remove("drag");
  dz.ondrop = async (e) => {
    e.preventDefault();
    dz.classList.remove("drag");
    await uploadFiles(e.dataTransfer.files);
  };

  el("st-unanswered").parentElement.onclick = () => {
    el("flt-status").value = "unanswered";
    switchTab("logs").catch((e) => showToast(e.message, true));
  };
  el("btn-only-unanswered").onclick = () => {
    el("flt-status").value = "unanswered";
    loadLogs().catch((e) => showToast(e.message, true));
  };
  el("btn-refresh-logs").onclick = () => loadLogs().catch((e) => showToast(e.message, true));
  for (const id of ["flt-channel", "flt-status", "flt-tool", "flt-query"]) {
    el(id).onchange = () => loadLogs().catch((e) => showToast(e.message, true));
  }

  el("btn-save-model").onclick = async () => {
    try {
      await apiFetch("/admin/settings", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ model: el("model-select").value }),
      });
      await loadSettings();
      showToast("默认模型已切换");
    } catch (err) {
      showToast(err.message, true);
    }
  };

  el("btn-test-model").onclick = async () => {
    const box = el("model-test-result");
    box.hidden = false;
    box.textContent = "正在探测模型接口连通性…";
    try {
      const res = await (await apiFetch("/admin/settings/test", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ model: el("model-select").value }),
      })).json();
      box.textContent = `✅ 连接成功（${res.model}）：${res.reply || "OK"}`;
    } catch (err) {
      box.textContent = `❌ 测试失败：${err.message}`;
    }
  };
}

async function boot() {
  bindEvents();
  initChat(refreshStats);
  await Promise.all([refreshStats(), loadDocs(), loadSettings()]);
}

boot().catch((e) => showToast(e.message, true));
