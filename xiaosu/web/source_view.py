"""原文全文定位高亮页面渲染器：展示完整文档所有段落并自动滚动高亮命中片段。"""

from __future__ import annotations

import html


def render_source_page(doc: dict, chunks: list[dict], target_chunk_id: int) -> str:
    """渲染安全转义的全文定位页面，#hit 段落自动高亮并平滑滚动居中。"""
    title = html.escape(str(doc.get("filename") or doc.get("title") or "文档原文"))
    total = len(chunks)
    target_loc = ""
    blocks_html: list[str] = []

    for idx, ch in enumerate(chunks, 1):
        cid = int(ch["chunk_id"])
        loc = html.escape(str(ch.get("location") or f"第 {idx} 段"))
        body = html.escape(str(ch.get("text") or ""))
        if cid == target_chunk_id:
            target_loc = loc
            blocks_html.append(
                f'<section class="chunk active" id="hit">'
                f'<div class="meta"><span class="badge">🎯 当前引用定位</span><span>{loc}</span></div>'
                f'<mark>{body}</mark></section>'
            )
        else:
            blocks_html.append(
                f'<section class="chunk" id="c-{cid}">'
                f'<div class="meta"><span>#{idx} · {loc}</span></div>'
                f'<p>{body}</p></section>'
            )

    sections = "\n".join(blocks_html)
    loc_badge = target_loc or f"段落 #{target_chunk_id}"
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title} · 原文定位</title>
<style>
  body{{margin:0;background:#f8fafc;color:#0f172a;font:15px/1.75 -apple-system,"PingFang SC","Microsoft YaHei",sans-serif}}
  header{{position:sticky;top:0;background:#0f172a;color:#fff;padding:14px 20px;box-shadow:0 2px 10px rgba(15,23,42,.12);z-index:10}}
  .wrap{{max-width:860px;margin:0 auto}}
  header .sub{{font-size:12px;color:#94a3b8;margin-bottom:4px}}
  header h1{{margin:0;font-size:19px;font-weight:650}}
  header .loc{{margin-top:6px;display:inline-block;background:#1d4ed8;color:#fff;font-size:12px;padding:2px 10px;border-radius:999px}}
  main{{padding:24px 20px 64px}}
  .chunk{{background:#fff;border:1px solid #e2e8f0;border-radius:10px;padding:16px 20px;margin-bottom:14px}}
  .chunk.active{{border:2px solid #2563eb;box-shadow:0 6px 20px rgba(37,99,235,.12);background:#eff6ff}}
  .meta{{display:flex;align-items:center;gap:8px;font-size:12px;color:#64748b;margin-bottom:8px}}
  .badge{{background:#2563eb;color:#fff;padding:1px 8px;border-radius:4px;font-weight:600}}
  p,mark{{margin:0;white-space:pre-wrap;word-break:break-word}}
  mark{{background:#fef08a;color:#0f172a;padding:2px 4px;border-radius:4px;display:block}}
</style>
</head>
<body>
<header><div class="wrap">
  <div class="sub">小苏 · 知识库原文全文定位（共 {total} 段）</div>
  <h1>{title}</h1>
  <span class="loc">命中位置：{loc_badge}</span>
</div></header>
<main><div class="wrap">{sections}</div></main>
<script>
  window.addEventListener("DOMContentLoaded",()=>{{
    const el=document.getElementById("hit");
    if(el) el.scrollIntoView({{behavior:"smooth",block:"center"}});
  }});
</script>
</body>
</html>"""
