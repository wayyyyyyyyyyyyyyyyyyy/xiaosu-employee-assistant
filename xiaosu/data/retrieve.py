"""增强中文 BM25 + 领域同义词归一化 + 可选 Embedding 混合检索。"""

from __future__ import annotations

import logging
import math
import re
import unicodedata
from collections import Counter
from typing import Iterable

import httpx

from xiaosu.config import EmbeddingConfig

log = logging.getLogger("xiaosu.retrieve")

_STOP_PHRASES = re.compile(
    r"不好意思|请问一下|请问|我想知道|想问一下|帮我查下|帮我查查|帮我看看|麻烦问下|"
    r"我们公司|贵公司|咱们公司|公司里|公司|员工|同事|自己|是不是|能不能|可不可以|应该|"
    r"有什么|有哪些|有几天|是多少|是哪些|是什么|怎么做|怎么办|怎么|怎样|哪些|什么|"
    r"多少|几天|一般|通常|规定|制度|标准|要求|说明|指南|办法|流程|一下|请|啊|呀|呢|吗|吧|"
    r"[呢吗呀的是了在和与及或？?，,！!。、“”\"'（）()：:]"
)

_SYNONYMS: tuple[tuple[str, str], ...] = (
    ("带薪年休假", "年假"),
    ("年休假", "年假"),
    ("休年假", "年假"),
    ("入职首日", "入职第一天"),
    ("第一天入职", "入职第一天"),
    ("报到当天", "入职第一天"),
    ("打卡", "考勤"),
    ("补打卡", "补卡"),
    ("未打卡", "漏打卡"),
    ("开票信息", "开票抬头"),
    ("发票抬头", "开票抬头"),
    ("报销单", "报销"),
    ("住房标准", "住宿"),
    ("酒店标准", "住宿"),
    ("住宿费", "差旅住宿"),
    ("借投影", "借用投影仪"),
    ("还投影", "归还投影仪"),
    ("参训", "培训报名"),
    ("内推奖", "内推"),
    ("发薪日", "发工资"),
    ("发钱", "发工资"),
)


def normalize_query(text: str) -> str:
    """规范化全半角并替换高频企业行政同义词。"""
    norm = unicodedata.normalize("NFKC", text).lower()
    for src, dst in _SYNONYMS:
        if src in norm:
            norm = norm.replace(src, f" {dst} ")
    return norm


def tokenize(text: str, *, include_unigrams: bool = False) -> list[str]:
    """提取英文数字词与中文双字切片，可选保留有效中文单字提升短词召回。"""
    cleaned = unicodedata.normalize("NFKC", text).lower()
    segments = re.findall(r"[a-z0-9]+|[\u4e00-\u9fff]+", cleaned)
    terms: list[str] = []
    for seg in segments:
        if seg.isascii():
            terms.append(seg)
            continue
        if len(seg) == 1:
            if include_unigrams:
                terms.append(seg)
            continue
        for i in range(len(seg) - 1):
            terms.append(seg[i : i + 2])
        if include_unigrams and len(seg) <= 3:
            terms.extend(seg)
    return terms


def cosine_similarity(a: list[float], b: list[float]) -> float:
    """计算两个向量的余弦相似度。"""
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return dot / (na * nb)


def embed_texts(texts: Iterable[str], cfg: EmbeddingConfig) -> list[list[float]]:
    """调用兼容 /embeddings 端点生成向量；未配置或失败返回空列表。"""
    items = [t[:2000] for t in texts]
    if not items or not cfg.enabled:
        return []
    url = cfg.base_url.rstrip("/") + "/embeddings"
    try:
        resp = httpx.post(
            url,
            headers={"Authorization": f"Bearer {cfg.api_key}"},
            json={"model": cfg.model, "input": items},
            timeout=12.0,
        )
        resp.raise_for_status()
        data = resp.json().get("data") or []
        data.sort(key=lambda item: item.get("index", 0))
        return [list(map(float, item["embedding"])) for item in data if "embedding" in item]
    except Exception as exc:
        log.warning("Embedding 调用失败，自动回退纯 BM25 检索: %s", type(exc).__name__)
        return []


