"""显式的三组真实模型对照；只读取配置，样本与产物均为合成数据。"""
import argparse
import asyncio
import hashlib
import json
import logging
import time
from copy import deepcopy
from dataclasses import replace
from pathlib import Path

from backend.decision_clients.factory import get_jev_config_snapshot
from backend.agents.script_supervisor_agent import JEV_REVIEW_CONCURRENCY
from backend.decision_clients.jev import JevClient
from backend.db.session import session_scope
from backend.llm_clients.factory import create_chat_model, get_active_chat_config_snapshot
from backend.repositories.comic_repository import ComicRepository
from backend.tests.jev_rule_cases import samples as regression_samples
from backend.tests.script_review_acceptance_cases import samples as acceptance_samples
from backend.tests.run_script_supervision_timing import UsageRecorder, TimingSupervisor
from backend.tests.run_jev_context_comparison import percentile
from backend.utils.script_review_rule_loader import default_script_review_rules
from backend.utils.prompt_loader import PromptLoader


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()


async def measure(context, *, model, config, snapshot, timeout):
    """记录实际完整路径；不把缓存结果或串行耗时之和冒充墙钟。"""
    recorder = UsageRecorder()
    agent = TimingSupervisor(llm=model, jev_config=config, decision_client=JevClient(config),
                             rules_snapshot=snapshot, recorder=recorder, read_only=True)
    started = time.monotonic()
    try:
        async with asyncio.timeout(timeout):
            result = await agent.review_section_pages(**deepcopy(context))
        outcome = {"status": "completed", "reviews": result["reviews"]}
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        outcome = {"status": "failed", "reason_code": getattr(exc, "code", None) or
                   ("benchmark.timeout" if isinstance(exc, TimeoutError) else "benchmark.llm_failed"),
                   "error_type": type(exc).__name__}
    outcome.update(elapsed_ms=round((time.monotonic() - started) * 1000), llm_calls=recorder.calls,
                   llm_usage=recorder.usage, llm_models=sorted(recorder.models),
                   diagnostics=agent.diagnostics)
    return outcome


def summarize(rows):
    """明确标签、未知标签、模型失败分别统计，LLM 不作为金标准。"""
    summary = {}
    for path in ("llm", "hybrid"):
        measured = [row for row in rows if path in row]
        complete = [row for row in measured if row[path]["status"] == "completed"]
        elapsed = [row[path]["elapsed_ms"] for row in complete]
        legal = [row for row in complete if row["expected"] == "pass"]
        bad = [row for row in complete if row["expected"] == "blocked"]
        reviews = [row[path]["reviews"][0] for row in complete]
        stages = [stage for row in measured for stage in row[path]["diagnostics"].values()]
        checks = [check for stage in stages for check in stage["jev"]["rule_results"]]
        llm_checks = [check for stage in stages for check in stage["llm"].get("rule_results", [])]
        fallback = sum(review.get("review_source") == "llm" for review in reviews)
        summary[path] = {
            "attempted": len(measured), "completed": len(complete), "failed": len(measured) - len(complete),
            "legal_pages": len(legal), "false_rejections": sum(not row[path]["reviews"][0]["passed"] for row in legal),
            "known_violation_pages": len(bad), "violation_final_passes": sum(row[path]["reviews"][0]["passed"] for row in bad),
            "violation_auto_passes": sum(row[path]["reviews"][0].get("review_source") == "jev" for row in bad),
            "jev_auto_passes": sum(review.get("review_source") == "jev" for review in reviews),
            "fallback_ratio": fallback / len(complete) if complete else None,
            "jev_uncertain": sum(check.get("choice") == "uncertain" for check in checks),
            "jev_failed": sum(check.get("status") == "failed" for check in checks),
            "llm_uncertain": sum(check.get("decision") == "uncertain" for check in llm_checks) if llm_checks else None,
            "llm_calls": sum(row[path]["llm_calls"] for row in measured),
            "jev_evaluations": sum("elapsed_ms" in check for check in checks),
            "llm_usage": {key: sum(row[path]["llm_usage"][key] for row in measured) for key in ("input_tokens", "output_tokens")},
            "jev_usage": {key: sum((stage["jev"].get("usage") or {}).get(key, 0) for stage in stages)
                          for key in ("input_tokens", "output_tokens")},
            "average_ms": round(sum(elapsed) / len(elapsed), 2) if elapsed else None,
            "p50_ms": percentile(elapsed, .5) if elapsed else None, "p95_ms": percentile(elapsed, .95) if elapsed else None,
            "total_wall_ms": sum(row[path]["elapsed_ms"] for row in measured),
            "actual_llm_models": sorted({model for row in measured for model in row[path]["llm_models"]}),
        }
    return summary


