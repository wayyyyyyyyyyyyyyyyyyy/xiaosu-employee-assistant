"""FastAPI 应用入口：知识库管理、流式调试、多维日志、模型连通性探测与 IM 内部桥接。"""

from __future__ import annotations

import asyncio
import hmac
import json
import os
import secrets
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
from fastapi import Depends, FastAPI, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, StreamingResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from xiaosu.ai.provider import OpenAICompatClient, ProviderError
from xiaosu.ai.registry import ModelRegistry
from xiaosu.config import load_config
from xiaosu.data.internal import router as internal_api_router
from xiaosu.data.kb import KB
from xiaosu.im.supervisor import IMSupervisor
from xiaosu.trace import configure_logging
from .service import AssistantService, IncomingPayload
from .source_view import render_source_page
from .store import Store

ROOT = Path(__file__).resolve().parents[2]
STATIC_DIR = Path(__file__).with_name("static")
basic_auth = HTTPBasic(auto_error=False)


def require_admin(request: Request, credentials: HTTPBasicCredentials | None = Depends(basic_auth)) -> None:
    password = os.getenv("ADMIN_PASSWORD", "").strip()
    demo_public = os.getenv("DEMO_PUBLIC", "").strip().lower() in {"1", "true", "yes"}
    if password:
        ok = (
            credentials is not None
            and hmac.compare_digest(credentials.username, "admin")
            and hmac.compare_digest(credentials.password.encode(), password.encode())
        )
        if not ok:
            raise HTTPException(401, "请使用管理员账号登录", headers={"WWW-Authenticate": "Basic"})
    elif not demo_public and request.url.hostname not in {"localhost", "127.0.0.1", "::1", "testserver"}:
        raise HTTPException(403, "管理后台仅对本机开放，公网访问请先配置 ADMIN_PASSWORD")

    origin = request.headers.get("origin")
    if origin:
        proto = request.headers.get("x-forwarded-proto", request.url.scheme).split(",")[0].strip()
        host_hdr = request.headers.get("host", request.url.netloc).strip()
        allowed = {str(request.base_url).rstrip("/"), f"{proto}://{host_hdr}"}
        if origin.rstrip("/") not in allowed:
            raise HTTPException(403, "跨来源的管理操作已被拒绝")


def require_bridge(request: Request) -> None:
    incoming = request.headers.get("X-Bridge-Token", "")
    expected = str(request.app.state.bridge_token)
    if not incoming or not hmac.compare_digest(incoming.encode(), expected.encode()):
        raise HTTPException(403, "内部桥接令牌验证失败")


class ModelChoice(BaseModel):
    model: str = Field(min_length=1, max_length=120)


class IMStatusUpdate(BaseModel):
    channel: str = Field(default="feishu", pattern="^(feishu|dingtalk)$")
    connected: bool
    detail: str = Field(max_length=500)


class ModelTestRequest(BaseModel):
    model: str | None = Field(default=None, max_length=120)


