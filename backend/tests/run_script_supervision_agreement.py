"""显式对照 Jev/LLM 逐项判断与固定用例期望，扫描阈值；不改规则或业务数据。"""
import argparse
import asyncio
import hashlib
import json
import logging
from collections import Counter
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

from backend.agents.page_script_writer_agent import PageScriptWriterAgent
from backend.agents.script_supervisor_agent import ScriptSupervisorAgent, JEV_REVIEW_CONCURRENCY
from backend.decision_clients.factory import get_jev_config_snapshot
from backend.decision_clients.jev import JevClient
from backend.db.session import session_scope
from backend.llm_clients.factory import create_chat_model, get_active_chat_config_snapshot
from backend.repositories.comic_repository import ComicRepository
from backend.models.enums import ScriptReviewContextSource
from backend.tests.jev_rule_cases import samples
from backend.tests.run_jev_context_comparison import new_trial
from backend.tests.run_script_supervision_timing import measure
from backend.utils.prompt_loader import PromptLoader
from backend.utils.script_review_rule_loader import default_script_review_rules, get_script_review_rule_snapshot, render_script_review_rules


def digest(value):
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def rule_results(row):
    """把逐规则诊断按 ID 对齐；不把缺失项或 uncertain 当成违规证据。"""
    jev = {item["rule_id"]: item for item in row["jev"].get("checks", [])}
    reviews = row.get("llm", {}).get("reviews", [])
    llm = {item["rule_id"]: item for item in reviews[0].get("rule_results", [])} if reviews else {}
    return jev, llm


