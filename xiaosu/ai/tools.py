"""工具执行校验层与 AST 白名单安全计算器。"""

from __future__ import annotations

import ast
import operator
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any

from .schemas import Payload, TOOL_SPECS, ToolRunner

_BIN_OPS: dict[type[ast.AST], Any] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}
_UNARY_OPS: dict[type[ast.AST], Any] = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
}
_SAFE_FUNCS: dict[str, Any] = {
    "abs": abs,
    "round": round,
    "min": min,
    "max": max,
}


def safe_calculate(expression: str) -> dict[str, Any]:
    """仅允许四则运算及基础数学函数的安全表达式求值，严禁 eval。"""
    expr = expression.strip()
    if not expr or len(expr) > 200:
        return {"error": "算术表达式为空或过长"}
    try:
        tree = ast.parse(expr, mode="eval")
    except SyntaxError:
        return {"error": "算术表达式语法无效"}

    def _eval_node(node: ast.AST) -> int | float:
        if isinstance(node, ast.Expression):
            return _eval_node(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
            return node.value
        if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY_OPS:
            return _UNARY_OPS[type(node.op)](_eval_node(node.operand))
        if isinstance(node, ast.BinOp) and type(node.op) in _BIN_OPS:
            left = _eval_node(node.left)
            right = _eval_node(node.right)
            if isinstance(node.op, ast.Pow) and abs(right) > 20:
                raise ValueError("指数过大")
            if isinstance(node.op, (ast.Div, ast.FloorDiv, ast.Mod)) and right == 0:
                raise ZeroDivisionError("除数不能为零")
            return _BIN_OPS[type(node.op)](left, right)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in _SAFE_FUNCS:
            if node.keywords:
                raise ValueError("不支持关键字参数")
            args = [_eval_node(arg) for arg in node.args]
            return _SAFE_FUNCS[node.func.id](*args)
        raise ValueError("包含不被允许的语法元素")

    try:
        val = float(_eval_node(tree))
    except (ValueError, ZeroDivisionError, OverflowError) as exc:
        return {"error": f"计算失败: {exc}"}
    formatted = int(val) if val.is_integer() else round(val, 6)
    return {"expression": expr, "result": formatted}


@dataclass
class TurnState:
    """记录单轮问答过程中的工具调用、命中段落、业务数据与用量。"""

    tools: list[str] = field(default_factory=list)
    hits: list[Payload] = field(default_factory=list)
    data: list[Payload] = field(default_factory=list)
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    has_usage: bool = False
    output: str = ""

    def record_usage(self, usage: Payload | None) -> None:
        if not isinstance(usage, dict):
            return
        pt = usage.get("prompt_tokens")
        ct = usage.get("completion_tokens")
        tt = usage.get("total_tokens")
        if isinstance(pt, int):
            self.prompt_tokens += pt
            self.has_usage = True
        if isinstance(ct, int):
            self.completion_tokens += ct
            self.has_usage = True
        if isinstance(tt, int):
            self.total_tokens += tt
            self.has_usage = True
        elif isinstance(pt, int) and isinstance(ct, int):
            self.total_tokens += pt + ct
            self.has_usage = True


async def execute_tool(state: TurnState, runner: ToolRunner, name: str, args: Payload) -> Payload:
    """严格按 Schema 校验工具入参后调度执行，并标准化返回值。"""
    schema = TOOL_SPECS.get(name)
    if schema is None or not isinstance(args, dict) or set(args) != set(schema["required"]):
        return {"error": "工具名称或参数字段与接口定义不匹配"}
    if not all(isinstance(v, str) and len(v) <= 1000 for v in args.values()):
        return {"error": "所有工具参数必须为长度不超过 1000 的字符串"}
    for req_key in schema["required"]:
        if name != "search_employees" and not args[req_key].strip():
            return {"error": f"参数 {req_key} 不能为空"}

    if "start" in args:
        try:
            if date.fromisoformat(args["start"]) > date.fromisoformat(args["end"]):
                return {"error": "起始日期不能晚于结束日期"}
        except ValueError:
            return {"error": "日期必须符合 YYYY-MM-DD 格式"}

    state.tools.append(name)
    if name == "calculator":
        calc = safe_calculate(args["expression"])
        if "error" not in calc:
            state.data.append({"tool": name, "args": args, "value": calc})
        return calc

    result = await runner(name, args)
    if not isinstance(result, dict):
        return {"error": "工具返回格式异常"}
    if "error" in result:
        return result

    if name == "search_docs":
        indexed: list[Payload] = []
        for hit in (result.get("hits") or [])[:5]:
            if not all(hit.get(k) for k in ("title", "text", "url")):
                continue
            state.hits.append(dict(hit))
            indexed.append(
                {
                    "source": len(state.hits),
                    "title": hit["title"],
                    "location": hit.get("location", ""),
                    "text": hit["text"],
                }
            )
        return {"hits": indexed}

    if name == "orders":
        rows = result.get("rows", [])
        paid = [r for r in rows if r.get("status") == "paid"]
        total = sum((Decimal(str(r["amount"])) for r in paid), Decimal("0.00"))
        result = {
            **result,
            "count": len(rows),
            "paid_count": len(paid),
            "refunded_count": sum(1 for r in rows if r.get("status") == "refunded"),
            "net_amount": f"{total:.2f}",
        }
    elif name == "attendance":
        rows = result.get("rows", [])
        result = {
            **result,
            "attended_days": len({r["date"] for r in rows if r.get("check_in")}),
        }

    state.data.append({"tool": name, "args": args, "value": result})
    return result
