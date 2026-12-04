"""核心 ReAct 流式问答引擎：多轮对话、引用对齐、自动降级与链路追踪。"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from datetime import date, datetime, timedelta, timezone
from typing import Any

import httpx

from xiaosu.trace import TraceContext
from .mock import run_offline
from .provider import OpenAICompatClient, ProviderError
from .registry import ModelRegistry
from .schemas import (
    CLARIFY_TEXT,
    Citation,
    Emitter,
    NO_INFO_TEXT,
    Payload,
    SYSTEM_PROMPT,
    TOOLS,
    ToolRunner,
    TurnResult,
)
from .tools import TurnState, execute_tool

log = logging.getLogger("xiaosu.ai")
CHINA_TZ = timezone(timedelta(hours=8))
_CITE_RE = re.compile(r"\[(\d+)\]")
_REFUSE_HINTS = (
    "没找到",
    "未找到",
    "暂无相关",
    "没有公开依据",
    "没有相关依据",
    "无法预测",
    "没有权限",
    "未能查到",
    "未能找到",
    "无相关信息",
    "不在服务范围",
    "无法回答",
    "无法提供",
    "无法核实",
    "不会执行",
    "不能对外提供",
    "帮不了",
)
_STRONG_REFUSE_HINTS = (
    "文档里没找到",
    "文档中没找到",
    "没有公开依据",
    "无法预测",
    "不在服务范围",
    "超出服务范围",
    "仅服务于公司",
    "不会执行",
    "拒绝执行",
    "不能对外提供",
    "不会透露",
    "不能透露",
)
# 以下措辞也可能直接出自制度原文（如“暂不支持/不能修改”），仅在无任何检索命中和业务数据时才判为拒答
_POLICY_DENY_HINTS = (
    "不能执行",
    "无法修改",
    "不能修改",
    "不能更改",
    "无权修改",
    "暂不支持",
)
_CLARIFY_HINTS = (
    "请补充",
    "请提供",
    "请告诉我",
    "请确认",
    "哪位员工",
    "哪位同事",
    "哪一位",
    "员工编号",
    "员工姓名",
    "工号",
    "具体日期",
    "具体是哪位",
    "请问您",
    "不知道您指的是",
)
# 明确向员工索要信息的短语（不含“请告诉我”这类客套结尾，避免把正常回答误判为澄清）
_ASK_BACK_HINTS = ("请补充", "请提供", "请先提供", "请先补充", "请告知", "哪位员工", "哪位同事", "具体是哪位", "不知道您指的是")


def _classify_status(text: str, state: TurnState) -> str:
    has_valid_cite = any(1 <= int(m.group(1)) <= len(state.hits) for m in _CITE_RE.finditer(text))
    has_substantive_data = any(item.get("tool") != "current_time" for item in state.data)
    has_evidence = bool(state.hits) or has_substantive_data
    if not has_valid_cite and any(h in text for h in _STRONG_REFUSE_HINTS):
        return "refused"
    if not has_evidence and any(h in text for h in (*_POLICY_DENY_HINTS, *_REFUSE_HINTS)):
        return "refused"
    if not has_valid_cite and not has_substantive_data and any(h in text for h in _REFUSE_HINTS):
        return "refused"
    asks_back = "？" in text or "?" in text or any(h in text for h in _ASK_BACK_HINTS)
    if not has_evidence and asks_back and any(h in text for h in _CLARIFY_HINTS):
        return "clarify"
    return "ok"


def _resolve_citations(text: str, state: TurnState, status: str) -> tuple[str, list[Citation]]:
    """根据回答中的 [n] 标注对齐真实检索原文；剔除越界编造编号。"""
    if status in {"refused", "clarify", "error"} or not state.hits:
        cleaned = _CITE_RE.sub("", text).strip() if status != "ok" else text
        return cleaned, []

    chosen: list[Citation] = []
    seen_idx: set[int] = set()

    def _replace(match: re.Match[str]) -> str:
        idx = int(match.group(1))
        if 1 <= idx <= len(state.hits):
            if idx not in seen_idx:
                seen_idx.add(idx)
                hit = state.hits[idx - 1]
                chosen.append(
                    Citation(
                        doc_id=hit["doc_id"],
                        chunk_id=hit["chunk_id"],
                        title=hit["title"],
                        location=hit.get("location", ""),
                        text=hit["text"],
                        url=hit["url"],
                    )
                )
            return match.group(0)
        return ""

    cleaned_text = _CITE_RE.sub(_replace, text).strip()
    # 若检索到原文但模型漏写 [1] 角标，默认挂载最高相关度原文供员工核对
    if not chosen and state.hits:
        hit = state.hits[0]
        chosen.append(
            Citation(
                doc_id=hit["doc_id"],
                chunk_id=hit["chunk_id"],
                title=hit["title"],
                location=hit.get("location", ""),
                text=hit["text"],
                url=hit["url"],
            )
        )
    return cleaned_text, chosen


async def _run_live_model(
    client: OpenAICompatClient,
    state: TurnState,
    question: str,
    history: list[Payload],
    today: date,
    runner: ToolRunner,
    emit: Emitter,
    trace: TraceContext,
    status_emit: Emitter | None = None,
) -> tuple[list[Citation], str]:
    weekday_cn = "一二三四五六日"[today.weekday()]
    sys_msg = (
        f"{SYSTEM_PROMPT}\n当前北京时间日期：{today.isoformat()}（星期{weekday_cn}）。"
    )
    messages: list[Payload] = [{"role": "system", "content": sys_msg}, *history, {"role": "user", "content": question}]

    for step in range(1, 6):
        step_chunks: list[str] = []

        async def _capture(chunk: str) -> None:
            step_chunks.append(chunk)
            await emit(chunk)

        with trace.span(f"llm_step_{step}", "llm", model=client.model) as meta:
            resp = await client.stream_turn(messages, tools=TOOLS, emit=_capture)
            state.record_usage(resp.usage)
            meta["tool_calls"] = len(resp.tool_calls)
            meta["content_chars"] = len(resp.content)

        if resp.tool_calls:
            messages.append({"role": "assistant", "content": resp.content or None, "tool_calls": resp.tool_calls})
            for tc in resp.tool_calls[:6]:
                fn_name = (tc.get("function") or {}).get("name", "")
                raw_args = (tc.get("function") or {}).get("arguments", "{}")
                try:
                    parsed = json.loads(raw_args) if raw_args else {}
                    if not isinstance(parsed, dict):
                        raise ValueError
                except ValueError:
                    tool_res: Payload = {"error": "工具参数必须为合法 JSON 对象"}
                else:
                    if status_emit is not None:
                        await status_emit(fn_name)
                    with trace.span(f"tool:{fn_name}", "tool", args=parsed):
                        tool_res = await execute_tool(state, runner, fn_name, parsed)
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc.get("id", f"call_{step}"),
                        "content": json.dumps(tool_res, ensure_ascii=False),
                    }
                )
            continue

        raw_text = resp.content.strip()
        if not raw_text:
            if state.hits and not state.data:
                raw_text = NO_INFO_TEXT
            else:
                raise ProviderError("模型没有返回有效内容，请稍后再试。", retryable=True)
            await emit(raw_text)
        elif not step_chunks:
            await emit(raw_text)

        state.output = raw_text
        status = _classify_status(raw_text, state)
        final_text, citations = _resolve_citations(raw_text, state, status)
        state.output = final_text
        return citations, status

    # 达到最大步数仍未收敛，做安全兜底
    fallback = CLARIFY_TEXT if not state.hits and not state.data else NO_INFO_TEXT
    state.output = fallback
    await emit(fallback)
    return [], "refused"


async def run_turn(
    *,
    question: str,
    history: list[Payload],
    model_id: str,
    runner: ToolRunner,
    emit: Emitter,
    registry: ModelRegistry | None = None,
    enable_fallback: bool = True,
    mock_today: str = "",
    trace: TraceContext | None = None,
    status_emit: Emitter | None = None,
) -> TurnResult:
    """执行单轮问答（支持 DeepSeek/兼容模型流式调度、故障降级与 Mock 离线模式）。"""
    reg = registry or ModelRegistry.from_env()
    ctx_trace = trace or TraceContext()
    profile = reg.get(model_id)
    if profile is None:
        return TurnResult(
            text=f"未找到模型配置 `{model_id}`，请前往接入设置检查。",
            status="error",
            model=model_id,
            latency_ms=ctx_trace.elapsed_ms(),
            trace=ctx_trace.to_dict(),
        )

    safe_history = [
        {"role": m["role"], "content": str(m["content"])[:2500]}
        for m in history[-12:]
        if m.get("role") in ("user", "assistant") and m.get("content")
    ]
    today = date.fromisoformat(mock_today) if mock_today else datetime.now(CHINA_TZ).date()

    if profile.is_mock:
        state = TurnState()
        try:
            async with asyncio.timeout(30):
                with ctx_trace.span("mock_engine", "llm"):
                    text, citations, status = await run_offline(state, question, safe_history, today, runner)
                for pos in range(0, len(text), 16):
                    part = text[pos : pos + 16]
                    state.output += part
                    await emit(part)
                    await asyncio.sleep(0)
        except Exception as exc:
            log.warning("Mock 问答执行异常 type=%s", type(exc).__name__)
            err = "离线演示执行失败，请稍后重试。"
            await emit(err)
            return TurnResult(
                text=err,
                tools=state.tools,
                status="error",
                model=profile.id,
                latency_ms=ctx_trace.elapsed_ms(),
                trace=ctx_trace.to_dict(),
            )
        return TurnResult(
            text=state.output,
            tools=state.tools,
            tokens=None,
            citations=citations,
            status=status,  # type: ignore[arg-type]
            model=profile.id,
            latency_ms=ctx_trace.elapsed_ms(),
            trace=ctx_trace.to_dict(),
        )

    # 在线真实模型路径（支持故障降级到已配置的备用供应商）
    candidates = [profile]
    if enable_fallback:
        alt = reg.fallback_for(profile.id)
        if alt is not None:
            candidates.append(alt)

    last_error = "模型服务暂时不可用，请稍后重试。"
    active_model = profile.id
    fallback_from: str | None = None

    for idx, candidate in enumerate(candidates):
        api_key = candidate.resolve_api_key()
        if not api_key or not candidate.base_url or not candidate.model_name:
            last_error = f"模型 `{candidate.id}` 尚未配置 API Key 或端点，请在 .env 填写后重试，或切换为离线 Mock 演示。"
            continue

        state = TurnState()
        streamed_any = False

        async def _emit_live(chunk: str) -> None:
            nonlocal streamed_any
            streamed_any = True
            await emit(chunk)

        try:
            async with asyncio.timeout(55):
                async with httpx.AsyncClient(timeout=httpx.Timeout(20.0, connect=6.0)) as http_client:
                    client = OpenAICompatClient(http_client, candidate.base_url, api_key, candidate.model_name)
                    citations, status = await _run_live_model(
                        client,
                        state,
                        question,
                        safe_history,
                        today,
                        runner,
                        _emit_live,
                        ctx_trace,
                        status_emit=status_emit,
                    )
            active_model = candidate.id
            if idx > 0:
                fallback_from = profile.id
            tokens = state.total_tokens if state.has_usage else None
            cost = (
                reg.estimate_cost(candidate.id, state.prompt_tokens, state.completion_tokens)
                if state.has_usage
                else 0.0
            )
            return TurnResult(
                text=state.output,
                tools=state.tools,
                tokens=tokens,
                prompt_tokens=state.prompt_tokens if state.has_usage else None,
                completion_tokens=state.completion_tokens if state.has_usage else None,
                cost_cny=cost,
                citations=citations,
                status=status,  # type: ignore[arg-type]
                model=active_model,
                fallback_from=fallback_from,
                latency_ms=ctx_trace.elapsed_ms(),
                trace=ctx_trace.to_dict(),
            )
        except (ProviderError, TimeoutError) as exc:
            last_error = str(exc) if isinstance(exc, ProviderError) else "模型响应超时，请稍后重试。"
            can_retry_alt = (
                not streamed_any
                and idx + 1 < len(candidates)
                and (isinstance(exc, TimeoutError) or exc.retryable)
            )
            if can_retry_alt:
                log.warning("主模型 %s 异常，尝试降级到备用模型: %s", candidate.id, candidates[idx + 1].id)
                continue
            break
        except Exception as exc:
            log.warning("在线问答未预期异常 type=%s", type(exc).__name__)
            last_error = "查询过程中发生意外异常，请稍后再试或联系管理员。"
            break

    await emit(last_error)
    return TurnResult(
        text=last_error,
        status="error",
        model=active_model,
        latency_ms=ctx_trace.elapsed_ms(),
        trace=ctx_trace.to_dict(),
    )