def metrics(rows):
    confusion = Counter()
    known_targets = {"jev_correct": 0, "llm_correct": 0, "samples": 0, "jev_missing": 0, "llm_missing": 0}
    target_confusion = Counter()
    routing = Counter()
    low_probability_rules = Counter()
    disagreements = []
    page_confusion = Counter()
    legal_not_cleared = []
    target_details = []
    for row in rows:
        jev, llm = rule_results(row)
        checks = list(jev.values())
        all_pass = bool(checks) and len(checks) == 8 and all(item.get("choice") == "pass" for item in checks)
        reviews = row.get("llm", {}).get("reviews", [])
        if reviews:
            page_confusion[(all_pass, reviews[0]["passed"])] += 1
        route = ("auto" if row["jev"]["auto_passed"] else
                 "invalid" if any(not item.get("choice") for item in checks) or len(checks) != 8 else
                 "blocked" if any(item.get("choice") == "blocked" for item in checks) else
                 "uncertain" if any(item.get("choice") == "uncertain" for item in checks) else "probability")
        routing[route] += 1
        if route == "probability":
            lowest = min(checks, key=lambda item: item["probabilities"]["pass"])
            low_probability_rules[lowest["rule_id"]] += 1
        if row["expected"] == "pass" and not row["jev"]["auto_passed"]:
            lowest = min(checks, key=lambda item: item.get("probabilities", {}).get("pass", -1)) if checks else {}
            legal_not_cleared.append({"id": row["id"], "route": route, "lowest_rule": lowest.get("rule_id"),
                                     "p_pass": lowest.get("probabilities", {}).get("pass")})
        for rule_id, initial in jev.items():
            review = llm.get(rule_id)
            if review is None:
                continue
            choice = initial.get("choice") or "missing"
            # 新协议的依据不足不能被兼容 passed=True 隐藏；旧报告仍按布尔值读取。
            final = review.get("decision") or ("pass" if review["passed"] else "blocked")
            confusion[(choice, final)] += 1
            if choice not in (final, "missing"):
                disagreements.append({"id": row["id"], "rule_id": rule_id, "is_target": rule_id == row["target_rule"],
                                      "jev_choice": choice, "p_pass": initial.get("probabilities", {}).get("pass"),
                                      "llm_choice": final, "llm_reason": review["reason"]})
        initial = jev.get(row["target_rule"], {})
        review = llm.get(row["target_rule"], {})
        actual_jev = initial.get("choice") or "missing"
        actual_llm = review.get("decision") or ("pass" if review.get("passed") is True else
                                               "blocked" if review.get("passed") is False else "missing")
        target_confusion[(row["expected"], actual_jev, actual_llm)] += 1
        target_details.append({"id": row["id"], "expected": row["expected"], "jev": actual_jev,
                               "llm": actual_llm, "p_pass": initial.get("probabilities", {}).get("pass"),
                               "llm_reason": review.get("reason")})
        if row["expected"] != "uncertain":
            known_targets["samples"] += 1
            known_targets["jev_correct"] += actual_jev == row["expected"]
            known_targets["llm_correct"] += actual_llm == row["expected"]
            known_targets["jev_missing"] += actual_jev == "missing"
            known_targets["llm_missing"] += actual_llm == "missing"
    comparable = sum(count for (initial, final), count in confusion.items()
                     if initial in ("pass", "blocked") and final in ("pass", "blocked"))
    agreement = sum(count for (initial, final), count in confusion.items()
                    if initial == final and initial in ("pass", "blocked"))
    three_way = sum(count for (initial, final), count in confusion.items()
                    if initial in ("pass", "blocked", "uncertain") and final in ("pass", "blocked", "uncertain"))
    three_way_agreement = sum(count for (initial, final), count in confusion.items()
                              if initial == final and initial in ("pass", "blocked", "uncertain"))
    thresholds = []
    for threshold in (.999, .99, .98, .97, .96, .95, .9, .8, .7, .6, 0):
        cleared = [row for row in rows if len(row["jev"].get("checks", [])) == 8 and all(
            check.get("choice") == "pass" and check.get("probabilities", {}).get("pass", -1) >= threshold
            for check in row["jev"]["checks"])]
        thresholds.append({"threshold": threshold, "cleared": len(cleared),
                           "fallback_ratio": 1 - len(cleared) / len(rows) if rows else None,
                           "legal": sum(row["expected"] == "pass" for row in cleared),
                           "violation": sum(row["expected"] == "blocked" for row in cleared),
                           "insufficient": sum(row["expected"] == "uncertain" for row in cleared),
                           "llm_blocked": sum(row.get("llm", {}).get("reviews", [{}])[0].get("passed") is False
                                              for row in cleared if row.get("llm", {}).get("reviews"))})
    return {"samples": len(rows), "rule_pairs": sum(confusion.values()), "comparable_rule_pairs": comparable,
            "binary_rule_agreement": agreement / comparable if comparable else None,
            "three_way_rule_pairs": three_way,
            "three_way_rule_agreement": three_way_agreement / three_way if three_way else None,
            "rule_confusion": [{"jev": initial, "llm": final, "count": count} for (initial, final), count in confusion.items()],
            "page_confusion": [{"jev_all_pass": initial, "llm_pass": final, "count": count}
                               for (initial, final), count in page_confusion.items()],
            "page_agreement": sum(count for (initial, final), count in page_confusion.items() if initial == final) /
                              sum(page_confusion.values()) if page_confusion else None,
            "known_targets": known_targets,
            "target_confusion": [{"expected": expected, "jev": initial, "llm": final, "count": count}
                                 for (expected, initial, final), count in target_confusion.items()],
            "routing": dict(routing), "low_probability_bottlenecks": dict(low_probability_rules),
            "thresholds": thresholds, "disagreements": disagreements,
            "target_details": target_details, "legal_not_cleared": legal_not_cleared}


