"""IM 渠道统一协议、SQLite 持久化收件箱与共享后台消费线程。"""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
import time
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from typing import Literal

import httpx
from pydantic import BaseModel, Field

log = logging.getLogger("xiaosu.im.base")
FALLBACK_REPLY = "小苏暂时无法连接问答服务，请稍后重新发送这条问题。"


class IncomingMessage(BaseModel):
    """标准化后的 IM 入站消息模型（飞书/钉钉共用）。"""

    channel: Literal["feishu", "dingtalk"]
    event_id: str
    message_id: str
    user_id: str
    chat_id: str
    text: str
    chat_type: str = "p2p"
    extra: dict[str, str] = Field(default_factory=dict)

    def dispatch_payload(self) -> dict:
        return {
            "channel": self.channel,
            "user_id": self.user_id,
            "chat_id": self.chat_id,
            "event_id": self.event_id,
            "text": self.text,
        }


class Inbox:
    """先落盘后 ACK 的幂等收件箱；发送失败支持保存答案并指数退避重试。"""

    def __init__(self, db_path: Path):
        self.path = db_path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._open()) as db, db:
            db.execute(
                """
                CREATE TABLE IF NOT EXISTS incoming (
                    message_id TEXT PRIMARY KEY,
                    event_id TEXT UNIQUE,
                    raw TEXT NOT NULL,
                    answer TEXT,
                    state TEXT NOT NULL DEFAULT 'pending',
                    tries INTEGER NOT NULL DEFAULT 0,
                    next_try REAL NOT NULL DEFAULT 0
                )
                """
            )

    def _open(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=5)
        db.row_factory = sqlite3.Row
        return db

    def put(self, message: IncomingMessage) -> bool:
        """去重写入收件箱；返回 True 表示新入队消息。"""
        with closing(self._open()) as db, db:
            cur = db.execute(
                "INSERT OR IGNORE INTO incoming(message_id, event_id, raw) VALUES(?, ?, ?)",
                (message.message_id, message.event_id, message.model_dump_json()),
            )
            return cur.rowcount == 1

    def process_one(
        self,
        ask: Callable[[IncomingMessage], dict],
        send: Callable[[IncomingMessage, dict], None],
    ) -> bool:
        with closing(self._open()) as db, db:
            row = db.execute(
                """
                SELECT * FROM incoming
                WHERE state = 'pending' AND next_try <= ?
                ORDER BY rowid LIMIT 1
                """,
                (time.time(),),
            ).fetchone()
        if row is None:
            return False

        message = IncomingMessage.model_validate_json(row["raw"])
        if row["answer"]:
            answer = json.loads(row["answer"])
        else:
            try:
                answer = ask(message)
                if not isinstance(answer.get("text"), str) or not answer["text"].strip():
                    raise ValueError("empty answer text")
            except Exception as exc:
                log.warning("本地问答服务不可用 event=%s type=%s", message.event_id, type(exc).__name__)
                answer = {"text": FALLBACK_REPLY, "citations": [], "tools": [], "status": "error"}
            with closing(self._open()) as db, db:
                db.execute(
                    "UPDATE incoming SET answer = ? WHERE message_id = ?",
                    (json.dumps(answer, ensure_ascii=False), message.message_id),
                )

        try:
            send(message, answer)
        except Exception as exc:
            tries = row["tries"] + 1
            log.warning(
                "IM 回复发送失败 channel=%s event=%s attempt=%d type=%s",
                message.channel,
                message.event_id,
                tries,
                type(exc).__name__,
            )
            with closing(self._open()) as db, db:
                db.execute(
                    "UPDATE incoming SET state = ?, tries = ?, next_try = ? WHERE message_id = ?",
                    ("failed" if tries >= 3 else "pending", tries, time.time() + 2**tries, message.message_id),
                )
        else:
            with closing(self._open()) as db, db:
                db.execute("UPDATE incoming SET state = 'sent' WHERE message_id = ?", (message.message_id,))
        return True


class BridgeClient:
    """IM 桥接进程向本地 Web 后端转发提问与汇报心跳的 HTTP 客户端。"""

    def __init__(self, port: int, bridge_token: str, channel: str):
        self.channel = channel
        self.http = httpx.Client(
            base_url=f"http://127.0.0.1:{port}",
            trust_env=False,
            headers={"X-Bridge-Token": bridge_token},
            timeout=65.0,
        )

    def ask(self, message: IncomingMessage) -> dict:
        resp = self.http.post("/internal/im", json=message.dispatch_payload())
        resp.raise_for_status()
        return resp.json()

    def report_status(self, connected: bool, detail: str) -> None:
        try:
            self.http.post(
                "/internal/im/status",
                json={"channel": self.channel, "connected": connected, "detail": detail},
                timeout=3.0,
            ).raise_for_status()
        except httpx.HTTPError:
            log.debug("Web 服务尚未就绪，跳过本次心跳上报 channel=%s", self.channel)


def start_inbox_worker(
    inbox: Inbox,
    ask: Callable[[IncomingMessage], dict],
    send: Callable[[IncomingMessage, dict], None],
    wake: threading.Event,
    stop: threading.Event,
    name: str,
) -> threading.Thread:
    """启动共享后台收件消费线程。"""

    def _run() -> None:
        while not stop.is_set():
            try:
                if inbox.process_one(ask, send):
                    continue
            except Exception:
                log.exception("处理 IM 收件箱失败 worker=%s", name)
            wake.wait(1.0)
            wake.clear()

    thread = threading.Thread(target=_run, daemon=True, name=name)
    thread.start()
    return thread
