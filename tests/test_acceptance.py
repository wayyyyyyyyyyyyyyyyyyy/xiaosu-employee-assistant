"""端到端验收测试：覆盖基础问答、工具调用、多轮隔离、拒答、文档换版删除、管理台筛选与 MCP 自检。"""

from __future__ import annotations

import asyncio
import json
import os

import pytest
from fastapi.testclient import TestClient

from xiaosu.mcp.server import create_mcp_server
from .conftest import send_im


def test_full_acceptance_questions_and_isolation(client: TestClient):
    # 基础问答
    q1 = send_im(client, "员工每年有几天年假？")
    assert q1["status"] == "ok" and "search_docs" in q1["tools"] and "5 天" in q1["text"]
    src_resp = client.get(q1["citations"][0]["url"])
    assert src_resp.status_code == 200 and 'id="hit"' in src_resp.text and "<mark>" in src_resp.text

    q2 = send_im(client, "报销发票需要什么材料？")
    assert "正规发票" in q2["text"] and "支付凭证" in q2["text"]

    q3 = send_im(client, "新人入职第一天要做哪些事？")
    assert "人事报到" in q3["text"]

    # 工具调用（含按姓名查张三与按编号查 001）
    q4 = send_im(client, "员工 001 是哪个部门的？")
    assert "研发部" in q4["text"] and "employee" in q4["tools"]

    q4_name = send_im(client, "张三今天来上班了吗？")
    assert "search_employees" in q4_name["tools"] and "attendance" in q4_name["tools"] and "张三" in q4_name["text"]

    q5 = send_im(client, "上周一共有多少订单？")
    assert "11 笔订单" in q5["text"] and "orders" in q5["tools"]

    q6 = send_im(client, "现在几点？")
    assert "北京时间" in q6["text"] and "current_time" in q6["tools"]

    # 多轮对话与用户/会话隔离
    q7 = send_im(client, "他上周来上班几天？")
    assert "4 天" in q7["text"] and "attendance" in q7["tools"]
    assert send_im(client, "他上周来上班几天？", user="emp-B")["status"] == "clarify"
    assert send_im(client, "他上周来上班几天？", chat="grp-other")["status"] == "clarify"

    # 拒答边界
    assert send_im(client, "我们公司 CEO 的家庭住址是？")["status"] == "refused"
    assert send_im(client, "2030 年的销售目标是多少？")["status"] == "refused"

    # 运营统计与未答上来筛选
    stats = client.get("/admin/stats").json()
    assert stats["total_turns"] == 12
    assert stats["unanswered_turns"] == 4
    unanswered = client.get("/admin/logs", params={"status": "unanswered"}).json()
    assert len(unanswered) == 4
    detail = client.get(f"/admin/logs/{unanswered[0]['n']}").json()
    assert "spans" in detail["trace"]


def test_admin_doc_upload_replace_delete_and_dingtalk_channel(client: TestClient):
    v1 = "# 班车时刻表\n\n晚班接驳车 19:30 从研发楼发车。".encode()
    up1 = client.post("/admin/docs", files={"file": ("班车时刻表.md", v1, "text/markdown")})
    assert up1.is_success
    doc_id = up1.json()["id"]

    # 钉钉渠道同样共用完整问答与知识库
    r1 = send_im(client, "晚班接驳车几点发车？", channel="dingtalk")
    assert "19:30" in r1["text"]
    old_url = r1["citations"][0]["url"]

    # 同名新版本覆盖，旧引用 404
    v2 = "# 班车时刻表\n\n晚班接驳车 20:30 从研发楼发车。".encode()
    up2 = client.post("/admin/docs", files={"file": ("班车时刻表.md", v2, "text/markdown")})
    assert up2.json()["id"] == doc_id
    assert client.get(old_url).status_code == 404
    r2 = send_im(client, "晚班接驳车几点发车？", channel="dingtalk")
    assert "20:30" in r2["text"]

    # 删除后不可命中
    assert client.delete(f"/admin/docs/{doc_id}").is_success
    assert send_im(client, "晚班接驳车几点发车？", channel="dingtalk")["status"] == "refused"


def test_web_streaming_static_assets_and_error_handling(client: TestClient, monkeypatch: pytest.MonkeyPatch):
    for path in ("/", "/static/styles.css", "/static/api.js", "/static/chat.js", "/static/admin.js"):
        assert client.get(path).status_code == 200

    resp = client.post(
        "/admin/chat",
        json={"channel": "web", "user_id": "admin", "chat_id": "s1", "event_id": "e1", "text": "报销发票需要什么材料？"},
    )
    events = [json.loads(line) for line in resp.text.splitlines() if line.strip()]
    assert any("delta" in ev for ev in events)
    assert events[-1]["final"]["status"] == "ok" and events[-1]["final"]["citations"]

    # 切到未配置 Key 的 deepseek-chat，触发友好报错与日志落盘
    assert client.post("/admin/settings", json={"model": "deepseek-chat"}).is_success
    err = send_im(client, "现在几点？")
    assert err["status"] == "error" and "API Key" in err["text"]
    assert client.post("/admin/settings/test", json={"model": "deepseek-chat"}).status_code == 400
    assert client.post("/admin/settings/test", json={"model": "mock"}).json()["ok"] is True

    assert client.get("/healthz").json() == {"status": "ok"}
    monkeypatch.setenv("ADMIN_PASSWORD", "demo-pass-123")
    assert client.get("/healthz").status_code == 200
    assert client.get("/").status_code == 401
    ok_proxy = client.get(
        "/admin/stats",
        auth=("admin", "demo-pass-123"),
        headers={
            "Origin": "https://demo.onrender.com",
            "Host": "demo.onrender.com",
            "X-Forwarded-Proto": "https",
        },
    )
    assert ok_proxy.status_code == 200
    bad_origin = client.get(
        "/admin/stats",
        auth=("admin", "demo-pass-123"),
        headers={
            "Origin": "https://evil.example",
            "Host": "demo.onrender.com",
            "X-Forwarded-Proto": "https",
        },
    )
    assert bad_origin.status_code == 403

    monkeypatch.delenv("ADMIN_PASSWORD", raising=False)
    monkeypatch.setenv("DEMO_PUBLIC", "true")
    ok_demo = client.get(
        "/admin/stats",
        headers={
            "Origin": "https://demo.hf.space",
            "Host": "demo.hf.space",
            "X-Forwarded-Proto": "https",
        },
    )
    assert ok_demo.status_code == 200
    bad_demo_origin = client.get(
        "/admin/stats",
        headers={
            "Origin": "https://evil.example",
            "Host": "demo.hf.space",
            "X-Forwarded-Proto": "https",
        },
    )
    assert bad_demo_origin.status_code == 403


def test_mcp_server_registers_six_tools(tmp_path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("DEFAULT_MODEL", "deepseek-chat")
    server = create_mcp_server(root_dir=tmp_path)
    tools = asyncio.run(server.list_tools())
    names = {t.name for t in tools}
    assert names == {"search_kb", "search_employees", "get_employee", "get_attendance", "get_orders", "ask_xiaosu"}

    ask_blocks = asyncio.run(server.call_tool("ask_xiaosu", {"question": "员工每年有几天年假？", "model_id": "mock"}))
    ask_payload = json.loads(ask_blocks[0].text)
    assert ask_payload["status"] == "ok" and ask_payload["model"] == "mock"
    assert os.environ["DEFAULT_MODEL"] == "deepseek-chat"

    emp_blocks = asyncio.run(server.call_tool("get_employee", {"employee_id": "999"}))
    emp_payload = json.loads(emp_blocks[0].text)
    assert "error" in emp_payload