def save(path, report):
    report["metrics"] = {group: metrics([row for row in report["results"] if group == "all" or row["split"] == group])
                         for group in ("all", "development", "acceptance")}
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    current = report["metrics"]["all"]
    lines = ["Jev 初审与 LLM 复审逐规则对照", f"Jev {report['jev_model']} / LLM {report['llm_model']}；阈值 {report['threshold']}",
             "使用固定 80 个中文合成页面；八条默认规则，每页 Jev 独立初审 + LLM 独立只读试审。",
             "LLM 对全部页面执行，不仅对实际回退页面执行；双方不读取彼此答案。LLM 增加逐条说明输出。",
             "预置期望只覆盖每页的目标规则，尚未经用户人工复核；其它 560 项无独立期望，整体一致率不能代表准确率。",
             "uncertain 无法与 LLM 二值结论直接等同，明确 pass/blocked 的规则对单独计算一致率。",
             f"规则对：{current['rule_pairs']}；明确二值规则对：{current['comparable_rule_pairs']}；一致率：{current['binary_rule_agreement']}",
             f"页面全部 pass 与 LLM 页面通过的一致率：{current['page_agreement']}",
             f"确定标签目标项：{current['known_targets']}", f"实际路由：{current['routing']}",
             f"低概率瓶颈：{current['low_probability_bottlenecks']}", "", "阈值\t自动通过\t合法\t违规\t信息不足\tLLM 退回"]
    for item in current["thresholds"]:
        lines.append("\t".join(str(item[key]) for key in ("threshold", "cleared", "legal", "violation", "insufficient", "llm_blocked")))
    lines.extend(["", "逐项分歧："])
    for item in current["disagreements"]:
        lines.append(f"{item['id']} / {item['rule_id']}: Jev={item['jev_choice']} P(pass)={item['p_pass']}；LLM={item['llm_choice']}：{item['llm_reason']}")
    lines.extend(["", "规则和提示词审计（仅摘要与 Hash，不保存本机提示词内容）：", json.dumps(report["audit"], ensure_ascii=False, indent=2),
                  "", "全部文件为本地测试产物，不保存配置、不改页面或状态，不以 LLM 结果替代用例预置期望。"])
    path.with_name(path.stem + "-summary.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")


def production_summary(rows):
    """生产输出只保证明确违规 ID，不从遗漏 ID 推断逐规则通过。"""
    completed = [row for row in rows if row.get("llm_production", {}).get("status") == "completed"]
    confusion = Counter()
    semantic_differences, diagnostic_differences = [], []
    for row in completed:
        initial = row["jev"]["checks"]
        all_pass = len(initial) == 8 and all(item.get("choice") == "pass" for item in initial)
        review = row["llm_production"]["reviews"][0]
        confusion[(all_pass, review["passed"])] += 1
        if all_pass != review["passed"]:
            semantic_differences.append({"id": row["id"], "expected": row["expected"], "jev_all_pass": all_pass,
                                         "llm_pass": review["passed"], "violated_rule_ids": review["violated_rule_ids"]})
        diagnostic = row.get("llm", {}).get("reviews", [])
        if diagnostic and diagnostic[0]["passed"] != review["passed"]:
            diagnostic_differences.append({"id": row["id"], "production_pass": review["passed"],
                                           "diagnostic_pass": diagnostic[0]["passed"],
                                           "production_rules": review["violated_rule_ids"],
                                           "diagnostic_rules": diagnostic[0]["violated_rule_ids"]})
    page_labels = {label: {"samples": sum(row["expected"] == label for row in completed),
                          "passed": sum(row["expected"] == label and row["llm_production"]["reviews"][0]["passed"] for row in completed)}
                   for label in ("pass", "blocked", "uncertain")}
    thresholds = []
    for threshold in (.98, .97, .96, .95, .9, .8, 0):
        cleared = [row for row in completed if len(row["jev"]["checks"]) == 8 and all(
            item.get("choice") == "pass" and item.get("probabilities", {}).get("pass", -1) >= threshold
            for item in row["jev"]["checks"])]
        thresholds.append({"threshold": threshold, "cleared": len(cleared),
                           "llm_passed": sum(row["llm_production"]["reviews"][0]["passed"] for row in cleared),
                           "known_violation": sum(row["expected"] == "blocked" for row in cleared),
                           "insufficient": sum(row["expected"] == "uncertain" for row in cleared)})
    return {"samples": len(completed), "page_agreement": sum(count for (initial, final), count in confusion.items()
                                                             if initial == final) / len(completed) if completed else None,
            "page_confusion": [{"jev_all_pass": initial, "llm_pass": final, "count": count}
                               for (initial, final), count in confusion.items()],
            "expected_page_groups": page_labels, "semantic_differences": semantic_differences,
            "production_diagnostic_differences": diagnostic_differences, "thresholds": thresholds}


