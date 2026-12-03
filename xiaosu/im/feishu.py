"""飞书自建应用长连接桥接：智能 @ 解析、思考占位卡原位更新与幂等重试。"""

from __future__ import annotations

import json
import logging
import os
import threading
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

from xiaosu.trace import configure_logging
from .base import BridgeClient, Inbox, IncomingMessage, start_inbox_worker
from .feishu_card import build_answer_card, build_thinking_card

log = logging.getLogger("xiaosu.im.feishu")


def parse_feishu_event(payload: dict, bot_open_id: str = "") -> IncomingMessage | None:
    """解析飞书 im.message.receive_v1 事件；仅剥离 @机器人 自身，保留 @其他同事 姓名。"""
    event = payload.get("event") or {}
    sender = event.get("sender") or {}
    if sender.get("sender_type") != "user":
        return None
    msg = event.get("message") or {}
    if msg.get("message_type") != "text":
        return None
    try:
        text = json.loads(msg["content"])["text"]
    except (KeyError, TypeError, ValueError):
        return None
    if not isinstance(text, str):
        return None

    chat_type = str(msg.get("chat_type") or "p2p")
    mentions = msg.get("mentions") or []

    # 群聊中若已知机器人 open_id，必须确认确实 @ 了本机器人，否则忽略
    if chat_type == "group" and bot_open_id:
        mentioned_bot = any(
            ((m.get("id") or {}).get("open_id") == bot_open_id) for m in mentions
        )
        if not mentioned_bot:
            return None

    for mention in mentions:
        key = str(mention.get("key") or "")
        if not key:
            continue
        m_open_id = str((mention.get("id") or {}).get("open_id") or "")
        m_name = str(mention.get("name") or "")
        # 若匹配机器人自身，或未配置 bot_open_id 时按 @_user_1 / 名字包含“小苏”剔除机器人提及
        is_bot = (
            (bot_open_id and m_open_id == bot_open_id)
            or (not bot_open_id and ("小苏" in m_name or key == "@_user_1"))
        )
        if is_bot:
            text = text.replace(key, "")
        elif m_name:
            # 将 @其他同事 的占位符保留为可读人名，避免误删“@张三 今天来上班了吗”
            text = text.replace(key, m_name)

    cleaned_text = " ".join(text.split()).strip()
    event_id = (payload.get("header") or {}).get("event_id")
    message_id = msg.get("message_id")
    user_id = (sender.get("sender_id") or {}).get("open_id")
    chat_id = msg.get("chat_id")
    if not all(isinstance(v, str) and v for v in (event_id, message_id, user_id, chat_id, cleaned_text)):
        return None

    return IncomingMessage(
        channel="feishu",
        event_id=event_id,
        message_id=message_id,
        user_id=user_id,
        chat_id=chat_id,
        text=cleaned_text,
        chat_type=chat_type,
    )


def build_reply_card_request(message: IncomingMessage, card_payload: dict, suffix: str = "reply"):
    from lark_oapi.api.im.v1 import ReplyMessageRequest, ReplyMessageRequestBody

    body = (
        ReplyMessageRequestBody.builder()
        .msg_type("interactive")
        .content(json.dumps(card_payload, ensure_ascii=False))
        .uuid(str(uuid5(NAMESPACE_URL, f"xiaosu:feishu:{suffix}:{message.message_id}")))
        .build()
    )
    return ReplyMessageRequest.builder().message_id(message.message_id).request_body(body).build()


def build_patch_card_request(card_message_id: str, card_payload: dict):
    from lark_oapi.api.im.v1 import PatchMessageRequest, PatchMessageRequestBody

    body = PatchMessageRequestBody.builder().content(json.dumps(card_payload, ensure_ascii=False)).build()
    return PatchMessageRequest.builder().message_id(card_message_id).request_body(body).build()