def bm25_rank(query: str, rows: list[dict], top_k: int = 5) -> list[dict]:
    """基于 BM25 + 标题命中加权 + 核心词覆盖门控排序候选段落。"""
    if not rows:
        return []
    normalized = normalize_query(query)
    stripped = _STOP_PHRASES.sub(" ", normalized)
    query_terms = list(dict.fromkeys(tokenize(stripped, include_unigrams=True)))
    if not query_terms:
        query_terms = list(dict.fromkeys(tokenize(normalized, include_unigrams=False)))
    if not query_terms:
        return []

    doc_tokens: list[Counter[str]] = []
    doc_lens: list[int] = []
    df: Counter[str] = Counter()
    for row in rows:
        full_text = f"{row['title']} {row['location']} {row['text']}"
        toks = tokenize(normalize_query(full_text), include_unigrams=True)
        counts = Counter(toks)
        doc_tokens.append(counts)
        doc_lens.append(max(1, len(toks)))
        df.update(set(toks))

    avg_len = sum(doc_lens) / len(doc_lens)
    total_docs = len(rows)
    k1, b = 1.4, 0.45

    idf = {t: math.log((total_docs - df[t] + 0.5) / (df[t] + 0.5) + 1.0) for t in query_terms}
    core_terms = [t for t in query_terms if len(t) >= 2] or query_terms
    core_weight_total = sum(idf[t] for t in core_terms) or 1.0

    scored: list[tuple[float, int, dict]] = []
    for row, counts, d_len in zip(rows, doc_tokens, doc_lens):
        matched_core = [t for t in core_terms if counts[t] > 0]
        if not matched_core:
            continue
        title_terms = {t for t in tokenize(normalize_query(f"{row['title']} {row['location']}")) if len(t) >= 2}
        title_hit = bool(title_terms & set(matched_core))
        coverage = sum(idf[t] for t in matched_core) / core_weight_total

        bm25_score = 0.0
        for term in query_terms:
            tf = counts[term]
            if tf == 0:
                continue
            denom = tf + k1 * (1.0 - b + b * (d_len / avg_len))
            bm25_score += idf[term] * ((tf * (k1 + 1.0)) / denom)

        if title_hit:
            bm25_score += 1.25
        if len(core_terms) >= 4 and len(matched_core) < 2 and not title_hit:
            continue
        if coverage < 0.28 and not title_hit and not (len(matched_core) >= 2 and bm25_score >= 3.2):
            continue
        if bm25_score < 1.15 and coverage < 0.45:
            continue
        scored.append((bm25_score, row["chunk_id"], {**row, "score": round(bm25_score, 4)}))

    scored.sort(key=lambda item: (-item[0], item[1]))
    return [item[2] for item in scored[:top_k]]


def hybrid_rank(
    query: str,
    rows: list[dict],
    query_vector: list[float] | None,
    chunk_vectors: dict[int, list[float]],
    top_k: int = 5,
) -> list[dict]:
    """当存在有效向量时用 RRF 融合 BM25 与向量相似度，否则直走 BM25。"""
    bm25_hits = bm25_rank(query, rows, top_k=max(top_k, 8))
    if not query_vector or not chunk_vectors:
        return bm25_hits[:top_k]

    vec_candidates: list[tuple[float, dict]] = []
    for row in rows:
        vec = chunk_vectors.get(row["chunk_id"])
        if not vec:
            continue
        sim = cosine_similarity(query_vector, vec)
        if sim >= 0.42:
            vec_candidates.append((sim, row))
    vec_candidates.sort(key=lambda item: -item[0])
    vec_hits = [item[1] for item in vec_candidates[: max(top_k, 8)]]

    if not bm25_hits and not vec_hits:
        return []

    rrf_scores: dict[int, float] = {}
    by_id: dict[int, dict] = {}
    for rank_idx, row in enumerate(bm25_hits, 1):
        cid = row["chunk_id"]
        by_id[cid] = row
        rrf_scores[cid] = rrf_scores.get(cid, 0.0) + 1.2 / (50 + rank_idx)
    for rank_idx, row in enumerate(vec_hits, 1):
        cid = row["chunk_id"]
        by_id.setdefault(cid, row)
        rrf_scores[cid] = rrf_scores.get(cid, 0.0) + 1.0 / (50 + rank_idx)

    merged = sorted(rrf_scores.items(), key=lambda kv: -kv[1])[:top_k]
    return [{**by_id[cid], "score": round(score * 100, 3)} for cid, score in merged]