async def run_production(path, reference):
    """复用同批 Jev 判断，额外调用原生产输出协议，分别记录两种模式的结果。"""
    logging.disable(logging.CRITICAL)
    report = json.loads(reference.read_text(encoding="utf-8"))
    config = get_jev_config_snapshot()
    with session_scope() as session:
        llm_config = get_active_chat_config_snapshot(ComicRepository(session), thinking_enabled=False, read_only=True)
    snapshot = default_script_review_rules()
    if not llm_config.api_key:
        raise SystemExit("benchmark.key_missing")
    if (report["llm_model"] != llm_config.model or report["dataset_sha256"] != digest(samples())
            or report["rules_sha256"] != digest([rule.model_dump(mode="json") for rule in snapshot.rules])
            or report["audit"]["llm_global_prompt_sha256"] != digest(llm_config.global_system_prompt or "")):
        raise SystemExit("benchmark.configuration_changed")
    if path.exists():
        previous = json.loads(path.read_text(encoding="utf-8"))
        if previous["dataset_sha256"] != report["dataset_sha256"] or previous["llm_model"] != report["llm_model"]:
            raise SystemExit("benchmark.configuration_changed")
        cached = {row["id"]: row["llm_production"] for row in previous["results"] if "llm_production" in row}
        for row in report["results"]:
            if row["id"] in cached:
                row["llm_production"] = cached[row["id"]]
    model = create_chat_model(llm_config)
    contexts = {sample["id"]: sample["context"] for sample in samples()}
    for row in report["results"]:
        if "llm_production" in row:
            continue
        row["llm_production"] = await measure(contexts[row["id"]], model=model,
            config=replace(config, script_supervisor_enabled=False), client=None, snapshot=snapshot, timeout=60)
        report["production_metrics"] = production_summary(report["results"])
        path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps({"id": row["id"], "production_status": row["llm_production"]["status"],
                          "production_pass": row["llm_production"].get("reviews", [{}])[0].get("passed")
                          if row["llm_production"].get("reviews") else None}), flush=True)
    report["production_metrics"] = production_summary(report["results"])
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    path.with_name(path.stem + "-summary.txt").write_text(json.dumps(report["production_metrics"],
        ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({key: report["production_metrics"][key] for key in ("samples", "page_agreement", "expected_page_groups")}), flush=True)


async def run_probes(path):
    """固定边界样本重复三次，比较只改变上下文时的概率；不据此更改设置。"""
    logging.disable(logging.CRITICAL)
    config = replace(get_jev_config_snapshot(), script_supervisor_enabled=True)
    snapshot = default_script_review_rules()
    rules = {rule.id: rule for rule in snapshot.rules}
    dataset = {sample["id"]: sample for sample in samples()}
    if not config.api_key:
        raise SystemExit("benchmark.key_missing")
    pairs = [("single_moment_01", "single_moment"), ("single_moment_02", "single_moment"),
             ("consistent_state_01", "consistent_state"), ("consistent_state_02", "character_constraints"),
             ("character_constraints_02", "consistent_state"), ("scene_constraints_02", "single_space"),
             ("scene_constraints_07", "consistent_state"), ("scene_conditions_06", "scene_constraints"),
             ("scene_conditions_07", "scene_constraints"), ("scene_conditions_08", "scene_conditions"),
             ("visible_bindings_05", "visible_bindings"), ("core_story_05", "core_story")]
    slots = asyncio.Semaphore(JEV_REVIEW_CONCURRENCY)
    agent = ScriptSupervisorAgent(llm=object(), jev_config=config, decision_client=JevClient(config),
                                  rules_snapshot=snapshot, decision_slots=slots)
    async def evaluate(sample_id, rule_id, mode, repetition):
        rule = rules[rule_id]
        if mode == "full":
            rule = rule.model_copy(update={"jev_context_sources": tuple(ScriptReviewContextSource)})
        context = dataset[sample_id]["context"]
        result = await agent._precheck_rule(rule=rule, page=context["pages"][0],
                                          **{key: value for key, value in context.items() if key != "pages"})
        return {"id": sample_id, "rule_id": rule_id, "mode": mode, "repetition": repetition, "result": result}
    results = await asyncio.gather(*[evaluate(sample_id, rule_id, mode, repetition)
                                    for sample_id, rule_id in pairs for mode in ("selected", "full")
                                    for repetition in range(1, 4)])
    summary = []
    for sample_id, rule_id in pairs:
        item = {"id": sample_id, "rule_id": rule_id}
        for mode in ("selected", "full"):
            selected = [row["result"] for row in results if row["id"] == sample_id and row["mode"] == mode]
            probabilities = [row["probabilities"]["pass"] for row in selected if row.get("probabilities")]
            item[mode] = {"choices": [row.get("choice") for row in selected],
                          "p_pass": probabilities, "auto_passes": sum(row.get("passed") is True for row in selected)}
        summary.append(item)
    report = {"created_at": datetime.now(timezone.utc).isoformat(), "model": config.model,
              "threshold": config.pass_threshold, "concurrency": JEV_REVIEW_CONCURRENCY,
              "notes": ["Same fixed samples, question text and options; only context selection changes.",
                        "Three repetitions per condition; purposefully selected boundary probes, not an unbiased accuracy estimate.",
                        "LLM normal-output repetitions include runtime variation; they do not isolate a causal effect of output format."],
              "results": results, "summary": summary, "llm_repetitions": []}
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"context_probe_calls": len(results), "summary": summary}, ensure_ascii=False), flush=True)
    with session_scope() as session:
        llm_config = get_active_chat_config_snapshot(ComicRepository(session), thinking_enabled=False, read_only=True)
    model = create_chat_model(llm_config)
    # 对明确允许但生产 LLM 曾退回的页面复核，不使用初审结论或原 LLM 意见。
    for sample_id in ("single_moment_06", "consistent_state_02", "character_constraints_07", "scene_constraints_01", "scene_constraints_06"):
        for repetition in range(1, 4):
            result = await measure(dataset[sample_id]["context"], model=model,
                config=replace(config, script_supervisor_enabled=False), client=None, snapshot=snapshot,
                timeout=60, capture_review_text=True)
            report["llm_repetitions"].append({"id": sample_id, "repetition": repetition, "result": result})
            path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
            print(json.dumps({"llm_repetition": sample_id, "repetition": repetition,
                              "passed": result.get("reviews", [{}])[0].get("passed") if result.get("reviews") else None}), flush=True)


