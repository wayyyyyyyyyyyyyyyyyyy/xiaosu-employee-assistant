"""「小苏」标准 MCP Server（stdio 传输），可直接接入 Claude Desktop / Cursor。"""

from __future__ import annotations

import argparse
import asyncio
import json
from datetime import date
from pathlib import Path
from uuid import uuid4

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from mcp.server.fastmcp import FastMCP

from xiaosu.config import load_config
from xiaosu.data import internal
from xiaosu.data.kb import KB
from xiaosu.web.service import AssistantService, IncomingPayload
from xiaosu.web.store import Store

ROOT = Path(__file__).resolve().parents[2]


def create_mcp_server(root_dir: Path | None = None) -> FastMCP:
    """构建并注册全部小苏 MCP 工具实例。"""
    base = root_dir or ROOT
    load_dotenv(base / ".env")
    cfg = load_config(base)
    runtime = base / "runtime"
    runtime.mkdir(parents=True, exist_ok=True)

    kb = KB(runtime / "knowledge.sqlite", embedding=cfg.embedding)
    kb.seed(base / "examples" if (base / "examples").is_dir() else ROOT / "examples")
    mock_api = FastAPI()
    mock_api.include_router(internal.router)
    svc = AssistantService(
        api_app=mock_api,
        kb=kb,
        store=Store(runtime / "history.sqlite"),
        locks=[asyncio.Lock() for _ in range(16)],
        root_dir=base,
    )

    mcp = FastMCP(
        name="xiaosu-assistant",
        instructions="公司内部 AI 助手「小苏」MCP 服务，可检索企业制度知识库、查询员工/考勤/订单数据并执行综合问答。",
    )

    @mcp.tool()
    def search_kb(query: str, top_k: int = 5) -> dict:
        """检索公司员工手册、入职指南、FAQ、差旅与资产借用制度文档。"""
        hits = kb.search(query, top_k=max(1, min(top_k, 10)))
        return {"query": query, "count": len(hits), "hits": hits}

    @mcp.tool()
    def search_employees(name: str = "", dept: str = "") -> dict:
        """按姓名或部门搜索员工编号、职级与入职日期。"""
        return internal.search_employees(name=name or None, dept=dept or None).model_dump(mode="json")

    @mcp.tool()
    def get_employee(employee_id: str) -> dict:
        """按三位员工编号（如 001）查询员工档案详情。"""
        try:
            return internal.get_employee(employee_id).model_dump(mode="json")
        except (HTTPException, ValueError) as exc:
            return {"error": str(exc.detail if isinstance(exc, HTTPException) else exc)}

    @mcp.tool()
    def get_attendance(employee_id: str, start: str, end: str) -> dict:
        """查询员工在 YYYY-MM-DD 起止日期范围内的考勤打卡明细与出勤天数。"""
        try:
            return internal.get_attendance(employee_id, date.fromisoformat(start), date.fromisoformat(end)).model_dump(
                mode="json"
            )
        except (HTTPException, ValueError) as exc:
            return {"error": str(exc.detail if isinstance(exc, HTTPException) else exc)}

    @mcp.tool()
    def get_orders(start: str, end: str) -> dict:
        """查询 YYYY-MM-DD 起止日期范围内的历史订单明细、退款数与净销售额汇总。"""
        try:
            return internal.get_orders(date.fromisoformat(start), date.fromisoformat(end)).model_dump(mode="json")
        except (HTTPException, ValueError) as exc:
            return {"error": str(exc.detail if isinstance(exc, HTTPException) else exc)}

    @mcp.tool()
    async def ask_xiaosu(question: str, model_id: str = "") -> dict:
        """调用小苏完整问答引擎综合回答员工问题（支持知识库引用与工具自主调度）。"""
        msg = IncomingPayload(
            channel="mcp",
            user_id="mcp-client",
            chat_id="stdio",
            event_id=f"mcp-{uuid4().hex}",
            text=question,
        )

        async def _noop(_part: str) -> None:
            return None

        res = await svc.reply(msg, _noop, model_override=model_id.strip() or None)
        return res

    return mcp


def main() -> None:
    parser = argparse.ArgumentParser(description="运行「小苏」MCP Server")
    parser.add_argument("--self-check", action="store_true", help="检查工具注册后退出，不进入 stdio 监听")
    args = parser.parse_args()

    server = create_mcp_server()
    if args.self_check:
        tools = asyncio.run(server.list_tools())
        print(json.dumps({"tools": [t.name for t in tools]}, ensure_ascii=False))
        return
    server.run(transport="stdio")


if __name__ == "__main__":
    main()
