"""SQLite 持久化对话历史、多维日志筛选、运营统计与模型配置存储。"""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

CHINA_TZ = timezone(timedelta(hours=8))


class Store:
    """单进程及轻量多任务安全的问答审计库。"""

    def __init__(self, path: Path):
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self.connect()) as db, db:
            db.executescript(
                """
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS turns (
                    n INTEGER PRIMARY KEY AUTOINCREMENT,
                    channel TEXT NOT NULL,
                    actor TEXT NOT NULL,
                    chat TEXT NOT NULL,
                    event TEXT NOT NULL,
                    question TEXT NOT NULL,
                    result_json TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'ok',
                    tools_json TEXT NOT NULL DEFAULT '[]',
                    prompt_tokens INTEGER,
                    completion_tokens INTEGER,
                    total_tokens INTEGER,
                    cost_cny REAL NOT NULL DEFAULT 0.0,
                    latency_ms REAL NOT NULL DEFAULT 0.0,
                    trace_json TEXT NOT NULL DEFAULT '{}',
                    model TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    UNIQUE(channel, actor, chat, event)
                );
                CREATE TABLE IF NOT EXISTS setting (
                    k TEXT PRIMARY KEY,
                    v TEXT NOT NULL
                );
                """
            )

    def connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        return db

    def model(self, default: str) -> str:
        with closing(self.connect()) as db:
            row = db.execute("SELECT v FROM setting WHERE k = 'model'").fetchone()
        return str(row[0]) if row else default

    def set_model(self, model_id: str) -> None:
        with closing(self.connect()) as db, db:
            db.execute("INSERT OR REPLACE INTO setting(k, v) VALUES('model', ?)", (model_id,))

    def cached(self, scope: tuple[str, str, str], event_id: str) -> dict | None:
        with closing(self.connect()) as db:
            row = db.execute(
                "SELECT result_json FROM turns WHERE channel = ? AND actor = ? AND chat = ? AND event = ?",
                (*scope, event_id),
            ).fetchone()
        return json.loads(row["result_json"]) if row else None

    def history(self, scope: tuple[str, str, str], limit_turns: int = 6) -> list[dict]:
        with closing(self.connect()) as db:
            rows = db.execute(
                """
                SELECT question, result_json, status FROM turns
                WHERE channel = ? AND actor = ? AND chat = ?
                ORDER BY n DESC LIMIT ?
                """,
                (*scope, limit_turns),
            ).fetchall()
        messages: list[dict] = []
        for row in reversed(rows):
            if row["status"] in {"error"}:
                continue
            res = json.loads(row["result_json"])
            messages.append({"role": "user", "content": row["question"]})
            messages.append({"role": "assistant", "content": res.get("text", "")})
        return messages

    def record(self, scope: tuple[str, str, str], event_id: str, question: str, result: dict) -> int:
        now_cn = datetime.now(CHINA_TZ).isoformat(timespec="seconds")
        with closing(self.connect()) as db, db:
            cur = db.execute(
                """
                INSERT INTO turns(
                    channel, actor, chat, event, question, result_json,
                    status, tools_json, prompt_tokens, completion_tokens,
                    total_tokens, cost_cny, latency_ms, trace_json, model, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    scope[0],
                    scope[1],
                    scope[2],
                    event_id,
                    question,
                    json.dumps(result, ensure_ascii=False),
                    result.get("status", "ok"),
                    json.dumps(result.get("tools") or [], ensure_ascii=False),
                    result.get("prompt_tokens"),
                    result.get("completion_tokens"),
                    result.get("tokens"),
                    float(result.get("cost_cny") or 0.0),
                    float(result.get("latency_ms") or 0.0),
                    json.dumps(result.get("trace") or {}, ensure_ascii=False),
                    str(result.get("model") or ""),
                    now_cn,
                ),
            )
            return int(cur.lastrowid or 0)

    def logs(
        self,
        *,
        channel: str = "",
        status: str = "",
        tool: str = "",
        query: str = "",
        limit: int = 200,
    ) -> list[dict]:
        clauses: list[str] = []
        params: list[object] = []

        if channel:
            clauses.append("channel = ?")
            params.append(channel)
        if status == "unanswered":
            clauses.append("status IN ('refused', 'clarify', 'error')")
        elif status:
            clauses.append("status = ?")
            params.append(status)
        if tool == "used":
            clauses.append("tools_json != '[]'")
        elif tool == "none":
            clauses.append("tools_json = '[]'")
        if query.strip():
            clauses.append("(question LIKE ? OR result_json LIKE ?)")
            like = f"%{query.strip()}%"
            params.extend([like, like])

        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        sql = f"SELECT * FROM turns {where} ORDER BY n DESC LIMIT ?"
        params.append(max(1, min(limit, 500)))

        with closing(self.connect()) as db:
            rows = db.execute(sql, params).fetchall()
        out: list[dict] = []
        for row in rows:
            item = dict(row)
            item["stamp"] = item["created_at"]
            item["result"] = json.loads(item.pop("result_json"))
            item["trace"] = json.loads(item.pop("trace_json") or "{}")
            out.append(item)
        return out

    def get_turn(self, turn_id: int) -> dict | None:
        with closing(self.connect()) as db:
            row = db.execute("SELECT * FROM turns WHERE n = ?", (turn_id,)).fetchone()
        if not row:
            return None
        item = dict(row)
        item["stamp"] = item["created_at"]
        item["result"] = json.loads(item.pop("result_json"))
        item["trace"] = json.loads(item.pop("trace_json") or "{}")
        return item

    def stats(self) -> dict:
        today_prefix = datetime.now(CHINA_TZ).date().isoformat()
        with closing(self.connect()) as db:
            row = db.execute(
                """
                SELECT
                    COUNT(*) AS total_turns,
                    SUM(CASE WHEN created_at LIKE ? THEN 1 ELSE 0 END) AS today_turns,
                    SUM(CASE WHEN status IN ('refused', 'clarify', 'error') THEN 1 ELSE 0 END) AS unanswered_turns,
                    SUM(CASE WHEN tools_json != '[]' THEN 1 ELSE 0 END) AS tool_turns,
                    COALESCE(SUM(total_tokens), 0) AS total_tokens,
                    COALESCE(SUM(cost_cny), 0.0) AS total_cost_cny
                FROM turns
                """,
                (f"{today_prefix}%",),
            ).fetchone()
        return {
            "total_turns": int(row["total_turns"] or 0),
            "today_turns": int(row["today_turns"] or 0),
            "unanswered_turns": int(row["unanswered_turns"] or 0),
            "tool_turns": int(row["tool_turns"] or 0),
            "total_tokens": int(row["total_tokens"] or 0),
            "total_cost_cny": round(float(row["total_cost_cny"] or 0.0), 6),
        }
