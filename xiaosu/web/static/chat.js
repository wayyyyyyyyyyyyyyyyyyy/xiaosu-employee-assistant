// 对话调试页逻辑：流式 NDJSON、工具进展提示、预设测试题与原文抽屉

import { apiFetch, createNode, el, openSourceDrawer, renderSafeMarkdown, showToast } from "./api.js";

const PRESETS = [
  "员工每年有几天年假？",
  "报销发票需要什么材料？",
  "张三今天来上班了吗？",
  "员工 001 是哪个部门的？",
  "他上周来上班几天？",
  "上周一共有多少订单？",
  "现在几点？",
  "我们公司 CEO 的家庭住址是？",
];

let sessionId = "";
let streaming = false;

function newSession() {
  sessionId = crypto.randomUUID();
  el("chat-session-id").textContent = `会话 ${sessionId.slice(0, 8)}`;
  const thread = el("chat-thread");
  thread.replaceChildren(
    createNode("div", "你好！我是公司内部助手小苏。可以直接点击上方示例问题，或输入多轮追问测试。", "msg bot")
  );
}

function appendUserMessage(text) {
  const thread = el("chat-thread");
  thread.append(createNode("div", text, "msg user"));
  thread.scrollTop = thread.scrollHeight;
}

function renderCitations(citations, container) {
  container.replaceChildren();
  if (!citations || !citations.length) return;
  for (const [idx, c] of citations.entries()) {
    const btn = createNode("button", `[${idx + 1}] ${c.title} · ${c.location || "段落"}`, "cite-btn");
    btn.type = "button";
    btn.onclick = () => openSourceDrawer(c.doc_id, c.chunk_id, c.title);
    container.append(btn);
  }
}

async function sendQuestion(text) {
  if (streaming || !text.trim()) return;
  streaming = true;
  el("chat-send").disabled = true;
  el("btn-new-session").disabled = true;
  showToast("");

  appendUserMessage(text);
  const thread = el("chat-thread");
  const botMsg = createNode("div", undefined, "msg bot");
  const statusLine = createNode("div", "正在思考与检索…", "msg-status");
  const bodyEl = createNode("div", undefined, "msg-body");
  const citeEl = createNode("div", undefined, "msg-cites");
  const metaEl = createNode("div", "", "msg-meta");
  botMsg.append(statusLine, bodyEl, citeEl, metaEl);
  thread.append(botMsg);
  thread.scrollTop = thread.scrollHeight;

  let fullText = "";
  let buffer = "";
  try {
    const resp = await apiFetch("/admin/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        channel: "web",
        user_id: "admin-debugger",
        chat_id: sessionId,
        event_id: crypto.randomUUID(),
        text,
      }),
    });
    const reader = resp.body.pipeThrough(new TextDecoderStream()).getReader();
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += value;
      const lines = buffer.split("\n");
      buffer = lines.pop() || "";
      for (const line of lines) {
        if (!line.trim()) continue;
        const ev = JSON.parse(line);
        if (ev.status) {
          statusLine.textContent = `正在调用工具：${ev.status}…`;
        }
        if (ev.delta) {
          statusLine.hidden = true;
          fullText += ev.delta;
          bodyEl.innerHTML = renderSafeMarkdown(fullText);
          thread.scrollTop = thread.scrollHeight;
        }
        if (ev.final) {
          statusLine.hidden = true;
          const fin = ev.final;
          bodyEl.innerHTML = renderSafeMarkdown(fin.text);
          renderCitations(fin.citations, citeEl);
          const tools = (fin.tools || []).join(" → ") || "无工具";
          const tokens = fin.tokens ?? "离线未计";
          const cost = fin.cost_cny ? `￥${fin.cost_cny.toFixed(5)}` : "￥0";
          const ms = fin.latency_ms ? `${Math.round(fin.latency_ms)}ms` : "-";
          metaEl.textContent = `状态: ${fin.status} ｜ 工具: ${tools} ｜ 模型: ${fin.model} ｜ Tokens: ${tokens} (${cost}) ｜ 耗时: ${ms}`;
        }
      }
    }
  } catch (err) {
    statusLine.hidden = true;
    bodyEl.textContent = `请求异常：${err.message}`;
  } finally {
    streaming = false;
    el("chat-send").disabled = false;
    el("btn-new-session").disabled = false;
    thread.scrollTop = thread.scrollHeight;
  }
}

export function initChat(onAfterTurn) {
  newSession();
  const presetBox = el("chat-presets");
  presetBox.replaceChildren();
  for (const q of PRESETS) {
    const btn = createNode("button", q);
    btn.type = "button";
    btn.onclick = () => {
      el("chat-input").value = q;
      el("chat-input").focus();
    };
    presetBox.append(btn);
  }

  el("btn-new-session").onclick = () => {
    if (!streaming) newSession();
  };

  const input = el("chat-input");
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      el("chat-form").requestSubmit();
    }
  });

  el("chat-form").onsubmit = async (e) => {
    e.preventDefault();
    const q = input.value.trim();
    if (!q || streaming) return;
    input.value = "";
    await sendQuestion(q);
    if (onAfterTurn) await onAfterTurn();
  };
}
