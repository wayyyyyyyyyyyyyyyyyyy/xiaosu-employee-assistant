"""飞书交互式卡片构建器：思考占位卡、带原文链接按钮的富文本回答卡与错误兜底卡。"""

from __future__ import annotations

import re
from collections.abc import Mapping
from urllib.parse import urlsplit

from .base import FALLBACK_REPLY


def _valid_public_base(public_base: str) -> str:
    parsed = urlsplit(public_base.strip())
    if parsed.scheme in {"http", "https"} and parsed.netloc:
        return public_base.rstrip("/")
    return ""


def build_thinking_card() -> dict:
    """收到消息后秒回的思考占位卡片。"""
    return {
        "config": {"wide_screen_mode": True},
        "header": {
            "title": {"tag": "plain_text", "content": "小苏 · 正在处理"},
            "template": "wathet",
        },
        "elements": [
            {"tag": "markdown", "content": "⏳ 正在检索知识库与内部系统，请稍候…"},
        ],
    }


def build_answer_card(answer: Mapping, public_base: str) -> dict:
    """将问答结果渲染为飞书 Interactive Card（含原文定位按钮与工具耗时角标）。"""
    status = str(answer.get("status") or "ok")
    text = str(answer.get("text") or FALLBACK_REPLY)[:6000]

    if status == "error":
        template = "red"
        title = "小苏 · 暂时无法响应"
    elif status in {"refused", "clarify"}:
        template = "orange"
        title = "小苏 · 需要补充或未命中"
    else:
        template = "blue"
        title = "小苏 · 员工助手"

    elements: list[dict] = [{"tag": "markdown", "content": text}]
    citations = list(answer.get("citations") or [])[:5]
    base = _valid_public_base(public_base)

    if citations:
        elements.append({"tag": "hr"})
        ref_lines: list[str] = ["**📚 引用来源**"]
        actions: list[dict] = []
        for idx, ref in enumerate(citations, 1):
            doc_title = str(ref.get("title") or "文档")
            loc = str(ref.get("location") or f"段落 {ref.get('chunk_id', '')}")
            excerpt = str(ref.get("text") or "").replace("\n", " ")[:120]
            ref_lines.append(f"**[{idx}] {doc_title}**（{loc}）：{excerpt}…")
            path = str(ref.get("url") or "")
            if base and re.fullmatch(r"/source/\d+/\d+", path):
                actions.append(
                    {
                        "tag": "button",
                        "text": {"tag": "plain_text", "content": f"查看原文 [{idx}]"},
                        "type": "default",
                        "url": base + path,
                    }
                )
        elements.append({"tag": "markdown", "content": "\n".join(ref_lines)})
        if actions:
            elements.append({"tag": "action", "actions": actions[:3]})

    tools = answer.get("tools") or []
    tool_str = " → ".join(tools) if tools else "直接回复"
    model = str(answer.get("model") or "unknown")
    latency = answer.get("latency_ms")
    meta_parts = [f"工具：{tool_str}", f"模型：{model}"]
    if isinstance(latency, (int, float)) and latency > 0:
        meta_parts.append(f"耗时：{int(latency)}ms")
    tokens = answer.get("tokens")
    if isinstance(tokens, int):
        meta_parts.append(f"Tokens：{tokens}")

    elements.append({"tag": "note", "elements": [{"tag": "plain_text", "content": " ｜ ".join(meta_parts)}]})
    return {
        "config": {"wide_screen_mode": True},
        "header": {"title": {"tag": "plain_text", "content": title}, "template": template},
        "elements": elements,
    }