def _fetch_bot_open_id(app_id: str, app_secret: str) -> str:
    """启动时尝试查询机器人自身 open_id，便于精确识别群聊 @ 提及。"""
    import httpx

    try:
        tok = httpx.post(
            "https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal",
            json={"app_id": app_id, "app_secret": app_secret},
            timeout=5.0,
        ).json()
        access_token = tok.get("tenant_access_token", "")
        if not access_token:
            return ""
        info = httpx.get(
            "https://open.feishu.cn/open-apis/bot/v3/info",
            headers={"Authorization": f"Bearer {access_token}"},
            timeout=5.0,
        ).json()
        return str((info.get("bot") or {}).get("open_id") or "")
    except Exception:
        return ""


def main() -> None:
    app_id = os.getenv("FEISHU_APP_ID", "").strip()
    secret = os.getenv("FEISHU_APP_SECRET", "").strip()
    token = os.getenv("BRIDGE_TOKEN", "").strip()
    if not (app_id and secret and token):
        raise SystemExit("飞书桥接需要配置 FEISHU_APP_ID、FEISHU_APP_SECRET 与 BRIDGE_TOKEN。")

    import lark_oapi as lark

    configure_logging(Path("logs"), "feishu.log")
    port = int(os.getenv("PORT", "8765"))
    public_base = os.getenv("PUBLIC_BASE_URL", "")
    bot_open_id = os.getenv("FEISHU_BOT_OPEN_ID", "").strip() or _fetch_bot_open_id(app_id, secret)

    bridge = BridgeClient(port=port, bridge_token=token, channel="feishu")
    inbox = Inbox(Path(os.getenv("XIAOSU_DATA_DIR", "runtime")) / "feishu-inbox.sqlite3")
    wake = threading.Event()
    stop = threading.Event()
    api = lark.Client.builder().app_id(app_id).app_secret(secret).timeout(8).log_level(lark.LogLevel.WARNING).build()

    pending_cards: dict[str, str] = {}

    def ask_with_placeholder(message: IncomingMessage) -> dict:
        try:
            req = build_reply_card_request(message, build_thinking_card(), suffix="thinking")
            resp = api.im.v1.message.reply(req)
            if resp.success() and getattr(resp.data, "message_id", None):
                pending_cards[message.message_id] = str(resp.data.message_id)
        except Exception as exc:
            log.debug("发送飞书占位卡片跳过: %s", type(exc).__name__)
        return bridge.ask(message)

    def send_final(message: IncomingMessage, answer: dict) -> None:
        card = build_answer_card(answer, public_base)
        placeholder_id = pending_cards.pop(message.message_id, "")
        if placeholder_id:
            patch_resp = api.im.v1.message.patch(build_patch_card_request(placeholder_id, card))
            if patch_resp.success():
                return
            log.warning("飞书卡片原地更新失败 code=%s，改发新卡片回复", patch_resp.code)

        reply_resp = api.im.v1.message.reply(build_reply_card_request(message, card, suffix="final"))
        if not reply_resp.success():
            log.warning("飞书发送卡片失败 code=%s log_id=%s", reply_resp.code, reply_resp.get_log_id())
            raise RuntimeError(f"Feishu reply failed: {reply_resp.code}")

    def on_receive(event) -> None:
        msg = parse_feishu_event(json.loads(lark.JSON.marshal(event)), bot_open_id=bot_open_id)
        if msg is not None:
            inbox.put(msg)
            wake.set()

    handler = lark.EventDispatcherHandler.builder("", "").register_p2_im_message_receive_v1(on_receive).build()
    ws_client = lark.ws.Client(app_id, secret, event_handler=handler, log_level=lark.LogLevel.WARNING)

    def heartbeat() -> None:
        while not stop.is_set():
            conn = getattr(ws_client, "_conn", None)
            state = getattr(getattr(conn, "state", None), "name", None)
            connected = state == "OPEN"
            bridge.report_status(connected, "飞书 WebSocket 长连接正常" if connected else "飞书长连接正在建立或重连")
            stop.wait(12)

    start_inbox_worker(inbox, ask_with_placeholder, send_final, wake, stop, name="feishu-worker")
    hb_thread = threading.Thread(target=heartbeat, daemon=True, name="feishu-heartbeat")
    hb_thread.start()
    try:
        ws_client.start()
    finally:
        stop.set()
        wake.set()
        hb_thread.join(4)
        bridge.report_status(False, "飞书桥接进程已退出")


if __name__ == "__main__":
    main()
