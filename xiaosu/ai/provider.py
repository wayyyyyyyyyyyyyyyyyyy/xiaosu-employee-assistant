"""OpenAI Chat Completions 兼容流式客户端（适配 DeepSeek、通义、智谱等）。"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from typing import Any

import httpx

from .schemas import Emitter, Payload

_VALID_FINISH = {"stop", "tool_calls", "length", "end_turn", None}


class ProviderError(Exception):
    """对外可展示的模型供应商调用异常。"""

    def __init__(self, message: str, *, retryable: bool = False):
        super().__init__(message)
        self.retryable = retryable


@dataclass
class StreamTurnResponse:
    """单次模型请求聚合后的正文、工具调用与用量统计。"""

    content: str = ""
    tool_calls: list[Payload] = field(default_factory=list)
    usage: Payload | None = None
    finish_reason: str | None = None


class OpenAICompatClient:
    """支持原生流式 Tool-Calling、400 stream_options 降级与指数退避重试的客户端。"""

    def __init__(self, client: httpx.AsyncClient, base_url: str, api_key: str, model: str):
        self.client = client
        self.endpoint = base_url.rstrip("/") + "/chat/completions"
        self.headers = {"Authorization": f"Bearer {api_key}"}
        self.model = model

    async def stream_turn(
        self,
        messages: list[Payload],
        *,
        tools: list[Payload] | None = None,
        emit: Emitter | None = None,
    ) -> StreamTurnResponse:
        include_usage = True
        for attempt in range(2):
            body: dict[str, Any] = {
                "model": self.model,
                "messages": messages,
                "stream": True,
            }
            if include_usage:
                body["stream_options"] = {"include_usage": True}
            if tools:
                body["tools"] = tools
                body["tool_choice"] = "auto"

            started = False
            try:
                async with self.client.stream("POST", self.endpoint, headers=self.headers, json=body) as resp:
                    if resp.status_code in (401, 403):
                        raise ProviderError("模型 API Key 验证失败，请管理员检查密钥与模型访问权限。", retryable=False)
                    if resp.status_code == 400 and include_usage:
                        include_usage = False
                        continue
                    if resp.status_code == 429 or resp.status_code >= 500:
                        if attempt == 0:
                            await asyncio.sleep(0.4)
                            continue
                        raise ProviderError("模型服务当前限流或繁忙，请稍后再试。", retryable=True)
                    if not resp.is_success:
                        raise ProviderError(
                            f"模型服务返回异常状态（HTTP {resp.status_code}），请检查模型名与 Base URL。",
                            retryable=False,
                        )

                    result = StreamTurnResponse()
                    tc_map: dict[int, dict[str, Any]] = {}
                    saw_done = False
                    async for raw_line in resp.aiter_lines():
                        if not raw_line.startswith("data:"):
                            continue
                        data_str = raw_line[5:].strip()
                        if not data_str:
                            continue
                        if data_str == "[DONE]":
                            saw_done = True
                            break
                        event = json.loads(data_str)
                        if event.get("error"):
                            raise ProviderError("模型流式输出被上游中断，请稍后重试。", retryable=True)
                        if event.get("usage"):
                            result.usage = event["usage"]
                        choices = event.get("choices") or []
                        if not choices:
                            continue
                        choice = choices[0]
                        if choice.get("finish_reason"):
                            result.finish_reason = choice["finish_reason"]
                        delta = choice.get("delta") or {}

                        text_part = delta.get("content")
                        if isinstance(text_part, str) and text_part:
                            started = True
                            result.content += text_part
                            if emit is not None and not tc_map:
                                await emit(text_part)

                        for tc_delta in delta.get("tool_calls") or []:
                            started = True
                            idx = int(tc_delta.get("index", 0))
                            slot = tc_map.setdefault(
                                idx,
                                {"id": "", "type": "function", "function": {"name": "", "arguments": ""}},
                            )
                            if tc_delta.get("id"):
                                slot["id"] = tc_delta["id"]
                            fn = tc_delta.get("function") or {}
                            if fn.get("name"):
                                slot["function"]["name"] += fn["name"]
                            if fn.get("arguments"):
                                slot["function"]["arguments"] += fn["arguments"]

                    if not saw_done and result.finish_reason not in {"stop", "tool_calls", "length", "end_turn"}:
                        raise ProviderError("模型流式连接意外断开，未收到完整结束标记。", retryable=True)

                    if tc_map:
                        result.tool_calls = [tc_map[k] for k in sorted(tc_map)]
                    return result
            except httpx.TransportError:
                if attempt == 0 and not started:
                    await asyncio.sleep(0.4)
                    continue
                raise ProviderError("连接模型服务超时或网络中断，请稍后再试。", retryable=True) from None

        raise ProviderError("模型服务暂时不可用，请稍后再试。", retryable=True)

    async def probe(self) -> dict[str, Any]:
        """发送最小连通性探测请求，供管理后台测试配置。"""
        body = {
            "model": self.model,
            "messages": [{"role": "user", "content": "请回复 OK"}],
            "max_tokens": 8,
            "stream": False,
        }
        try:
            resp = await self.client.post(self.endpoint, headers=self.headers, json=body)
        except httpx.TransportError as exc:
            raise ProviderError(f"无法连接到模型端点: {type(exc).__name__}", retryable=True) from None
        if resp.status_code in (401, 403):
            raise ProviderError("API Key 无效或无权限访问该模型。", retryable=False)
        if not resp.is_success:
            raise ProviderError(f"模型端点返回 HTTP {resp.status_code}", retryable=resp.status_code >= 500)
        data = resp.json()
        reply = ((data.get("choices") or [{}])[0].get("message") or {}).get("content", "")
        return {"ok": True, "reply": str(reply).strip(), "usage": data.get("usage")}
