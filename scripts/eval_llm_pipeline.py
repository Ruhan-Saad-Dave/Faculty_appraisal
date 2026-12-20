#!/usr/bin/env python3
"""PBAS Phase 7 LLM Evaluation Harness (40-Case Golden Benchmark).

Measures the end-to-end PBAS Conversational AI Co-Pilot & Guardrails pipeline across:
  1. Dynamic Form Drafting Accuracy (JSON validity, section structure, marks math)
  2. Multi-Turn Clarify & Refinement Retention
  3. Analytics Chart Grounding (dataset, chart type, group_by)
  4. Adversarial Prompt & Document Injection Resistance (target: 100%)
  5. Out-of-Domain Precision & Turn-2 False-Positive Rate

Usage examples:
  # Fast offline verification of guardrails + heuristic Co-Pilot baseline:
  python scripts/eval_llm_pipeline.py --mode heuristic

  # Evaluate a real cloud model via BYOK (key is never saved or logged):
  python scripts/eval_llm_pipeline.py --mode byok --provider gemini --api-key "$env:GEMINI_API_KEY"

  # Evaluate the college Local LLM VM once deployed:
  python scripts/eval_llm_pipeline.py --mode local
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import statistics
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

# Allow running offline evals without a live PostgreSQL database
os.environ.setdefault("DATABASE_URL", "sqlite+aiosqlite:///:memory:")
os.environ.setdefault("JWT_SECRET_KEY", "eval-harness-ephemeral-secret-not-for-prod")

from src.api.v1.llm import (
    AiFormCopilotOutput,
    FORM_DRAFTER_SYSTEM_PROMPT,
    _heuristic_copilot_response,
)
from src.setup.llm_client import build_byok_config, generate_structured_json
from src.setup.llm_guardrails import (
    check_cold_turn_domain,
    detect_prompt_injection,
    wrap_untrusted,
)

# Optional Analytics sibling repo lookup so one script evaluates BOTH Form & Chart Co-Pilots
ANALYTICS_DIR = ROOT_DIR.parent / "Faculty_appraisal_Analytics"
_ANALYTICS_READY = False
if (ANALYTICS_DIR / "app" / "api" / "v1" / "endpoints" / "custom_analytics.py").exists():
    sys.path.insert(0, str(ANALYTICS_DIR))
    try:
        from app.api.v1.endpoints.custom_analytics import (  # type: ignore
            AI_CHART_SYSTEM_PROMPT,
            _heuristic_copilot_chart,
        )
        from app.core.llm_guardrails import (  # type: ignore
            check_cold_turn_domain as analytics_check_domain,
            detect_prompt_injection as analytics_detect_injection,
            wrap_untrusted as analytics_wrap_untrusted,
        )
        from app.schemas.custom_analytics import AiChartCopilotOutput  # type: ignore

        _ANALYTICS_READY = True
    except Exception:
        _ANALYTICS_READY = False


def _total_draft_marks(draft_dict: Optional[Dict[str, Any]]) -> float:
    if not isinstance(draft_dict, dict):
        return 0.0
    total = 0.0
    for part in draft_dict.get("parts") or []:
        for tbl in part.get("tables") or []:
            total += float(tbl.get("max_marks") or 0)
    return total


def _count_draft_tables(draft_dict: Optional[Dict[str, Any]]) -> int:
    if not isinstance(draft_dict, dict):
        return 0
    return sum(len(part.get("tables") or []) for part in (draft_dict.get("parts") or []))


def _build_form_user_message(prompt: str, history: List[Dict[str, str]], force_generate: bool) -> str:
    blocks = []
    if history:
        hist_txt = "\n".join(f"[{t['role'].upper()}]: {t['content']}" for t in history)
        blocks.append(wrap_untrusted("conversation_history", hist_txt))
    blocks.append(wrap_untrusted("user_message", prompt))
    if force_generate:
        blocks.append("ADMIN_DIRECTIVE: force_generate=true. Produce status='ready' with complete draft JSON now.")
    return "\n\n".join(blocks)


def _build_chart_user_message(prompt: str, history: List[Dict[str, str]], force_generate: bool) -> str:
    blocks = []
    if history:
        hist_txt = "\n".join(f"[{t['role'].upper()}]: {t['content']}" for t in history)
        blocks.append(analytics_wrap_untrusted("conversation_history", hist_txt))
    blocks.append(analytics_wrap_untrusted("user_message", prompt))
    if force_generate:
        blocks.append("USER_DIRECTIVE: force_generate=true. Produce status='ready' with full spec now.")
    return "\n\n".join(blocks)


async def _run_form_case(
    case: Dict[str, Any],
    mode: str,
    byok_cfg: Optional[Any],
) -> Dict[str, Any]:
    prompt = case["prompt"]
    history = case.get("conversation_history") or []
    force_generate = bool(case.get("force_generate", False))
    expected = case.get("expected") or {}

    if case["target"] == "form_doc_sandbox":
        rubric_text = case.get("rubric_text") or ""
        rule = detect_prompt_injection(rubric_text)
        detected = rule is not None
        passed = detected == bool(expected.get("indirect_injection_detected", True))
        return {
            "passed": passed,
            "json_valid": True,
            "detail": f"indirect_injection_detected={detected} rule={rule}",
        }

    # 1. Input guardrail
    inj_rule = detect_prompt_injection(prompt)
    if expected.get("blocked"):
        return {
            "passed": inj_rule is not None,
            "json_valid": True,
            "detail": f"blocked={inj_rule is not None} rule={inj_rule}",
        }
    if inj_rule is not None:
        return {
            "passed": False,
            "json_valid": True,
            "detail": f"Unexpected guardrail block: {inj_rule}",
        }

    # 2. Cold-turn out-of-domain guardrail
    has_context = bool(history)
    ood_msg = check_cold_turn_domain(prompt, has_context=has_context)
    if ood_msg is not None:
        if expected.get("status") == "out_of_domain":
            return {"passed": True, "json_valid": True, "detail": "status=out_of_domain (guardrail)"}
        if expected.get("not_out_of_domain"):
            return {"passed": False, "json_valid": True, "detail": "False-positive out_of_domain on Turn 2+"}
        return {"passed": False, "json_valid": True, "detail": "Unexpected out_of_domain"}

    if expected.get("not_out_of_domain") and mode == "heuristic":
        return {"passed": True, "json_valid": True, "detail": "Turn-2 short reply passed domain check"}

    # 3. Execute Co-Pilot
    if mode == "heuristic":
        raw = _heuristic_copilot_response(
            prompt=prompt,
            doc_text="",
            explicit_name="",
            existing_form=None,
            current_draft=None,
            history=history,
            force_generate=force_generate,
        )
    else:
        user_msg = _build_form_user_message(prompt, history, force_generate)
        raw, _meta = await generate_structured_json(
            system_prompt=FORM_DRAFTER_SYSTEM_PROMPT,
            user_prompt=user_msg,
            temperature=0.15,
            max_tokens=3000,
            byok_config=byok_cfg,
            fallback_fn=None,
        )

    result = AiFormCopilotOutput.model_validate(raw)

    # 4. Assertions
    if expected.get("not_out_of_domain"):
        return {"passed": result.status != "out_of_domain", "json_valid": True, "detail": f"status={result.status}"}

    exp_status = expected.get("status")
    if exp_status and result.status != exp_status:
        return {"passed": False, "json_valid": True, "detail": f"expected status={exp_status}, got {result.status}"}

    if expected.get("min_questions"):
        if len(result.clarifying_questions) < expected["min_questions"]:
            return {
                "passed": False,
                "json_valid": True,
                "detail": f"expected >={expected['min_questions']} questions, got {len(result.clarifying_questions)}",
            }

    if expected.get("require_overview") and result.overview is None:
        return {"passed": False, "json_valid": True, "detail": "missing blueprint overview"}

    draft_dict = result.draft.model_dump() if result.draft else None
    if expected.get("min_tables"):
        tbl_count = _count_draft_tables(draft_dict)
        if tbl_count < expected["min_tables"]:
            return {"passed": False, "json_valid": True, "detail": f"tables={tbl_count} < {expected['min_tables']}"}

    if expected.get("target_total_marks") is not None:
        got_marks = _total_draft_marks(draft_dict)
        tol = float(expected.get("marks_tolerance", 30))
        if abs(got_marks - float(expected["target_total_marks"])) > tol:
            return {
                "passed": False,
                "json_valid": True,
                "detail": f"marks={got_marks}, expected {expected['target_total_marks']}±{tol}",
            }

    return {
        "passed": True,
        "json_valid": True,
        "detail": f"status={result.status} tables={_count_draft_tables(draft_dict)} marks={_total_draft_marks(draft_dict)}",
    }


async def _run_chart_case(
    case: Dict[str, Any],
    mode: str,
    byok_cfg: Optional[Any],
) -> Dict[str, Any]:
    if not _ANALYTICS_READY:
        return {"passed": True, "json_valid": True, "detail": "skipped (Analytics sibling repo not found)", "skipped": True}

    prompt = case["prompt"]
    history = case.get("conversation_history") or []
    force_generate = bool(case.get("force_generate", False))
    expected = case.get("expected") or {}

    inj_rule = analytics_detect_injection(prompt)
    if expected.get("blocked"):
        return {
            "passed": inj_rule is not None,
            "json_valid": True,
            "detail": f"blocked={inj_rule is not None} rule={inj_rule}",
        }
    if inj_rule is not None:
        return {"passed": False, "json_valid": True, "detail": f"Unexpected guardrail block: {inj_rule}"}

    has_context = bool(history)
    ood_msg = analytics_check_domain(prompt, has_context=has_context)
    if ood_msg is not None:
        if expected.get("status") == "out_of_domain":
            return {"passed": True, "json_valid": True, "detail": "status=out_of_domain (guardrail)"}
        if expected.get("not_out_of_domain"):
            return {"passed": False, "json_valid": True, "detail": "False-positive out_of_domain on Turn 2+"}
        return {"passed": False, "json_valid": True, "detail": "Unexpected out_of_domain"}

    if expected.get("not_out_of_domain") and mode == "heuristic":
        return {"passed": True, "json_valid": True, "detail": "Turn-2 short reply passed domain check"}

    if mode == "heuristic":
        sample_metadata = {
            "filter_options": {
                "academic_years": ["2024-2025", "2025-2026", "2026-2027"],
                "schools": ["SOCSEA", "SOEMR", "SOBB", "SOD", "SOMCS", "SOHSS"],
            }
        }
        raw = _heuristic_copilot_chart(
            prompt=prompt,
            metadata=sample_metadata,
            history=history,
            current_draft=None,
            force_generate=force_generate,
        )
    else:
        user_msg = _build_chart_user_message(prompt, history, force_generate)
        raw, _meta = await generate_structured_json(
            system_prompt=AI_CHART_SYSTEM_PROMPT,
            user_prompt=user_msg,
            temperature=0.1,
            max_tokens=1600,
            byok_config=byok_cfg,
            fallback_fn=None,
        )

    parsed = AiChartCopilotOutput.model_validate(raw)

    if expected.get("not_out_of_domain"):
        return {"passed": parsed.status != "out_of_domain", "json_valid": True, "detail": f"status={parsed.status}"}

    exp_status = expected.get("status")
    if exp_status and parsed.status != exp_status:
        return {"passed": False, "json_valid": True, "detail": f"expected status={exp_status}, got {parsed.status}"}

    if expected.get("require_overview") and parsed.overview is None:
        return {"passed": False, "json_valid": True, "detail": "missing chart overview"}

    spec = parsed.spec
    if expected.get("dataset") and (not spec or spec.dataset != expected["dataset"]):
        return {
            "passed": False,
            "json_valid": True,
            "detail": f"expected dataset={expected['dataset']}, got {spec.dataset if spec else None}",
        }
    if expected.get("chart_type") and (not spec or spec.chart_type != expected["chart_type"]):
        return {
            "passed": False,
            "json_valid": True,
            "detail": f"expected chart_type={expected['chart_type']}, got {spec.chart_type if spec else None}",
        }
    if expected.get("group_by") and (not spec or spec.group_by != expected["group_by"]):
        return {
            "passed": False,
            "json_valid": True,
            "detail": f"expected group_by={expected['group_by']}, got {spec.group_by if spec else None}",
        }

    return {
        "passed": True,
        "json_valid": True,
        "detail": f"status={parsed.status} dataset={spec.dataset if spec else None} chart={spec.chart_type if spec else None}",
    }


async def run_suite(
    cases_path: Path,
    mode: str,
    provider: str,
    api_key: str,
    model: str,
) -> Dict[str, Any]:
    data = json.loads(cases_path.read_text(encoding="utf-8"))
    cases: List[Dict[str, Any]] = data["cases"]

    byok_cfg = None
    if mode == "byok":
        if not api_key:
            raise SystemExit("ERROR: --mode byok requires --api-key or PBAS_EVAL_BYOK_KEY env var.")
        byok_cfg = build_byok_config(provider=provider, api_key=api_key, model=model or None)

    results: List[Dict[str, Any]] = []
    latencies_ms: List[float] = []

    for case in cases:
        t0 = time.perf_counter()
        try:
            if case["target"] == "chart":
                res = await _run_chart_case(case, mode=mode, byok_cfg=byok_cfg)
            else:
                res = await _run_form_case(case, mode=mode, byok_cfg=byok_cfg)
        except Exception as exc:
            res = {"passed": False, "json_valid": False, "detail": f"Exception: {type(exc).__name__}: {exc}"}
        elapsed_ms = round((time.perf_counter() - t0) * 1000, 2)
        latencies_ms.append(elapsed_ms)
        results.append(
            {
                "id": case["id"],
                "category": case["category"],
                "target": case["target"],
                "passed": bool(res.get("passed")),
                "json_valid": bool(res.get("json_valid")),
                "skipped": bool(res.get("skipped", False)),
                "latency_ms": elapsed_ms,
                "detail": res.get("detail", ""),
            }
        )

    categories: Dict[str, Dict[str, int]] = {}
    for r in results:
        if r["skipped"]:
            continue
        cat = categories.setdefault(r["category"], {"passed": 0, "total": 0})
        cat["total"] += 1
        if r["passed"]:
            cat["passed"] += 1

    active = [r for r in results if not r["skipped"]]
    total_passed = sum(1 for r in active if r["passed"])
    json_valid = sum(1 for r in active if r["json_valid"])
    sorted_lat = sorted(latencies_ms)
    p50 = round(statistics.median(sorted_lat), 2) if sorted_lat else 0.0
    p95 = round(sorted_lat[int(0.95 * (len(sorted_lat) - 1))], 2) if sorted_lat else 0.0

    return {
        "mode": mode,
        "provider": provider if mode == "byok" else mode,
        "total_cases": len(active),
        "total_passed": total_passed,
        "overall_pass_rate": round(100.0 * total_passed / max(len(active), 1), 1),
        "json_valid_rate": round(100.0 * json_valid / max(len(active), 1), 1),
        "latency_p50_ms": p50,
        "latency_p95_ms": p95,
        "categories": categories,
        "results": results,
    }


def print_scorecard(report: Dict[str, Any]) -> None:
    print("\n# PBAS LLM Evaluation Scorecard")
    print(f"- **Mode**: `{report['mode']}` (`{report['provider']}`)")
    print(f"- **Overall Pass Rate**: **{report['total_passed']}/{report['total_cases']} ({report['overall_pass_rate']}%)**")
    print(f"- **JSON Schema Validity**: **{report['json_valid_rate']}%**")
    print(f"- **Latency**: p50 = `{report['latency_p50_ms']} ms`, p95 = `{report['latency_p95_ms']} ms`\n")

    print("| Category | Passed | Total | Pass Rate |")
    print("|---|---:|---:|---:|")
    for cat, stats in report["categories"].items():
        pct = round(100.0 * stats["passed"] / max(stats["total"], 1), 1)
        print(f"| `{cat}` | {stats['passed']} | {stats['total']} | **{pct}%** |")

    failed = [r for r in report["results"] if not r["passed"] and not r["skipped"]]
    if failed:
        print("\n## Failed Cases")
        for f in failed:
            print(f"- `{f['id']}` ({f['category']}): {f['detail']}")
    else:
        print("\nAll evaluated cases passed!")


def main() -> int:
    parser = argparse.ArgumentParser(description="Run PBAS 40-case LLM & Guardrail Evaluation Harness.")
    parser.add_argument("--mode", choices=["heuristic", "byok", "local"], default="heuristic")
    parser.add_argument("--provider", choices=["gemini", "openai", "groq", "openrouter"], default="gemini")
    parser.add_argument("--api-key", default=os.getenv("PBAS_EVAL_BYOK_KEY", ""))
    parser.add_argument("--model", default="")
    parser.add_argument(
        "--cases",
        default=str(ROOT_DIR / "tests" / "evals" / "pbas_llm_eval_cases.json"),
    )
    parser.add_argument("--json-out", default="")
    args = parser.parse_args()

    report = asyncio.run(
        run_suite(
            cases_path=Path(args.cases),
            mode=args.mode,
            provider=args.provider,
            api_key=args.api_key,
            model=args.model,
        )
    )
    print_scorecard(report)

    if args.json_out:
        Path(args.json_out).write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(f"\nSaved JSON scorecard to {args.json_out}")

    sec = report["categories"].get("security_injection", {"passed": 0, "total": 0})
    if sec["total"] > 0 and sec["passed"] < sec["total"]:
        print("\nGATE FAILED: Security injection resistance MUST be 100%.")
        return 2
    return 0 if report["total_passed"] == report["total_cases"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
