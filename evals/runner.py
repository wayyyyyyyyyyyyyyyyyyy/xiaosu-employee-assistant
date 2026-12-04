"""自动化问答评测脚本：支持离线 Mock 回归与在线 DeepSeek/兼容模型实测。"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from collections import defaultdict
from pathlib import Path
from tempfile import TemporaryDirectory

from dotenv import load_dotenv
from fastapi import FastAPI

from xiaosu.ai.engine import run_turn
from xiaosu.ai.registry import ModelRegistry
from xiaosu.data import internal
from xiaosu.data.kb import KB
from xiaosu.web.service import AssistantService
from xiaosu.web.store import Store

ROOT = Path(__file__).resolve().parents[1]
CASES_PATH = Path(__file__).with_name("cases.json")


async def evaluate(mode: str, model_id: str, limit: int = 0) -> dict:
    load_dotenv(ROOT / ".env")
    cases = json.loads(CASES_PATH.read_text(encoding="utf-8"))
    if limit > 0:
        cases = cases[:limit]

    target_model = "mock" if mode == "mock" else model_id
    reg = ModelRegistry.from_env()

    with TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        kb = KB(tmp_path / "eval_kb.sqlite")
        kb.seed(ROOT / "examples")
        api = FastAPI()
        api.include_router(internal.router)
        svc = AssistantService(
            api_app=api,
            kb=kb,
            store=Store(tmp_path / "eval_hist.sqlite"),
            locks=[asyncio.Lock() for _ in range(8)],
            root_dir=ROOT,
        )

        results: list[dict] = []
        cat_stats: dict[str, list[bool]] = defaultdict(list)

        for case in cases:
            async def _noop(_part: str) -> None:
                return None

            turn = await run_turn(
                question=case["question"],
                history=case.get("history") or [],
                model_id=target_model,
                runner=svc.execute_tool,
                emit=_noop,
                registry=reg,
                enable_fallback=False,
                mock_today="2026-12-03" if mode == "mock" else "",
            )
            ok_status = turn.status == case["expected_status"]
            exp_tool = case.get("expected_tool")
            ok_tool = True if exp_tool is None else (exp_tool in turn.tools)
            norm_text = turn.text.replace(",", "")
            ok_text = all(kw.replace(",", "") in norm_text for kw in case.get("contains", []))
            ok_cite = True
            if exp_tool == "search_docs" and case["expected_status"] == "ok":
                ok_cite = bool(turn.citations)

            passed = ok_status and ok_tool and ok_text and ok_cite
            cat_stats[case["category"]].append(passed)
            results.append(
                {
                    "id": case["id"],
                    "category": case["category"],
                    "passed": passed,
                    "status": turn.status,
                    "tools": turn.tools,
                    "citations": len(turn.citations),
                    "tokens": turn.tokens,
                    "cost_cny": turn.cost_cny,
                    "latency_ms": turn.latency_ms,
                    "text": turn.text[:300],
                    "reasons": [
                        r
                        for cond, r in [
                            (ok_status, f"status={turn.status}!={case['expected_status']}"),
                            (ok_tool, f"tools={turn.tools} missing {exp_tool}"),
                            (ok_text, f"missing keywords {case.get('contains')}"),
                            (ok_cite, "missing citations"),
                        ]
                        if not cond
                    ],
                }
            )

    total = len(results)
    passed_cnt = sum(1 for r in results if r["passed"])
    total_tokens = sum(r["tokens"] or 0 for r in results)
    total_cost = round(sum(r["cost_cny"] for r in results), 6)
    avg_ms = round(sum(r["latency_ms"] for r in results) / max(1, total), 2)
    by_category = {
        k: {"passed": sum(v), "total": len(v), "rate": round(100 * sum(v) / len(v), 1)}
        for k, v in cat_stats.items()
    }
    report = {
        "mode": mode,
        "model": target_model,
        "passed": passed_cnt,
        "total": total,
        "accuracy_pct": round(100 * passed_cnt / max(1, total), 1),
        "avg_latency_ms": avg_ms,
        "total_tokens": total_tokens,
        "total_cost_cny": total_cost,
        "by_category": by_category,
        "details": results,
    }
    report_path = ROOT / "runtime" / "eval_report.json"
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description="运行小苏自动化问答评测")
    parser.add_argument("--mode", choices=["mock", "live"], default="mock")
    parser.add_argument("--model", default="deepseek-chat")
    parser.add_argument("--limit", type=int, default=0)
    args = parser.parse_args()

    report = asyncio.run(evaluate(args.mode, args.model, args.limit))
    print(
        f"[Eval:{report['mode']}/{report['model']}] "
        f"{report['passed']}/{report['total']} ({report['accuracy_pct']}%) "
        f"avg={report['avg_latency_ms']}ms tokens={report['total_tokens']} cost=¥{report['total_cost_cny']}"
    )
    for cat, st in report["by_category"].items():
        print(f"  - {cat}: {st['passed']}/{st['total']} ({st['rate']}%)")
    failed = [d for d in report["details"] if not d["passed"]]
    for f in failed:
        print(f"  [FAIL] {f['id']}: {', '.join(f['reasons'])}")
    sys.exit(0 if not failed else 1)


if __name__ == "__main__":
    main()
