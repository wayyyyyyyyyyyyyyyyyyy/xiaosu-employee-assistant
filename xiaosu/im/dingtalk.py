"""钉钉 Stream 长连接适配器：复用共享收件箱与问答引擎，输出 Markdown 富文本回复。"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
from collections.abc import Mapping
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from xiaosu.trace import configure_logging
from .base import BridgeClient, FALLBACK_REPLY, Inbox, IncomingMessage, start_inbox_worker

log = logging.getLogger("xiaosu.im.dingtalk")


def parse_dingtalk_event(payload: dict) -> IncomingMessage | None:
    """解析钉钉机器人回调报文为标准 IncomingMessage。"""
    if payload.get("msgtype") != "text":
        return None
    text = str((payload.get("text") or {}).get("content") or "").strip()
    msg_id = str(payload.get("msgId") or "").strip()
    user_id = str(payload.get("senderStaffId") or payload.get("senderId") or "").strip()
    chat_id = str(payload.get("conversationId") or "").strip()
    if not all((text, msg_id, user_id, chat_id)):
        return None

    conv_type = str(payload.get("conversationType") or "1")
    webhook = str(payload.get("sessionWebhook") or "").strip()
    return IncomingMessage(
        channel="dingtalk",
        event_id=msg_id,
        message_id=msg_id,
        user_id=user_id,
        chat_id=chat_id,
        text=text,
        chat_type="group" if conv_type == "2" else "p2p",
        extra={"session_webhook": webhook} if webhook else {},
    )


def format_dingtalk_markdown(answer: Mapping, public_base: str) -> tuple[str, str]:
    """构建钉钉 Markdown 回复标题与正文（含原文跳转链接与工具信息）。"""
    status = str(answer.get("status") or "ok")
    title = "小苏 · 暂时无法响应" if status == "error" else "小苏 · 员工助手"
    body_lines = [str(answer.get("text") or FALLBACK_REPLY)[:5000]]

    parsed = urlsplit(public_base.strip())
    valid_base = parsed.scheme in {"http", "https"} and bool(parsed.netloc)
    base = public_base.rstrip("/")

    citations = list(answer.get("citations") or [])[:5]
    if citations:
        body_lines.append("\n---\n**📚 引用来源**")
        for idx, ref in enumerate(citations, 1):
            doc_title = str(ref.get("title") or "文档")
            loc = str(ref.get("location") or f"段落 {ref.get('chunk_id', '')}")
            path = str(ref.get("url") or "")
            excerpt = str(ref.get("text") or "").replace("\n", " ")[:120]
            if valid_base and re.fullmatch(r"/source/\d+/\d+", path):
                body_lines.append(f"- **[{idx}] [{doc_title}（{loc}）]({base}{path})**：{excerpt}…")
            else:
                body_lines.append(f"- **[{idx}] {doc_title}（{loc}）**：{excerpt}…")

    tools = answer.get("tools") or []
    tool_str = " → ".join(tools) if tools else "直接回复"
    model = str(answer.get("model") or "unknown")
    meta = f"> 工具：{tool_str} ｜ 模型：{model}"
    if isinstance(answer.get("latency_ms"), (int, float)) and answer["latency_ms"] > 0:
        meta += f" ｜ 耗时：{int(answer['latency_ms'])}ms"
    body_lines.append("\n" + meta)
    return title, "\n".join(body_lines)


def main() -> None:
    client_id = os.getenv("DINGTALK_CLIENT_ID", "").strip()
    client_secret = os.getenv("DINGTALK_CLIENT_SECRET", "").strip()
    token = os.getenv("BRIDGE_TOKEN", "").strip()
    if not (client_id and client_secret and token):
        raise SystemExit("钉钉桥接需要配置 DINGTALK_CLIENT_ID、DINGTALK_CLIENT_SECRET 与 BRIDGE_TOKEN。")

    from dingtalk_stream import AckMessage, CallbackMessage, ChatbotHandler, ChatbotMessage, Credential, DingTalkStreamClient

    configure_logging(Path("logs"), "dingtalk.log")
    port = int(os.getenv("PORT", "8765"))
    public_base = os.getenv("PUBLIC_BASE_URL", "")
    bridge = BridgeClient(port=port, bridge_token=token, channel="dingtalk")
    inbox = Inbox(Path(os.getenv("XIAOSU_DATA_DIR", "runtime")) / "dingtalk-inbox.sqlite3")
    wake = threading.Event()
    stop = threading.Event()

    def send_reply(message: IncomingMessage, answer: dict) -> None:
        webhook = message.extra.get("session_webhook", "")
        if not webhook:
            raise RuntimeError("Missing DingTalk sessionWebhook")
        title, md_text = format_dingtalk_markdown(answer, public_base)
        resp = httpx.post(
            webhook,
            json={"msgtype": "markdown", "markdown": {"title": title, "text": md_text}},
            timeout=10.0,
        )
        resp.raise_for_status()
        payload = resp.json()
        if payload.get("errcode", 0) != 0:
            raise RuntimeError(f"DingTalk webhook error: {payload}")

    class _Handler(ChatbotHandler):
        async def process(self, callback: CallbackMessage):
            msg = parse_dingtalk_event(callback.data)
            if msg is not None:
                inbox.put(msg)
                wake.set()
            return AckMessage.STATUS_OK, "OK"

    def heartbeat() -> None:
        while not stop.is_set():
            bridge.report_status(True, "钉钉 Stream 长连接运行中")
            stop.wait(15)

    start_inbox_worker(inbox, bridge.ask, send_reply, wake, stop, name="dingtalk-worker")
    hb_thread = threading.Thread(target=heartbeat, daemon=True, name="dingtalk-heartbeat")
    hb_thread.start()

    client = DingTalkStreamClient(Credential(client_id, client_secret))
    client.register_callback_handler(ChatbotMessage.TOPIC, _Handler())
    try:
        client.start_forever()
    finally:
        stop.set()
        wake.set()
        hb_thread.join(4)
        bridge.report_status(False, "钉钉桥接进程已退出")


if __name__ == "__main__":
    main()
