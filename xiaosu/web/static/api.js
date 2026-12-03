// 公共 API 请求、DOM 工具与防 XSS 轻量 Markdown 渲染

export const el = (id) => document.getElementById(id);

export function createNode(tag, text, cls) {
  const node = document.createElement(tag);
  if (text !== undefined && text !== null) node.textContent = text;
  if (cls) node.className = cls;
  return node;
}

export async function apiFetch(path, opts = {}) {
  const resp = await fetch(path, opts);
  if (!resp.ok) {
    let msg = `请求失败 (${resp.status})`;
    try {
      const data = await resp.json();
      if (data.detail) msg = data.detail;
    } catch {
      // 忽略非 JSON 错误体
    }
    throw new Error(msg);
  }
  return resp;
}

export function showToast(msg, isError = false) {
  const box = el("toast");
  box.textContent = msg || "";
  box.style.color = isError ? "#b91c1c" : "#b45309";
}

export function escapeHtml(raw) {
  return String(raw)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

export function renderSafeMarkdown(rawText) {
  const escaped = escapeHtml(rawText || "");
  const blocks = escaped.split(/\n{2,}/);
  return blocks
    .map((block) => {
      if (block.startsWith("```")) {
        const inner = block.replace(/^```[^\n]*\n?/, "").replace(/```$/, "");
        return `<pre><code>${inner}</code></pre>`;
      }
      const lines = block.split("\n").map((line) => {
        let formatted = line
          .replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>")
          .replace(/`([^`]+)`/g, "<code>$1</code>");
        if (/^[-•]\s+/.test(formatted)) {
          return `<li>${formatted.replace(/^[-•]\s+/, "")}</li>`;
        }
        if (/^#{1,3}\s+/.test(formatted)) {
          return `<strong>${formatted.replace(/^#{1,3}\s+/, "")}</strong>`;
        }
        return formatted;
      });
      if (lines.every((l) => l.startsWith("<li>"))) {
        return `<ul>${lines.join("")}</ul>`;
      }
      return `<p>${lines.join("<br>")}</p>`;
    })
    .join("");
}

export function openDrawer(title, bodyEl, externalUrl = "") {
  el("drawer-title").textContent = title;
  const container = el("drawer-body");
  container.replaceChildren(bodyEl);
  const ext = el("drawer-external");
  if (externalUrl) {
    ext.href = externalUrl;
    ext.hidden = false;
  } else {
    ext.hidden = true;
  }
  el("drawer").hidden = false;
}

export async function openSourceDrawer(docId, chunkId, title) {
  try {
    const data = await (await apiFetch(`/admin/docs/${encodeURIComponent(docId)}/chunks`)).json();
    const wrap = createNode("div");
    let targetNode = null;
    for (const ch of data.chunks || []) {
      const isTarget = Number(ch.chunk_id) === Number(chunkId);
      const card = createNode("div", undefined, isTarget ? "drawer-chunk active" : "drawer-chunk");
      card.append(
        createNode("div", (isTarget ? "🎯 " : "") + (ch.location || `段落 ${ch.chunk_id}`), "muted small"),
        createNode("div", ch.text)
      );
      if (isTarget) targetNode = card;
      wrap.append(card);
    }
    const ext = chunkId ? `/source/${encodeURIComponent(docId)}/${encodeURIComponent(chunkId)}` : "";
    openDrawer(`${title} · 原文定位`, wrap, ext);
    if (targetNode) {
      requestAnimationFrame(() => targetNode.scrollIntoView({ behavior: "smooth", block: "center" }));
    }
  } catch (err) {
    showToast(err.message, true);
  }
}