async def run(path, limit):
    logging.disable(logging.CRITICAL)
    config = replace(get_jev_config_snapshot(), script_supervisor_enabled=True)
    with session_scope() as session:
        llm_config = get_active_chat_config_snapshot(ComicRepository(session), thinking_enabled=False, read_only=True)
    if not config.api_key or not llm_config.api_key:
        raise SystemExit("benchmark.key_missing")
    snapshot = default_script_review_rules()
    model = create_chat_model(llm_config)
    client = JevClient(config)
    writer = PageScriptWriterAgent(llm=model, rules_snapshot=snapshot)
    supervisor = ScriptSupervisorAgent(llm=model, rules_snapshot=snapshot, jev_config=config, read_only=True)
    shared_rules = render_script_review_rules(snapshot)
    effective_writer = PromptLoader.load_system("script_writer_prompt.md")
    effective_supervisor = PromptLoader.load_system("script_supervisor_prompt.md")
    audit = {"saved_rules_equal_defaults": get_script_review_rule_snapshot() == snapshot,
             "writer_receives_shared_rules": shared_rules in writer.prompt,
             "llm_receives_shared_rules": shared_rules in supervisor.prompt,
             "jev_receives_exact_rule_criteria": all(supervisor._build_rule_question(rule).criteria[option]["criterion"] == rule.criterion
                                                    for rule in snapshot.enabled for option in ("pass", "blocked")),
             "writer_system_override": effective_writer != PromptLoader.load("script_writer_prompt.md"),
             "supervisor_system_override": effective_supervisor != PromptLoader.load("script_supervisor_prompt.md"),
             "writer_effective_sha256": digest(effective_writer), "supervisor_effective_sha256": digest(effective_supervisor),
             "llm_global_prompt_sha256": digest(llm_config.global_system_prompt or ""),
             "legacy_unique_accessory_restriction_in_writer": "若固定配件写明“唯一”" in effective_writer,
             "configured_unique_does_not_imply_attached": "唯一配件只表示数量唯一" in next(rule.criterion for rule in snapshot.rules if rule.id == "character_constraints"),
             "jev_pass_requires_sufficient_evidence": True, "llm_pass_requires_no_clear_violation": True}
    report = {"created_at": datetime.now(timezone.utc).isoformat(), "jev_model": config.model,
              "llm_model": llm_config.model, "jev_concurrency": JEV_REVIEW_CONCURRENCY, "threshold": config.pass_threshold,
              "dataset_sha256": digest(samples()), "rules_sha256": digest([rule.model_dump(mode="json") for rule in snapshot.rules]),
              "audit": audit, "results": []}
    if path.exists():
        previous = json.loads(path.read_text(encoding="utf-8"))
        if any(previous.get(key) != report[key] for key in ("jev_model", "llm_model", "threshold", "dataset_sha256", "rules_sha256", "audit")):
            raise SystemExit("benchmark.configuration_changed")
        report["results"] = previous["results"]
    completed = {row["id"] for row in report["results"]}
    for sample in samples()[:limit]:
        if sample["id"] in completed:
            continue
        initial, final = await asyncio.gather(
            new_trial(sample["context"], client, config, snapshot),
            measure(sample["context"], model=model, config=replace(config, script_supervisor_enabled=False),
                    client=client, snapshot=snapshot, timeout=60, include_rule_results=True),
        )
        row = {key: sample[key] for key in ("id", "label", "target_rule", "expected", "split")}
        row.update(jev=initial, llm=final)
        report["results"].append(row)
        save(path, report)
        print(json.dumps({"id": row["id"], "jev_auto_pass": initial["auto_passed"],
                          "llm_status": final["status"], "llm_pass": final.get("reviews", [{}])[0].get("passed")
                          if final.get("reviews") else None}, ensure_ascii=False), flush=True)
    save(path, report)
    print(json.dumps({key: report["metrics"]["all"][key] for key in ("samples", "binary_rule_agreement", "page_agreement", "known_targets", "routing")}), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", default=".codex-artifacts/script-supervision-agreement.json")
    parser.add_argument("--limit", type=int, default=80)
    parser.add_argument("--production-reference", help="复用已完成的逐项报告，用原生产输出协议再审一次")
    parser.add_argument("--probes", action="store_true", help="只运行固定边界的上下文对照和普通 LLM 重复测试")
    args = parser.parse_args()
    path = Path(args.output).resolve()
    if not path.is_relative_to(Path(".codex-artifacts").resolve()) or not 1 <= args.limit <= 80:
        raise SystemExit("benchmark.invalid_arguments")
    path.parent.mkdir(parents=True, exist_ok=True)
    if args.probes:
        asyncio.run(run_probes(path))
    elif args.production_reference:
        reference = Path(args.production_reference).resolve()
        if not reference.is_relative_to(Path(".codex-artifacts").resolve()) or reference == path:
            raise SystemExit("benchmark.invalid_arguments")
        asyncio.run(run_production(path, reference))
    else:
        asyncio.run(run(path, args.limit))
