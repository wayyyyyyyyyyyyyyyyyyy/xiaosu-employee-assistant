"""多格式文档解析与语义边界重叠分块（支持 MD、TXT、DOCX、PDF）。"""

from __future__ import annotations

import re
from io import BytesIO
from pathlib import Path

from docx import Document
from pypdf import PdfReader

from .models import Passage

FORMATS = {".md", ".txt", ".docx", ".pdf"}
CHUNK_SIZE = 450
CHUNK_OVERLAP = 80
_SENTENCE_SPLIT = re.compile(r"(?<=[。！？；\n])")


def _split_semantic(text: str, max_len: int = CHUNK_SIZE, overlap: int = CHUNK_OVERLAP) -> list[str]:
    """按句号/换行边界切分长文本，并保留重叠窗口防止跨段条件被截断。"""
    cleaned = text.strip()
    if not cleaned:
        return []
    if len(cleaned) <= max_len:
        return [cleaned]

    units = [u for u in _SENTENCE_SPLIT.split(cleaned) if u.strip()]
    chunks: list[str] = []
    current = ""
    for unit in units:
        if len(unit) > max_len:
            if current.strip():
                chunks.append(current.strip())
                current = ""
            step = max(1, max_len - overlap)
            for start in range(0, len(unit), step):
                part = unit[start : start + max_len].strip()
                if part:
                    chunks.append(part)
            continue

        if len(current) + len(unit) <= max_len:
            current += unit
        else:
            if current.strip():
                chunks.append(current.strip())
            tail = current[-overlap:] if overlap > 0 and len(current) > overlap else ""
            current = (tail + unit) if len(tail) + len(unit) <= max_len else unit

    if current.strip():
        chunks.append(current.strip())
    return chunks


def _extract_markdown_or_text(raw: bytes, is_markdown: bool) -> list[Passage]:
    text = raw.decode("utf-8-sig").replace("\r\n", "\n")
    blocks: list[Passage] = []
    heading = ""
    paragraph = 0

    for block in re.split(r"\n\s*\n", text):
        body: list[str] = []
        for line in block.splitlines():
            if is_markdown and re.match(r"^#{1,6}\s+", line):
                if body:
                    paragraph += 1
                    loc = f"{heading} · 第 {paragraph} 段".strip(" ·")
                    blocks.append(Passage(location=loc, text="\n".join(body)))
                    body.clear()
                heading = line.lstrip("# ").strip()
            elif line.strip():
                body.append(line.strip())
        if body:
            paragraph += 1
            loc = f"{heading} · 第 {paragraph} 段".strip(" ·")
            blocks.append(Passage(location=loc, text="\n".join(body)))
    return blocks


def _extract_pdf(raw: bytes) -> list[Passage]:
    blocks: list[Passage] = []
    reader = PdfReader(BytesIO(raw))
    for page_no, page in enumerate(reader.pages, 1):
        text = (page.extract_text() or "").strip()
        if text:
            blocks.append(Passage(location=f"第 {page_no} 页", text=text))
    return blocks


def _extract_docx(raw: bytes) -> list[Passage]:
    doc = Document(BytesIO(raw))
    blocks: list[Passage] = []
    heading = ""
    para_idx = 0
    for p in doc.paragraphs:
        txt = p.text.strip()
        if not txt:
            continue
        style_name = (getattr(p.style, "name", "") or "").lower()
        if "heading" in style_name or style_name.startswith("标题"):
            heading = txt
            continue
        para_idx += 1
        loc = f"{heading} · 第 {para_idx} 段".strip(" ·")
        blocks.append(Passage(location=loc, text=txt))

    for table_no, table in enumerate(doc.tables, 1):
        for row_no, row in enumerate(table.rows, 1):
            cells = [cell.text.strip().replace("\n", " ") for cell in row.cells]
            row_text = " ｜ ".join(c for c in cells if c)
            if row_text:
                blocks.append(Passage(location=f"表 {table_no} 第 {row_no} 行", text=row_text))
    return blocks


def extract_passages(filename: str, content: bytes) -> list[Passage]:
    """解析文件内容为带语义定位的可引用段落列表。"""
    suffix = Path(filename).suffix.lower()
    if suffix in {".md", ".txt"}:
        blocks = _extract_markdown_or_text(content, is_markdown=(suffix == ".md"))
    elif suffix == ".pdf":
        blocks = _extract_pdf(content)
    elif suffix == ".docx":
        blocks = _extract_docx(content)
    else:
        raise ValueError("仅支持 Markdown (.md)、TXT、Word (.docx) 与文本型 PDF 文件。")

    result: list[Passage] = []
    for block in blocks:
        parts = _split_semantic(block.text)
        for idx, part in enumerate(parts, 1):
            label = block.location if len(parts) == 1 else f"{block.location} · 片段 {idx}"
            result.append(Passage(location=label, text=part))

    if not result:
        raise ValueError("未提取到有效正文；若是扫描图片型 PDF，请先 OCR 转换后再上传。")
    return result
