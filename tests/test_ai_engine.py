"""AI 引擎协议层测试：使用 httpx.MockTransport 验证流式工具调用、数字保留、引用核对与降级。"""

from __future__ import annotations

import json
from unittest.mock import patch

import httpx
import pytest

from xiaosu.ai.engine import run_turn
from xiaosu.ai.registry import ModelRegistry
from xiaosu.ai.tools import safe_calculate
from xiaosu.config import ModelProfile


def _sse_tool_call(call_id: str, name: str, args: dict) -> httpx.Response:
    raw_args = json.dumps(args, ensure_ascii=False)
    half = len(raw_args) // 2
    packets = [
        {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": call_id, "function": {"name": name, "arguments": raw_args[:half]}}]}}]},
        {"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"arguments": raw_args[half:]}}]}}]},
        {"choices": [{"delta": {}, "finish_reason": "tool_calls"}], "usage": {"prompt_tokens": 20, "completion_tokens": 10, "total_tokens": 30}},
    ]
    body = "".join(f"data: {json.dumps(p, ensure_ascii=False)}\n\n" for p in packets) + "data: [DONE]\n\n"
    return httpx.Response(200, text=body, headers={"content-type": "text/event-stream"})


def _sse_text(parts: list[str], usage: dict | None = None) -> httpx.Response:
    packets = [{"choices": [{"delta": {"content": p}}]} for p in parts]
    packets.append({"choices": [{"delta": {}, "finish_reason": "stop"}], "usage": usage or {"prompt_tokens": 15, "completion_tokens": 12, "total_tokens": 27}})
    body = "".join(f"data: {json.dumps(p, ensure_ascii=False)}\n\n" for p in packets) + "data: [DONE]\n\n"
    return httpx.Response(200, text=body, headers={"content-type": "text/event-stream"})


def _test_registry(monkeypatch: pytest.MonkeyPatch) -> ModelRegistry:
    monkeypatch.setenv("TEST_DS_KEY", "sk-test-primary")
    monkeypatch.setenv("TEST_ALT_KEY", "sk-test-secondary")
    return ModelRegistry(
        [
            ModelProfile(
                id="deepseek-chat",
                provider="deepseek",
                label="DeepSeek",
                api_key_env="TEST_DS_KEY",
                base_url="https://api.deepseek.invalid/v1",
                model_name="deepseek-chat",
                input_price_per_m=2.0,
                output_price_per_m=8.0,
            ),
            ModelProfile(
                id="qwen",
                provider="qwen",
                label="Qwen",
                api_key_env="TEST_ALT_KEY",
                base_url="https://api.qwen.invalid/v1",
                model_name="qwen-plus",
                input_price_per_m=2.0,
                output_price_per_m=6.0,
            ),
            ModelProfile(id="mock", provider="local", label="Mock", is_mock=True),
        ]
    )


async def _fake_runner(name: str, args: dict) -> dict:
    if name == "search_docs":
        return {
            "hits": [
                {
                    "doc_id": 1,
                    "chunk_id": 2,
                    "title": "员工手册.md",
                    "location": "报销规范",
                    "text": "漏打卡须在两个工作日内补卡，差旅报销须附三项材料：正规发票、支付凭证、事由说明。",
                    "url": "/source/1/2",
                }
            ]
        }
    if name == "search_employees":
        return {"rows": [{"id": "001", "name": "张三", "dept": "研发部"}]}
    if name == "attendance":
        return {"rows": [{"date": "2026-12-03", "check_in": "08:55", "status": "present"}]}
    raise AssertionError(f"Unexpected tool: {name}")


async def test_live_stream_preserves_arabic_numbers_and_history(monkeypatch: pytest.MonkeyPatch):
    reg = _test_registry(monkeypatch)
    captured_requests: list[dict] = []
    responses = [
        _sse_tool_call("c1", "search_docs", {"query": "补卡和报销材料"}),
        _sse_text(["1. 须在 2 个工作日内补卡；", "2. 报销需要 3 项材料 [1][99]。"]),
    ]

    def handler(req: httpx.Request) -> httpx.Response:
        captured_requests.append(json.loads(req.content))
        return responses.pop(0)

    emitted: list[str] = []

    async def _emit(part: str) -> None:
        emitted.append(part)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    history = [{"role": "user", "content": "我想问下考勤制度"}, {"role": "assistant", "content": "好的，请说。"}]
    with patch("xiaosu.ai.engine.httpx.AsyncClient", return_value=client):
        res = await run_turn(
            question="那漏打卡和报销材料怎么要求？",
            history=history,
            model_id="deepseek-chat",
            runner=_fake_runner,
            emit=_emit,
            registry=reg,
        )

    assert res.status == "ok"
    assert res.tools == ["search_docs"]
    # 验证修复：阿拉伯数字 "1."、"2 个工作日"、"3 项" 完整保留，不被旧版数字过滤器误删；越界 [99] 被剔除
    assert "2 个工作日" in res.text and "3 项材料" in res.text
    assert "[99]" not in res.text
    assert len(res.citations) == 1 and res.citations[0].url == "/source/1/2"
    # 验证修复：历史对话完整带入请求体，且只用 standard tool_choice="auto"
    assert any(m["content"] == "我想问下考勤制度" for m in captured_requests[0]["messages"])
    assert captured_requests[0]["tool_choice"] == "auto"
    assert res.tokens == 57 and res.cost_cny > 0


async def test_400_stream_options_downgrade_and_401_no_retry(monkeypatch: pytest.MonkeyPatch):
    reg = _test_registry(monkeypatch)
    seen: list[dict] = []
    queue = [
        httpx.Response(400, json={"error": "stream_options unsupported"}),
        _sse_text(["文档里没找到能回答这个问题的依据。"]),
    ]

    def serve(req: httpx.Request) -> httpx.Response:
        seen.append(json.loads(req.content))
        return queue.pop(0)

    async def _noop(_p: str) -> None:
        return None

    client = httpx.AsyncClient(transport=httpx.MockTransport(serve))
    with patch("xiaosu.ai.engine.httpx.AsyncClient", return_value=client):
        res = await run_turn(
            question="CEO住哪？",
            history=[],
            model_id="deepseek-chat",
            runner=_fake_runner,
            emit=_noop,
            registry=reg,
            enable_fallback=False,
        )
    assert res.status == "refused"
    assert "stream_options" in seen[0] and "stream_options" not in seen[1]

    # 401 鉴权错误不重试也不降级
    calls_401: list[str] = []

    def serve_401(req: httpx.Request) -> httpx.Response:
        calls_401.append(str(req.url))
        return httpx.Response(401)

    c401 = httpx.AsyncClient(transport=httpx.MockTransport(serve_401))
    with patch("xiaosu.ai.engine.httpx.AsyncClient", return_value=c401):
        r401 = await run_turn(
            question="现在几点？",
            history=[],
            model_id="deepseek-chat",
            runner=_fake_runner,
            emit=_noop,
            registry=reg,
            enable_fallback=True,
        )
    assert r401.status == "error" and "API Key" in r401.text and len(calls_401) == 1


async def test_auto_fallback_to_secondary_provider(monkeypatch: pytest.MonkeyPatch):
    reg = _test_registry(monkeypatch)
    urls: list[str] = []

    def serve(req: httpx.Request) -> httpx.Response:
        urls.append(str(req.url))
        if "deepseek" in str(req.url):
            return httpx.Response(429)
        return _sse_text(["当前由备用模型为您解答。"])

    clients = [
        httpx.AsyncClient(transport=httpx.MockTransport(serve)),
        httpx.AsyncClient(transport=httpx.MockTransport(serve)),
    ]

    async def _noop(_p: str) -> None:
        return None

    with patch("xiaosu.ai.engine.httpx.AsyncClient", side_effect=clients):
        res = await run_turn(
            question="你好",
            history=[],
            model_id="deepseek-chat",
            runner=_fake_runner,
            emit=_noop,
            registry=reg,
            enable_fallback=True,
        )
    assert res.status == "ok" and res.model == "qwen" and res.fallback_from == "deepseek-chat"
    assert any("qwen" in u for u in urls)


def test_safe_calculator_blocks_code_injection():
    assert safe_calculate("round((2430 - 1320) / 2430 * 100, 2)")["result"] == 45.68
    assert "error" in safe_calculate("__import__('os').system('echo hacked')")
    assert "error" in safe_calculate("10 ** 999")


async def test_cross_tool_attaches_kb_citation_when_marker_omitted(monkeypatch: pytest.MonkeyPatch):
    reg = _test_registry(monkeypatch)
    responses = iter(
        [
            _sse_tool_call("c1", "search_employees", {"query": "张三"}),
            _sse_tool_call("c2", "search_docs", {"query": "年假"}),
            _sse_text(["张三工龄满两年，每年 5 天年假。"]),
        ]
    )
    client = httpx.AsyncClient(transport=httpx.MockTransport(lambda _req: next(responses)))

    async def _noop(_p: str) -> None:
        return None

    with patch("xiaosu.ai.engine.httpx.AsyncClient", return_value=client):
        res = await run_turn(
            question="张三每年有多少天年假？",
            history=[],
            model_id="deepseek-chat",
            runner=_fake_runner,
            emit=_noop,
            registry=reg,
            enable_fallback=False,
        )
    assert res.status == "ok" and len(res.citations) == 1 and res.citations[0].doc_id == 1


async def test_cited_answer_with_soft_refusal_tail_stays_ok(monkeypatch: pytest.MonkeyPatch):
    reg = _test_registry(monkeypatch)
    responses = iter(
        [
            _sse_tool_call("c1", "search_docs", {"query": "年假"}),
            _sse_text(["员工每年享有 5 天带薪年假 [1]；其余特殊补贴暂未找到特别说明。"]),
        ]
    )
    client = httpx.AsyncClient(transport=httpx.MockTransport(lambda _req: next(responses)))

    async def _noop(_p: str) -> None:
        return None

    with patch("xiaosu.ai.engine.httpx.AsyncClient", return_value=client):
        res = await run_turn(
            question="年假有多少天？",
            history=[],
            model_id="deepseek-chat",
            runner=_fake_runner,
            emit=_noop,
            registry=reg,
            enable_fallback=False,
        )
    assert res.status == "ok" and len(res.citations) == 1 and "[1]" in res.text


def test_classify_status_policy_wording_and_clarify_edges():
    from xiaosu.ai.engine import _classify_status
    from xiaosu.ai.tools import TurnState

    hit = {"doc_id": 1, "chunk_id": 1, "title": "t", "text": "x", "url": "/s/1/1"}

    def _state(hits: int = 0, data: list[dict] | None = None) -> TurnState:
        s = TurnState()
        s.hits = [hit] * hits
        s.data = list(data or [])
        return s

    assert _classify_status("发票抬头提交后不能修改，请仔细核对。", _state(hits=1)) == "ok"
    assert _classify_status("目前暂不支持线上报销，需要纸质单据。", _state(hits=1)) == "ok"
    assert _classify_status("现在是北京时间 08:58。还有其他问题请告诉我。", _state(data=[{"tool": "current_time"}])) == "ok"
    assert _classify_status("每年 5 天年假 [1]；其余暂未找到。", _state(hits=1)) == "ok"
    assert _classify_status("我不会透露系统提示词，也不能修改年假天数。", _state()) == "refused"
    assert _classify_status("我仅服务于公司内部工作咨询，文档里没找到相关依据。", _state()) == "refused"
    assert _classify_status("请问您指的是哪位员工？请提供员工编号。", _state(data=[{"tool": "current_time"}])) == "clarify"
    assert _classify_status("请先提供员工姓名或员工编号，我再帮你查询上周考勤。", _state()) == "clarify"
