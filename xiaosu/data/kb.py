"""版本化知识库存储：SHA-256 增量去重、revision 并发发布锁、删除失效与全文定位。"""

from __future__ import annotations

import json
import logging
import sqlite3
import unicodedata
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
from typing import Iterator
from uuid import uuid4

from xiaosu.config import EmbeddingConfig
from .extract import FORMATS, extract_passages
from .retrieve import embed_texts, hybrid_rank

log = logging.getLogger("xiaosu.kb")

DOC_QUERY = """
    SELECT d.id, d.id AS doc_id, d.filename, d.filename AS title, d.status, d.sha256, d.error,
        (SELECT count(*) FROM kb_chunks c WHERE c.doc_id = d.id) AS chunk_count
    FROM kb_docs d
"""
SOURCE_QUERY = """
    SELECT d.id AS doc_id, c.id AS chunk_id, d.filename AS title, c.location, c.text
    FROM kb_docs d JOIN kb_chunks c ON d.id = c.doc_id
    WHERE d.status = 'indexed'
"""


def _with_url(row: sqlite3.Row) -> dict:
    item = dict(row)
    item["url"] = f"/source/{item['doc_id']}/{item['chunk_id']}"
    return item


class KB:
    """基于 SQLite WAL 的多版本安全知识库。"""

    def __init__(self, db_path: str | Path, embedding: EmbeddingConfig | None = None):
        self.path = Path(db_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.embedding = embedding or EmbeddingConfig()
        with self.connection() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS kb_docs(
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    filename TEXT NOT NULL UNIQUE,
                    sha256 TEXT NOT NULL,
                    revision TEXT NOT NULL,
                    status TEXT NOT NULL,
                    error TEXT NOT NULL DEFAULT ''
                );
                CREATE TABLE IF NOT EXISTS kb_chunks(
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    doc_id INTEGER NOT NULL REFERENCES kb_docs(id) ON DELETE CASCADE,
                    location TEXT NOT NULL,
                    text TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS kb_embeddings(
                    chunk_id INTEGER PRIMARY KEY REFERENCES kb_chunks(id) ON DELETE CASCADE,
                    vector TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_kb_doc ON kb_chunks(doc_id);
                CREATE TABLE IF NOT EXISTS kb_seed(filename TEXT PRIMARY KEY);
                """
            )

    @contextmanager
    def connection(self) -> Iterator[sqlite3.Connection]:
        db = sqlite3.connect(self.path, timeout=15)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        try:
            with db:
                yield db
        finally:
            db.close()

    def seed(self, example_dir: str | Path) -> None:
        """首次启动自动载入示例文档；已删除的示例文档不会在重启后复活。"""
        directory = Path(example_dir)
        if not directory.is_dir():
            return
        for path in sorted(directory.iterdir()):
            if not path.is_file() or path.suffix.lower() not in FORMATS:
                continue
            with self.connection() as db:
                if db.execute("SELECT 1 FROM kb_seed WHERE filename = ?", (path.name,)).fetchone():
                    continue
                existing = db.execute("SELECT id FROM kb_docs WHERE filename = ?", (path.name,)).fetchone()
            if existing is None:
                self.upload(path.name, path.read_bytes())
            with self.connection() as db:
                db.execute("INSERT OR IGNORE INTO kb_seed VALUES (?)", (path.name,))

    def upload(self, filename: str, content: bytes) -> dict:
        """上传或增量替换同名文档。"""
        name = unicodedata.normalize("NFC", Path(filename.replace("\\", "/")).name).strip()
        if not name or len(name) > 180 or Path(name).suffix.lower() not in FORMATS:
            raise ValueError("文件名无效；仅支持 .md、.txt、.docx、.pdf 格式。")
        if len(content) > 12 * 1024 * 1024:
            raise ValueError("单份文件不能超过 12 MB。")

        digest = sha256(content).hexdigest()
        revision = uuid4().hex
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            prior = db.execute(DOC_QUERY + " WHERE d.filename = ?", (name,)).fetchone()
            if prior and prior["sha256"] == digest and prior["status"] == "indexed":
                return {**dict(prior), "unchanged": True}
            db.execute(
                """
                INSERT INTO kb_docs(filename, sha256, revision, status) VALUES(?, ?, ?, 'pending')
                ON CONFLICT(filename) DO UPDATE SET
                    sha256 = excluded.sha256,
                    revision = excluded.revision,
                    status = 'pending',
                    error = ''
                """,
                (name, digest, revision),
            )
            doc_id = db.execute("SELECT id FROM kb_docs WHERE filename = ?", (name,)).fetchone()[0]
            db.execute("DELETE FROM kb_chunks WHERE doc_id = ?", (doc_id,))

        try:
            blocks = extract_passages(name, content)
            error = ""
        except (ValueError, UnicodeError) as exc:
            blocks, error = [], str(exc)
        except Exception as exc:
            log.warning("解析文档失败 filename=%s type=%s", name, type(exc).__name__)
            blocks, error = [], "文件无法解析，请检查格式是否损坏或已加密。"

        vectors: list[list[float]] = []
        if not error and self.embedding.enabled:
            vectors = embed_texts([f"{b.location}\n{b.text}" for b in blocks], self.embedding)

        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            update = db.execute(
                "UPDATE kb_docs SET status = ?, error = ? WHERE id = ? AND revision = ?",
                ("failed" if error else "indexed", error, doc_id, revision),
            )
            if update.rowcount:
                for idx, block in enumerate(blocks):
                    cur = db.execute(
                        "INSERT INTO kb_chunks(doc_id, location, text) VALUES(?, ?, ?)",
                        (doc_id, block.location, block.text),
                    )
                    if idx < len(vectors) and vectors[idx]:
                        db.execute(
                            "INSERT OR REPLACE INTO kb_embeddings(chunk_id, vector) VALUES(?, ?)",
                            (cur.lastrowid, json.dumps(vectors[idx])),
                        )
            row = db.execute(DOC_QUERY + " WHERE d.id = ?", (doc_id,)).fetchone()
        if row is None:
            raise ValueError("文档在解析过程中已被删除。")
        return {**dict(row), "unchanged": False}

    def list_docs(self) -> list[dict]:
        with self.connection() as db:
            return [dict(row) for row in db.execute(DOC_QUERY + " ORDER BY d.id")]

    def get_doc(self, doc_id: int) -> dict | None:
        with self.connection() as db:
            row = db.execute(DOC_QUERY + " WHERE d.id = ?", (doc_id,)).fetchone()
        return dict(row) if row else None

    def get_document_chunks(self, doc_id: int) -> list[dict]:
        """获取指定已索引文档的全部段落，用于全文高亮定位与后台预览。"""
        with self.connection() as db:
            rows = db.execute(SOURCE_QUERY + " AND d.id = ? ORDER BY c.id", (doc_id,)).fetchall()
        return [_with_url(row) for row in rows]

    def delete(self, doc_id: int) -> bool:
        with self.connection() as db:
            return db.execute("DELETE FROM kb_docs WHERE id = ?", (doc_id,)).rowcount == 1

    def get_chunk(self, doc_id: int, chunk_id: int) -> dict | None:
        with self.connection() as db:
            row = db.execute(SOURCE_QUERY + " AND d.id = ? AND c.id = ?", (doc_id, chunk_id)).fetchone()
        return _with_url(row) if row else None

    def search(self, query: str, top_k: int = 5) -> list[dict]:
        with self.connection() as db:
            rows = [_with_url(row) for row in db.execute(SOURCE_QUERY)]
            vec_rows = db.execute("SELECT chunk_id, vector FROM kb_embeddings").fetchall() if self.embedding.enabled else []

        query_vector: list[float] | None = None
        chunk_vectors: dict[int, list[float]] = {}
        if self.embedding.enabled and vec_rows:
            q_vecs = embed_texts([query], self.embedding)
            if q_vecs:
                query_vector = q_vecs[0]
                chunk_vectors = {int(r["chunk_id"]): json.loads(r["vector"]) for r in vec_rows}

        return hybrid_rank(query, rows, query_vector, chunk_vectors, top_k=top_k)
