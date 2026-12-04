"""Web 与 IM 共用的统一问答调度服务。"""

from __future__ import annotations

import asyncio
import logging
import os
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Literal

import httpx
from fastapi import FastAPI
from pydantic import BaseModel, Field, ValidationError

from xiaosu.ai.engine import run_turn
from xiaosu.ai.registry import ModelRegistry
from xiaosu.ai.schemas import Emitter
from xiaosu.config import load_config
from xiaosu.data.kb import KB
from xiaosu.trace import TraceContext, export_trace_async
from .store import Store

CHINA_TZ = timezone(timedelta(hours=8))
log = logging.getLogger("xiaosu.service")


class IncomingPayload(BaseModel):
    """进入共享问答引擎的标准请求。"""

    channel: Literal["feishu", "dingtalk", "web", "mcp"]
    user_id: str = Field(min_length=1, max_length=150)
    chat_id: str = Field(min_length=1, max_length=150)
    event_id: str = Field(min_length=1, max_length=180)
    text: str = Field(min_length=1, max_length=3000)


class DateRangeArgs(BaseModel):
    start: date
    end: date


@dataclass
class AssistantService:
    """协调知识库、模拟内部 HTTP API、模型引擎与对话审计存储。"""

    api_app: FastAPI
    kb: KB
    store: Store
    locks: list[asyncio.Lock]
    root_dir: Path

    def current_model(self) -> str:
        cfg = load_config(self.root_dir)
        saved = self.store.model(cfg.default_model)
        reg = ModelRegistry.from_env()
        return saved if reg.get(saved) is not None else cfg.default_model

    async def execute_tool(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        """在进程内 ASGI 通道上调用模拟内部业务路由或本地知识库。"""
        if name == "current_time":
            now = datetime.now(CHINA_TZ)
            monday = now.date() - timedelta(days=now.date().weekday())
            last_monday = monday - timedelta(days=7)
            return {
                "iso": now.isoformat(timespec="seconds"),
                "date": str(now.date()),
                "weekday": "一二三四五六日"[now.date().weekday()],
                "this_week": {"start": str(monday), "end": str(monday + timedelta(days=6))},
                "last_week": {"start": str(last_monday), "end": str(last_monday + timedelta(days=6))},
                "timezone": "Asia/Shanghai",
            }
        if name == "search_docs":
            query = str(args.get("query") or "")[:1000].strip()
            return {"hits": self.kb.search(query) if query else []}

        if name not in {"search_employees", "employee", "attendance", "orders"}:
            return {"error": f"未注册的内部工具: {name}"}

        params: dict[str, str] = {}
        if name == "search_employees":
            if args.get("name"):
                params["name"] = str(args["name"]).strip()
            if args.get("dept"):
                params["dept"] = str(args["dept"]).strip()
            url = "/api/employees"
        elif name == "employee":
            emp_id = str(args.get("id") or "").strip()
            if not (emp_id.isascii() and emp_id.isdigit() and len(emp_id) <= 12):
                return {"error": "员工编号应为三位数字字符串，例如 001"}
            url = f"/api/employee/{emp_id}"
        else:
            try:
                dr = DateRangeArgs.model_validate(args)
                if not 0 <= (dr.end - dr.start).days <= 92:
                    return {"error": "查询日期跨度应在 93 天以内"}
                params = {"start": str(dr.start), "end": str(dr.end)}
            except ValidationError:
                return {"error": "请提供合法的起止日期 YYYY-MM-DD"}
            if name == "attendance":
                emp_id = str(args.get("id") or "").strip()
                if not (emp_id.isascii() and emp_id.isdigit() and len(emp_id) <= 12):
                    return {"error": "员工编号应为三位数字字符串，例如 001"}
                params["id"] = emp_id
            url = f"/api/{name}"

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.api_app), base_url="http://127.0.0.1") as cli:
            res = await cli.get(url, params=params)
        if res.is_success:
            return res.json()
        return {"error": "未查询到对应业务数据或参数无效", "http_status": res.status_code}

    async def reply(
        self,
        msg: IncomingPayload,
        emit: Emitter,
        status_emit: Emitter | None = None,
        model_override: str | None = None,
    ) -> dict[str, Any]:
        scope = (msg.channel, msg.user_id, msg.chat_id)
        bucket = self.locks[hash(scope) % len(self.locks)]
        async with bucket:
            cached = self.store.cached(scope, msg.event_id)
            if cached is not None:
                if cached.get("text"):
                    await emit(cached["text"])
                return cached

            cfg = load_config(self.root_dir)
            reg = ModelRegistry.from_env()
            model_id = (
                model_override
                if model_override and reg.get(model_override) is not None
                else self.current_model()
            )
            trace = TraceContext()
            try:
                turn = await run_turn(
                    question=msg.text,
                    history=self.store.history(scope),
                    model_id=model_id,
                    runner=self.execute_tool,
                    emit=emit,
                    registry=reg,
                    enable_fallback=cfg.enable_fallback,
                    trace=trace,
                    status_emit=status_emit,
                )
                result = turn.model_dump(mode="json")
            except Exception as exc:
                log.warning("对话服务异常 type=%s", type(exc).__name__)
                fallback_text = "小苏暂时遇到内部异常，请稍后再试。"
                await emit(fallback_text)
                result = {
                    "text": fallback_text,
                    "tools": [],
                    "tokens": None,
                    "prompt_tokens": None,
                    "completion_tokens": None,
                    "cost_cny": 0.0,
                    "citations": [],
                    "status": "error",
                    "model": model_id,
                    "fallback_from": None,
                    "latency_ms": trace.elapsed_ms(),
                    "trace": trace.to_dict(),
                }

            turn_id = self.store.record(scope, msg.event_id, msg.text, result)
            result["turn_id"] = turn_id
            log.info(
                "turn_done id=%d channel=%s status=%s model=%s tools=%s tokens=%s latency_ms=%.1f",
                turn_id,
                msg.channel,
                result["status"],
                result["model"],
                result["tools"],
                result["tokens"],
                result["latency_ms"],
            )
            if os.getenv("LANGFUSE_PUBLIC_KEY") or os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT"):
                asyncio.create_task(
                    export_trace_async(
                        trace,
                        question=msg.text,
                        answer=result["text"],
                        model=result["model"],
                        status=result["status"],
                        tokens=result["tokens"],
                    )
                )
            return result
