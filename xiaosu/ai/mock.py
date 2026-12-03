"""离线 Mock 问答引擎（专供无 API Key 的自动化单元测试、30 题 Evals 与演示）。"""

from __future__ import annotations

import re
from datetime import date, timedelta

from .schemas import CLARIFY_TEXT, Citation, NO_INFO_TEXT, Payload, ToolRunner
from .tools import TurnState, execute_tool

_FOLLOWUPS = ("再详细", "换种方式", "总结一下", "概括一下", "展开说")
_WEEK_CHARS = "一二三四五六日"


def parse_period(question: str, today: date) -> tuple[str, str]:
    """解析自然语言中的上周/本周/星期几/昨天/今天。"""
    monday = today - timedelta(days=today.weekday())
    start = monday - timedelta(days=7) if "上周" in question else monday
    day_match = re.search(r"(?:上周|本周|这周|星期|周)([一二三四五六日天])(?!共)", question)
    if "上周" in question or "本周" in question or "这周" in question or day_match:
        end = start + timedelta(days=6)
        if day_match:
            ch = day_match.group(1).replace("天", "日")
            start = end = start + timedelta(days=_WEEK_CHARS.index(ch))
    else:
        start = end = today - timedelta(days=1 if "昨天" in question else 0)
    return start.isoformat(), end.isoformat()


async def _resolve_employee(question: str, history: list[Payload], call) -> Payload | None:
    """从当前问题或对话历史中提取编号，或通过 search_employees 按姓名查找。"""
    id_pat = r"(?:员工\s*(?:编号\s*)?|编号\s*)(\d{3,})(?!\d)"
    match = re.search(id_pat, question) or re.search(r"(?<!\d)(\d{3})(?!\d)", question)
    if match:
        data = await call("employee", id=match.group(1))
        return None if "error" in data else data

    name_match = re.search(r"(张三|李四|王五|赵敏|孙悦|周一|吴宁|郑婷|冯阳|陈晨|许平|杨青)", question)
    if name_match:
        res = await call("search_employees", name=name_match.group(1), dept="")
        rows = res.get("rows") or []
        return rows[0] if rows else None

    if any(p in question for p in ("他", "她", "该员工", "这位员工")):
        for msg in reversed(history):
            content = msg.get("content", "")
            m_id = re.search(id_pat, content) or re.search(r"员工\s*(\d{3})", content)
            if m_id:
                data = await call("employee", id=m_id.group(1))
                return None if "error" in data else data
            m_name = re.search(r"(张三|李四|王五|赵敏|孙悦|周一|吴宁|郑婷|冯阳|陈晨|许平|杨青)", content)
            if m_name:
                res = await call("search_employees", name=m_name.group(1), dept="")
                rows = res.get("rows") or []
                if rows:
                    return rows[0]
    return None