def save(path, report):
    report["summary"] = summarize(report["results"])
    report["groups"] = {split: summarize([row for row in report["results"] if row["split"] == split])
                        for split in sorted({row["split"] for row in report["results"]})}
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")


async def run(args):
    logging.disable(logging.CRITICAL)
    # 新协议不能冒充旧实现；基线两组必须从改动前冻结的源码运行。
    if args.variant != "optimized" and hasattr(TimingSupervisor, "_derive_review"):
        raise SystemExit("benchmark.baseline_snapshot_required")
    config = get_jev_config_snapshot()
    with session_scope() as session:
        llm_config = get_active_chat_config_snapshot(ComicRepository(session), thinking_enabled=False, read_only=True)
    if not config.api_key or not llm_config.api_key:
        raise SystemExit("benchmark.key_missing")
    if args.variant != "baseline":
        llm_config = replace(llm_config, global_system_prompt="")
    snapshot = default_script_review_rules()
    cases = regression_samples() + acceptance_samples()
    if args.boundaries:
        ids = {"single_moment_06", "consistent_state_02", "character_constraints_07", "scene_constraints_01", "scene_constraints_06",
               "fresh_single_space_02", "fresh_visible_bindings_02", "fresh_character_constraints_02", "scene_conditions_08"}
        cases = [{**deepcopy(case), "id": case["id"] + f"_repeat_{repeat}", "split": "boundary_repeats"}
                 for case in cases if case["id"] in ids for repeat in range(1, 4)]
    if args.limit:
        cases = cases[:args.limit]
    path = Path(args.output).resolve()
    if ".codex-artifacts" not in path.parts:
        raise SystemExit("benchmark.artifact_path_required")
    path.parent.mkdir(parents=True, exist_ok=True)
    audit = {"variant": args.variant, "dataset_sha256": digest(cases), "rules_sha256": digest([rule.model_dump(mode="json") for rule in snapshot.rules]),
             "global_prompt_sha256": digest(llm_config.global_system_prompt or ""), "llm_model": llm_config.model,
             "jev_model": config.model, "threshold": config.pass_threshold, "concurrency": JEV_REVIEW_CONCURRENCY,
             "supervisor_prompt_sha256": digest(PromptLoader.load_system("script_supervisor_prompt.md")),
             "choice_prompt_sha256": digest([PromptLoader.load(name) for name in
                 ("jev_script_review_protocol.md", "jev_script_review_questions.json")]),
             "review_protocol_sha256": digest([PromptLoader.load(name) for name in
                 ("script_review_fact_input.md", "script_review_assessment_protocol.md",
                  "script_review_rules_context.md", "script_visual_context_protocol.md")])}
    report = {"audit": audit, "results": []}
    if path.exists():
        report = json.loads(path.read_text(encoding="utf-8"))
        if report["audit"] != audit:
            raise SystemExit("benchmark.configuration_changed")
    cached = {row["id"]: row for row in report["results"]}
    model = create_chat_model(llm_config)
    for index, case in enumerate(cases):
        row = cached.get(case["id"])
        if row is None:
            row = {key: case[key] for key in ("id", "target_rule", "split", "expected")}
            report["results"].append(row)
        for mode in (("llm", "hybrid") if index % 2 else ("hybrid", "llm")):
            if mode in row:
                continue
            selected = replace(config, script_supervisor_enabled=mode == "hybrid")
            row[mode] = await measure(case["context"], model=model, config=selected, snapshot=snapshot, timeout=args.timeout)
            save(path, report)
        print(f"{args.variant} {index + 1}/{len(cases)} {case['id']}", flush=True)
    print(json.dumps(report["summary"], ensure_ascii=False), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--variant", choices=("baseline", "isolated", "optimized"), required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--limit", type=int)
    parser.add_argument("--timeout", type=float, default=60)
    parser.add_argument("--boundaries", action="store_true")
    asyncio.run(run(parser.parse_args()))
