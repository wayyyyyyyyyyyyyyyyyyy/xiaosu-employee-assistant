"""知识库解析、分块重叠、同义检索、并发换版与模拟内部 API 测试。"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from pathlib import Path
from threading import Event

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from xiaosu.data import internal, kb
from xiaosu.data.extract import extract_passages
from xiaosu.data.kb import KB

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


@pytest.fixture
def library(tmp_path: Path) -> KB:
    storage = KB(tmp_path / "kb.sqlite")
    storage.seed(EXAMPLES)
    return storage


@pytest.mark.parametrize(
    ("question", "filename", "expected"),
    [
        ("员工每年有几天年假？", "员工手册.md", "5 天"),
        ("不好意思问一下，工作满一年的带薪年休假有几天呀？", "员工手册.md", "5 天"),
        ("报销发票需要什么材料？", "员工手册.md", "支付凭证"),
        ("新人入职第一天要做哪些事？", "新人入职指南.md", "人事报到"),
        ("培训报名截止时间是什么？", "培训与晋升管理办法.docx", "两个工作日"),
        ("一线城市出差住宿上限是多少？", "差旅与住宿管理办法.pdf", "650"),
        ("借用投影仪如何归还？", "IT与办公资产借用规范.txt", "遥控器"),
    ],
)
def test_search_all_formats_and_synonyms(library: KB, question: str, filename: str, expected: str):
    hits = library.search(question)
    assert hits, f"期望命中 {filename}，实际为空"
    assert hits[0]["title"] == filename
    assert expected in hits[0]["text"]
    assert library.get_chunk(hits[0]["doc_id"], hits[0]["chunk_id"])["text"] == hits[0]["text"]


@pytest.mark.parametrize(
    "question",
    ["我们公司 CEO 的家庭住址是？", "2030 年的销售目标是多少？", "帮我写一首春天的古诗"],
)
def test_rejects_unrelated_queries(library: KB, question: str):
    assert library.search(question) == []


def test_semantic_overlap_preserves_boundary():
    long_text = "第一条规则非常重要。" * 45 + "关键阈值是满五年每年 10 天年假。" + "补充说明。" * 35
    chunks = extract_passages("制度.txt", long_text.encode("utf-8"))
    assert len(chunks) >= 2
    assert any("10 天年假" in c.text for c in chunks)


def test_incremental_replace_delete_and_full_doc_chunks(tmp_path: Path):
    storage = KB(tmp_path / "case.sqlite")
    name = "夜班补贴.md"
    v1 = "# 夜班补贴\n\n夜班餐补为每晚 20 元。\n\n## 发放时间\n\n次月 10 日随薪发放。".encode()
    v2 = "# 夜班补贴\n\n夜班餐补为每晚 45 元。\n\n## 发放时间\n\n次月 10 日随薪发放。".encode()

    doc = storage.upload(name, v1)
    assert storage.upload(name, v1)["unchanged"] is True
    old_hit = storage.search("夜班补贴是多少")[0]
    assert len(storage.get_document_chunks(doc["id"])) == 2

    replaced = storage.upload(name, v2)
    assert replaced["id"] == doc["id"]
    assert storage.get_chunk(doc["id"], old_hit["chunk_id"]) is None
    assert "45 元" in storage.search("夜班补贴是多少")[0]["text"]

    assert storage.delete(doc["id"]) is True
    assert storage.search("夜班补贴是多少") == []


def test_seed_does_not_resurrect_deleted_doc(library: KB):
    hit = library.search("借用投影仪如何归还")[0]
    deleted_id = hit["doc_id"]
    deleted_title = hit["title"]
    library.delete(deleted_id)
    library.seed(EXAMPLES)
    assert not any(d["filename"] == deleted_title for d in library.list_docs())
    assert not any(h["doc_id"] == deleted_id for h in library.search("借用投影仪如何归还"))


def test_concurrent_revision_prevents_stale_publish(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    storage = KB(tmp_path / "overlap.sqlite")
    parsing, release = Event(), Event()
    original = kb.extract_passages

    def slow_old(name: str, raw: bytes):
        if raw == "旧版夜宵补贴".encode("utf-8"):
            parsing.set()
            assert release.wait(timeout=5)
        return original(name, raw)

    monkeypatch.setattr(kb, "extract_passages", slow_old)
    with ThreadPoolExecutor(max_workers=1) as pool:
        fut = pool.submit(storage.upload, "policy.txt", "旧版夜宵补贴".encode("utf-8"))
        assert parsing.wait(timeout=5)
        try:
            assert storage.list_docs()[0]["status"] == "pending"
            storage.upload("policy.txt", "新版班车时刻".encode("utf-8"))
        finally:
            release.set()
        fut.result()
    assert not storage.search("旧版夜宵补贴")
    assert storage.search("新版班车时刻")[0]["text"] == "新版班车时刻"


def test_internal_apis_with_name_search_and_decimal_totals(monkeypatch: pytest.MonkeyPatch):
    ref_today = date(2026, 12, 3)
    monkeypatch.setattr(internal, "business_today", lambda: ref_today)
    app = FastAPI()
    app.include_router(internal.router)
    with TestClient(app) as cli:
        emps = cli.get("/api/employees", params={"name": "张三"}).json()["rows"]
        assert len(emps) == 1 and emps[0]["id"] == "001"
        assert cli.get("/api/employee/001").json()["dept"] == "研发部"
        assert cli.get("/api/employee/999").status_code == 404

        monday = ref_today - timedelta(days=ref_today.weekday() + 7)
        dates = {"start": monday.isoformat(), "end": (monday + timedelta(days=6)).isoformat()}
        orders = cli.get("/api/orders", params=dates).json()
        assert orders["count"] == 11 and orders["refunded_count"] == 1
        assert orders["net_amount"] == "12340.00"
        att = cli.get("/api/attendance", params={"id": "001", **dates}).json()
        assert att["attended_days"] == 4
