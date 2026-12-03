"""多端 IM 集成测试：飞书 @ 解析与卡片渲染、钉钉 Stream 解析、共享 Inbox 去重与重试。"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import Mock

from xiaosu.im.base import FALLBACK_REPLY, Inbox
from xiaosu.im.dingtalk import format_dingtalk_markdown, parse_dingtalk_event
from xiaosu.im.feishu import build_patch_card_request, build_reply_card_request, parse_feishu_event
from xiaosu.im.feishu_card import build_answer_card, build_thinking_card


def _feishu_event(
    *,
    eid: str = "evt-1",
    mid: str = "msg-1",
    user: str = "u-1",
    chat: str = "c-1",
    chat_type: str = "group",
    text: str = "@_user_1 查下 @_user_2 今天来上班了吗",
    mentions: list[dict] | None = None,
) -> dict:
    if mentions is None:
        mentions = [
            {"key": "@_user_1", "id": {"open_id": "ou_bot_xiaosu"}, "name": "小苏"},
            {"key": "@_user_2", "id": {"open_id": "ou_zhangsan"}, "name": "张三"},
        ]
    return {
        "header": {"event_id": eid},
        "event": {
            "sender": {"sender_type": "user", "sender_id": {"open_id": user}},
            "message": {
                "message_id": mid,
                "chat_id": chat,
                "chat_type": chat_type,
                "message_type": "text",
                "content": json.dumps({"text": text}, ensure_ascii=False),
                "mentions": mentions,
            },
        },
    }


def test_feishu_mention_keeps_colleague_name_and_ignores_non_bot_group_msg():
    msg = parse_feishu_event(_feishu_event(), bot_open_id="ou_bot_xiaosu")
    assert msg is not None
    assert msg.text == "查下 张三 今天来上班了吗"

    other_group_msg = parse_feishu_event(
        _feishu_event(
            text="@_user_2 你好",
            mentions=[{"key": "@_user_2", "id": {"open_id": "ou_zhangsan"}, "name": "张三"}],
        ),
        bot_open_id="ou_bot_xiaosu",
    )
    assert other_group_msg is None


def test_feishu_interactive_card_and_patch_request():
    thinking = build_thinking_card()
    assert thinking["header"]["template"] == "wathet"

    answer = {
        "status": "ok",
        "text": "入职满一年可休 5 天年假 [1]。",
        "tools": ["search_docs"],
        "model": "deepseek-chat",
        "latency_ms": 420,
        "tokens": 128,
        "citations": [{"title": "员工手册.md", "location": "年假制度", "chunk_id": 2, "url": "/source/1/2", "text": "满一年 5 天"}],
    }
    card = build_answer_card(answer, "https://xiaosu.example.com")
    assert card["header"]["template"] == "blue"
    serialized = json.dumps(card, ensure_ascii=False)
    assert "https://xiaosu.example.com/source/1/2" in serialized
    assert "deepseek-chat" in serialized

    msg = parse_feishu_event(_feishu_event(), bot_open_id="ou_bot_xiaosu")
    assert msg is not None
    req = build_reply_card_request(msg, card)
    assert req.body.msg_type == "interactive"
    patch_req = build_patch_card_request("om_placeholder_1", card)
    assert patch_req.message_id == "om_placeholder_1"


def test_dingtalk_parse_and_markdown_render():
    payload = {
        "msgtype": "text",
        "msgId": "dt-msg-1",
        "senderStaffId": "staff-001",
        "conversationId": "conv-1",
        "conversationType": "2",
        "sessionWebhook": "https://oapi.dingtalk.com/robot/sendBySession?session=abc",
        "text": {"content": " 员工每年有几天年假？ "},
    }
    msg = parse_dingtalk_event(payload)
    assert msg is not None and msg.channel == "dingtalk" and msg.chat_type == "group"

    title, md = format_dingtalk_markdown(
        {
            "status": "ok",
            "text": "每年 5 天 [1]。",
            "tools": ["search_docs"],
            "model": "deepseek-chat",
            "citations": [{"title": "员工手册.md", "location": "年假", "chunk_id": 1, "url": "/source/1/1", "text": "5 天"}],
        },
        "https://xiaosu.example.com",
    )
    assert "小苏" in title
    assert "https://xiaosu.example.com/source/1/1" in md


def test_shared_inbox_dedup_fallback_and_retry(tmp_path: Path, monkeypatch):
    inbox = Inbox(tmp_path / "inbox.sqlite")
    m1 = parse_feishu_event(_feishu_event(eid="e1", mid="m1"), bot_open_id="ou_bot_xiaosu")
    m2 = parse_feishu_event(_feishu_event(eid="e1-dup", mid="m1"), bot_open_id="ou_bot_xiaosu")
    assert m1 is not None and m2 is not None
    assert inbox.put(m1) is True
    assert inbox.put(m2) is False

    ask = Mock(side_effect=TimeoutError("backend down"))
    send = Mock(side_effect=[RuntimeError("network blip"), None])
    monkeypatch.setattr("time.time", lambda: 1000.0)
    assert inbox.process_one(ask, send) is True
    assert send.call_args.args[1]["text"] == FALLBACK_REPLY

    # 指数退避到期后复用已缓存兜底答复，不重复调用 ask
    monkeypatch.setattr("time.time", lambda: 1010.0)
    assert inbox.process_one(ask, send) is True
    assert ask.call_count == 1 and send.call_count == 2
