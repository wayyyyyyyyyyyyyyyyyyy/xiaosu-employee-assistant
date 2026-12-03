"""全链路可观测性：Trace Span 记录、安全日志落盘与可选 OTLP/Langfuse 导出。"""

from __future__ import annotations

import base64
import logging
import os
import time
from contextlib import contextmanager
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any, Iterator
from uuid import uuid4

import httpx
from pydantic import BaseModel, Field

log = logging.getLogger("xiaosu.trace")


class TraceSpan(BaseModel):
    """单步执行阶段的耗时与结果摘要。"""

    name: str
    kind: str
    start_ms: float
    duration_ms: float
    status: str = "ok"
    detail: dict[str, Any] = Field(default_factory=dict)


class TraceContext:
    """单轮请求的链路追踪上下文。"""

    def __init__(self, trace_id: str | None = None):
        self.trace_id = trace_id or uuid4().hex[:16]
        self._origin = time.perf_counter()
        self.spans: list[TraceSpan] = []

    def elapsed_ms(self) -> float:
        return round((time.perf_counter() - self._origin) * 1000.0, 2)

    @contextmanager
    def span(self, name: str, kind: str, **detail: Any) -> Iterator[dict[str, Any]]:
        start = self.elapsed_ms()
        meta: dict[str, Any] = dict(detail)
        status = "ok"
        try:
            yield meta
        except Exception as exc:
            status = "error"
            meta["error_type"] = type(exc).__name__
            raise
        finally:
            duration = round(max(0.0, self.elapsed_ms() - start), 2)
            self.spans.append(
                TraceSpan(
                    name=name,
                    kind=kind,
                    start_ms=start,
                    duration_ms=duration,
                    status=status,
                    detail=meta,
                )
            )

    def to_dict(self) -> dict[str, Any]:
        return {
            "trace_id": self.trace_id,
            "total_ms": self.elapsed_ms(),
            "spans": [s.model_dump() for s in self.spans],
        }


def configure_logging(logs_dir: Path, filename: str = "app.log") -> logging.Handler:
    """配置滚动日志文件输出到 logs/，并确保不打印第三方库敏感 HTTP 头。"""
    logs_dir.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(
        logs_dir / filename,
        maxBytes=3_000_000,
        backupCount=3,
        encoding="utf-8",
    )
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    root_logger = logging.getLogger("xiaosu")
    root_logger.setLevel(logging.INFO)
    root_logger.addHandler(handler)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    return handler


async def export_trace_async(
    trace: TraceContext,
    *,
    question: str,
    answer: str,
    model: str,
    status: str,
    tokens: int | None,
) -> None:
    """可选将 Trace 上报至 Langfuse 或 OTLP 收集端，失败不阻塞主链路。"""
    langfuse_pk = os.getenv("LANGFUSE_PUBLIC_KEY", "").strip()
    langfuse_sk = os.getenv("LANGFUSE_SECRET_KEY", "").strip()
    if langfuse_pk and langfuse_sk:
        host = os.getenv("LANGFUSE_HOST", "https://cloud.langfuse.com").rstrip("/")
        auth = base64.b64encode(f"{langfuse_pk}:{langfuse_sk}".encode()).decode()
        batch = {
            "batch": [
                {
                    "id": trace.trace_id,
                    "type": "trace-create",
                    "body": {
                        "id": trace.trace_id,
                        "name": "xiaosu-turn",
                        "input": question[:500],
                        "output": answer[:500],
                        "metadata": {"model": model, "status": status, "tokens": tokens, "spans": len(trace.spans)},
                    },
                }
            ]
        }
        try:
            async with httpx.AsyncClient(timeout=3.0) as client:
                await client.post(
                    f"{host}/api/public/ingestion",
                    headers={"Authorization": f"Basic {auth}"},
                    json=batch,
                )
        except Exception as exc:
            log.debug("Langfuse 导出跳过: %s", type(exc).__name__)

    otlp = os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT", "").strip()
    if otlp:
        try:
            async with httpx.AsyncClient(timeout=2.5) as client:
                await client.post(
                    otlp.rstrip("/") + "/v1/traces",
                    json={"traceId": trace.trace_id, "spans": [s.model_dump() for s in trace.spans]},
                )
        except Exception as exc:
            log.debug("OTLP 导出跳过: %s", type(exc).__name__)