def create_app(root: Path | None = None, enable_bridge: bool = True) -> FastAPI:
    base = root or ROOT

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        cfg = load_config(base)
        runtime_dir, logs_dir = base / "runtime", base / "logs"
        runtime_dir.mkdir(parents=True, exist_ok=True)
        log_handler = configure_logging(logs_dir, "app.log")

        kb = KB(runtime_dir / "knowledge.sqlite", embedding=cfg.embedding)
        kb.seed(ROOT / "examples")
        mock_api = FastAPI()
        mock_api.include_router(internal_api_router)

        store = Store(runtime_dir / "history.sqlite")
        token = os.getenv("BRIDGE_TOKEN", "").strip() or secrets.token_urlsafe(32)
        supervisor = IMSupervisor(root_dir=ROOT, logs_dir=logs_dir, bridge_token=token)

        app.state.svc = AssistantService(
            api_app=mock_api,
            kb=kb,
            store=store,
            locks=[asyncio.Lock() for _ in range(64)],
            root_dir=base,
        )
        app.state.bridge_token = token
        app.state.supervisor = supervisor
        if enable_bridge:
            supervisor.start()
        try:
            yield
        finally:
            supervisor.stop()
            import logging

            logging.getLogger("xiaosu").removeHandler(log_handler)
            log_handler.close()

    app = FastAPI(title="小苏 · 公司内部 AI 助手", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
    guard = [Depends(require_admin)]
    app.include_router(internal_api_router, dependencies=guard)

    @app.get("/healthz")
    def healthz():
        return {"status": "ok"}

    @app.get("/", dependencies=guard)
    def home():
        return FileResponse(STATIC_DIR / "index.html")

    @app.get("/admin/stats", dependencies=guard)
    def admin_stats():
        svc: AssistantService = app.state.svc
        docs = svc.kb.list_docs()
        stats = svc.store.stats()
        stats["doc_count"] = len(docs)
        stats["indexed_docs"] = sum(1 for d in docs if d["status"] == "indexed")
        stats["chunk_count"] = sum(int(d.get("chunk_count") or 0) for d in docs)
        stats["im"] = app.state.supervisor.snapshot()
        return stats

    @app.get("/admin/docs", dependencies=guard)
    def list_docs():
        return app.state.svc.kb.list_docs()

    @app.get("/admin/docs/{doc_id}/chunks", dependencies=guard)
    def doc_chunks(doc_id: int):
        doc = app.state.svc.kb.get_doc(doc_id)
        if not doc:
            raise HTTPException(404, "未找到该文档")
        return {"doc": doc, "chunks": app.state.svc.kb.get_document_chunks(doc_id)}

    @app.post("/admin/docs", dependencies=guard)
    async def upload_doc(file: UploadFile = File(...)):
        data = await file.read(12 * 1024 * 1024 + 1)
        if len(data) > 12 * 1024 * 1024:
            raise HTTPException(413, "单份文档大小不能超过 12 MB")
        try:
            return await asyncio.to_thread(app.state.svc.kb.upload, file.filename or "", data)
        except (ValueError, OSError) as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.delete("/admin/docs/{doc_id}", dependencies=guard)
    def delete_doc(doc_id: int):
        return {"ok": app.state.svc.kb.delete(doc_id)}

    @app.get("/source/{doc_id}/{chunk_id}", response_class=HTMLResponse)
    def view_source(doc_id: int, chunk_id: int):
        kb: KB = app.state.svc.kb
        chunk = kb.get_chunk(doc_id, chunk_id)
        doc = kb.get_doc(doc_id)
        if not chunk or not doc:
            raise HTTPException(404, "对应的原文版本已更新或已删除，请重新提问以获取最新条款。")
        chunks = kb.get_document_chunks(doc_id)
        return render_source_page(doc, chunks, chunk_id)

    @app.get("/admin/logs", dependencies=guard)
    def list_logs(
        channel: str = Query(default="", max_length=30),
        status: str = Query(default="", max_length=30),
        tool: str = Query(default="", max_length=20),
        query: str = Query(default="", max_length=120),
        limit: int = Query(default=200, ge=1, le=500),
    ):
        return app.state.svc.store.logs(channel=channel, status=status, tool=tool, query=query, limit=limit)

    @app.get("/admin/logs/{turn_id}", dependencies=guard)
    def log_detail(turn_id: int):
        item = app.state.svc.store.get_turn(turn_id)
        if not item:
            raise HTTPException(404, "未找到该对话日志")
        return item

    @app.get("/admin/settings", dependencies=guard)
    def get_settings():
        reg = ModelRegistry.from_env()
        models = reg.list_models()
        im_snap = app.state.supervisor.snapshot()
        return {
            "model": app.state.svc.current_model(),
            "models": models,
            "connected": any(v["connected"] for v in im_snap.values()),
            "im": im_snap,
            "enable_fallback": load_config(base).enable_fallback,
        }

    @app.post("/admin/settings", dependencies=guard)
    def set_model(choice: ModelChoice):
        reg = ModelRegistry.from_env()
        if reg.get(choice.model) is None:
            raise HTTPException(400, f"未知模型 ID: {choice.model}")
        app.state.svc.store.set_model(choice.model)
        return get_settings()

    @app.post("/admin/settings/test", dependencies=guard)
    async def test_model_connection(body: ModelTestRequest):
        target = body.model or app.state.svc.current_model()
        profile = ModelRegistry.from_env().get(target)
        if profile is None:
            raise HTTPException(400, f"未知模型: {target}")
        if profile.is_mock:
            return {"ok": True, "model": profile.id, "reply": "本地 Mock 引擎就绪"}
        api_key = profile.resolve_api_key()
        if not api_key or not profile.base_url or not profile.model_name:
            raise HTTPException(400, f"模型 {profile.id} 未在 .env 中配置 API Key 或端点")
        try:
            async with httpx.AsyncClient(timeout=12.0) as cli:
                res = await OpenAICompatClient(cli, profile.base_url, api_key, profile.model_name).probe()
            return {"ok": True, "model": profile.id, **res}
        except ProviderError as exc:
            raise HTTPException(502, str(exc)) from exc

    @app.post("/internal/im/status", dependencies=[Depends(require_bridge)])
    def update_im_status(health: IMStatusUpdate):
        app.state.supervisor.update_status(health.channel, health.connected, health.detail)
        return {"ok": True}

    @app.post("/internal/im", dependencies=[Depends(require_bridge)])
    async def handle_im_message(msg: IncomingPayload):
        if msg.channel not in {"feishu", "dingtalk"}:
            raise HTTPException(400, "内部 IM 接口仅接收 feishu 或 dingtalk 渠道")

        async def _quiet(_chunk: str) -> None:
            return None

        return await app.state.svc.reply(msg, _quiet)

    @app.post("/admin/chat", dependencies=guard)
    async def admin_chat(msg: IncomingPayload):
        if msg.channel != "web":
            raise HTTPException(400, "网页调试入口仅限 web 渠道")

        async def _stream():
            queue: asyncio.Queue[dict | None] = asyncio.Queue()

            async def _emit(token: str) -> None:
                await queue.put({"delta": token})

            async def _status(tool_name: str) -> None:
                await queue.put({"status": tool_name})

            async def _worker() -> None:
                try:
                    final = await app.state.svc.reply(msg, _emit, status_emit=_status)
                    await queue.put({"final": final})
                finally:
                    await queue.put(None)

            task = asyncio.create_task(_worker())
            try:
                while (ev := await queue.get()) is not None:
                    yield json.dumps(ev, ensure_ascii=False) + "\n"
            finally:
                await task

        return StreamingResponse(_stream(), media_type="application/x-ndjson", headers={"Cache-Control": "no-store"})

    return app


app = create_app()