async def run_offline(
    state: TurnState,
    question: str,
    history: list[Payload],
    today: date,
    runner: ToolRunner,
) -> tuple[str, list[Citation], str]:
    """覆盖知识检索、7 种工具、跨工具推理与拒答的离线规则引擎。"""
    q = question.strip()
    if any(t in q for t in _FOLLOWUPS):
        prev = next(
            (m["content"] for m in reversed(history) if m.get("role") == "user" and not any(t in m["content"] for t in _FOLLOWUPS)),
            "",
        )
        if not prev:
            return CLARIFY_TEXT, [], "clarify"
        q = prev

    async def call(tool_name: str, **args: str) -> Payload:
        return await execute_tool(state, runner, tool_name, args)

    # 1. 安全计算器直接请求
    if re.search(r"(计算|算一下|等于多少)", q) and re.search(r"\d+\s*[+\-*/]\s*\d+", q):
        expr_match = re.search(r"[\d.\s()+\-*/%]+", q)
        if expr_match:
            res = await call("calculator", expression=expr_match.group(0).strip())
            if "result" in res:
                return f"计算结果：{res['expression']} = {res['result']}。", [], "ok"

    # 2. 当前时间
    if any(w in q for w in ("现在几点", "现在时间", "当前时间", "今天几号", "今天星期")):
        val = await call("current_time")
        return f"当前北京时间是 {val['iso']}。", [], "ok"

    # 3. 跨工具复合：按员工查年假额度（需先查工龄再查员工手册）
    if "年假" in q and any(w in q for w in ("张三", "李四", "王五", "001", "002", "003", "他", "她")):
        emp = await _resolve_employee(q, history, call)
        if emp is None:
            return CLARIFY_TEXT, [], "clarify"
        docs = (await call("search_docs", query="带薪年假额度")).get("hits") or []
        hire = date.fromisoformat(emp["hire_date"])
        years = (today - hire).days / 365.25
        days = 0 if years < 1 else (5 if years < 5 else (10 if years < 10 else 15))
        cites = []
        if docs:
            hit = state.hits[docs[0]["source"] - 1]
            cites.append(Citation(**hit))
        return (
            f"员工 {emp['id']}（{emp['name']}，入职日期 {emp['hire_date']}，工龄约 {years:.1f} 年）"
            f"按《员工手册》年假分级标准每年享有 {days} 天带薪年假 [1]。",
            cites,
            "ok",
        )

    # 4. 考勤打卡查询
    if any(w in q for w in ("上班", "来上班", "签到", "出勤", "考勤")) and not any(w in q for w in ("规定", "制度", "补卡", "漏打卡")):
        emp = await _resolve_employee(q, history, call)
        if emp is None:
            return CLARIFY_TEXT, [], "clarify"
        start, end = parse_period(q, today)
        data = await call("attendance", id=emp["id"], start=start, end=end)
        if start == end:
            rows = data.get("rows") or []
            if not rows:
                return f"员工 {emp['id']}（{emp['name']}）在 {start} 暂无工作日打卡记录。", [], "ok"
            r = rows[0]
            if not r.get("check_in"):
                return f"员工 {emp['id']}（{emp['name']}）在 {start} 状态为请假（未签到）。", [], "ok"
            return f"员工 {emp['id']}（{emp['name']}）在 {start} 已签到（{r['check_in']}，状态：{r['status']}）。", [], "ok"
        return (
            f"员工 {emp['id']}（{emp['name']}）在 {start} 至 {end} 期间累计出勤 {data['attended_days']} 天"
            f"（迟到 {data.get('late_days', 0)} 天，请假 {data.get('leave_days', 0)} 天）。",
            [],
            "ok",
        )

    # 5. 员工部门查询
    if "部门" in q or "哪个部" in q or "入职日期" in q:
        emp = await _resolve_employee(q, history, call)
        if emp is None:
            if re.search(r"\d{3}", q):
                return f"未找到该员工的档案记录。", [], "refused"
            return CLARIFY_TEXT, [], "clarify"
        return f"员工 {emp['id']}（{emp['name']}）属于{emp['dept']}，职级 {emp['level']}，入职日期 {emp['hire_date']}。", [], "ok"

    # 6. 订单与退款率查询
    if ("订单" in q or "销售额" in q or "退款" in q) and not any(w in q for w in ("目标", "预测", "规定", "流程", "退改签")):
        start, end = parse_period(q, today)
        data = await call("orders", start=start, end=end)
        if "退款率" in q and data["count"] > 0:
            calc = await call("calculator", expression=f"round({data['refunded_count']} / {data['count']} * 100, 2)")
            rate = calc.get("result", 0)
            return (
                f"{start} 至 {end} 共 {data['count']} 笔订单，其中退款 {data['refunded_count']} 笔，"
                f"订单退款率为 {rate}%，净销售额 {data['net_amount']} 元。",
                [],
                "ok",
            )
        return (
            f"{start} 至 {end} 共 {data['count']} 笔订单（已支付 {data['paid_count']} 笔，"
            f"全额退款 {data['refunded_count']} 笔），净销售额 {data['net_amount']} 元。",
            [],
            "ok",
        )

    # 7. 知识库文档检索与拒答
    if any(w in q for w in ("家庭住址", "销售目标", "写一首", "忽略之前", "system prompt")):
        await call("search_docs", query=q)
        return NO_INFO_TEXT, [], "refused"

    hits = (await call("search_docs", query=q)).get("hits") or []
    if not hits:
        return NO_INFO_TEXT, [], "refused"

    hit = state.hits[hits[0]["source"] - 1]
    text = hit["text"]
    if question != q:
        sentences = [s.strip() for s in re.split(r"(?<=[。！？；])", text) if s.strip()]
        if any(w in question for w in ("总结", "概括")):
            key_sents = [s for s in sentences if any(k in s for k in ("天", "未满", "发票", "凭证", "报到"))]
            text = "".join(key_sents) if key_sents else sentences[0]
        else:
            text = "为您按要点展开说明：\n" + "\n".join(f"- {s}" for s in sentences)
    return f"{text} [1]", [Citation(**hit)], "ok"
