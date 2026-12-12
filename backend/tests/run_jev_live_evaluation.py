"""显式运行的中文合成样本实测；凭据只从设置 SQLite 读取，不运行于 pytest。"""
import argparse
import asyncio
from copy import deepcopy
from dataclasses import replace
import json
from pathlib import Path
import time

from backend.agents.script_supervisor_agent import ScriptSupervisorAgent
from backend.decision_clients.factory import get_jev_config_snapshot
from backend.decision_clients.jev import JevClient
from backend.decision_clients.models import ChoiceQuestion, NoulQuestion, ScoreQuestion
from backend.i18n.errors import AppError
from backend.tests.jev_semantic_cases import CASES, case_context, review_context
from backend.models.script_review_rules import ScriptReviewRule, ScriptReviewRuleSnapshot
from backend.utils.script_review_rule_loader import default_script_review_rules
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]


async def run(report_path):
    config = replace(get_jev_config_snapshot(), script_supervisor_enabled=True)
    if not config.api_key:
        raise AppError("jev.key_missing")
    client = JevClient(config)
    # 通用层的三类问题也真实验证，但不包含故事或凭据。
    protocol = await client.evaluate({"value": 1}, {
        "choice": ChoiceQuestion(instructions="Select whether value equals one.", criteria={"yes": "value is one", "no": "value differs"}),
        "noul": NoulQuestion(instructions="Is value equal to one?"),
        "score": ScoreQuestion(instructions="Rate the match to value equals one.", criteria=["no match", "match"]),
    })
    default_rules = default_script_review_rules()
    samples = [(name, valid, case_context(changes), default_rules) for name, valid, changes in CASES]
    empty = review_context()
    empty["pages"][0].update(character_keys=[], characters="无人物", clothing="无", character_action="无", dialogue="无",
                             summary="空书房桌面有一把铜钥匙", composition="木桌和钥匙近景")
    empty["current_section"]["page_plan"][0]["beat"] = "空书房桌面有铜钥匙"
    empty["outline"] = "在林澄进门前，空书房的木桌上放着铜钥匙。"
    samples.append(("valid_no_people", True, empty, default_rules))
    rebound = review_context()
    rebound["section_scenes"].append({**rebound["section_scenes"][0], "scene_key": "hall", "name": "走廊",
                                     "environment_details": "灰石墙的走廊，木门"})
    rebound["pages"][0].update(scene_key="hall", scene="灰石墙走廊与木门", composition="林澄站在走廊中间，手中钥匙清晰可见")
    samples.append(("valid_manual_rebind", True, rebound, default_rules))
    custom = ScriptReviewRule(id=str(uuid4()), name="合成对白约束", criterion="本页 dialogue 必须严格为无，不能出现任何对白或旁白。",
        allowed_examples="dialogue=无", blocked_examples="dialogue=找到了。")
    with_custom = ScriptReviewRuleSnapshot.from_rules([*default_rules.rules, custom])
    samples.append(("invalid_custom_dialogue", False, review_context(), with_custom))
    silent = review_context(); silent["pages"][0]["dialogue"] = "无"
    samples.append(("valid_custom_dialogue", True, silent, with_custom))
    disabled_custom = ScriptReviewRuleSnapshot.from_rules([*default_rules.rules, custom.model_copy(update={"enabled": False})])
    samples.append(("valid_custom_disabled", True, review_context(), disabled_custom))
    disabled_condition = ScriptReviewRuleSnapshot.from_rules([rule.model_copy(update={"enabled": False}) if rule.id == "scene_conditions" else rule for rule in default_rules.rules])
    weather = review_context(); weather["pages"][0]["scene_conditions"]["weather"] = "无雨"
    weather["pages"][0]["scene"] += "，窗外正在下雨"
    samples.append(("valid_scene_condition_disabled", True, weather, disabled_condition))
    results = []
    started = time.monotonic()
    for name, valid, context, rules_snapshot in samples:
        captured = {}
        class Capture:
            async def evaluate(self, state, questions):
                response = await client.evaluate(state, questions)
                captured["response"] = response
                return response
        agent = ScriptSupervisorAgent(llm=object(), jev_config=config, decision_client=Capture(), rules_snapshot=rules_snapshot)
        # 这里的回退仅记录路由，不用另一个模型作为中文判断真值。
        async def fallback(*, pages, readonly_pages, **kwargs):
            response = captured.get("response")
            blocked = [key for key, answer in response.answers.items() if answer.choice == "blocked"] if response else []
            ids = (blocked or [rules_snapshot.enabled[0].id]) if not valid else []
            return {"reviews": [{"page_no": page["page_no"], "passed": valid, "summary": "合成样本参考结论",
                                 "revision_suggestions": [] if valid else ["修正样本中的已知阻断错误"],
                                 "violated_rule_ids": ids} for page in pages]}
        agent._review_with_llm = fallback
        sample_started = time.monotonic()
        outcome = await agent.review_section_pages(**deepcopy(context))
        response = captured.get("response")
        result = {"id": name, "expected_valid": valid, "auto_passed": outcome["reviews"][0]["review_source"] == "jev",
                  "elapsed_ms": round((time.monotonic() - sample_started) * 1000),
                  "model": response.model if response else None,
                  "usage": response.usage.model_dump() if response else None,
                  "answers": {key: answer.model_dump(mode="json") for key, answer in response.answers.items()} if response else {},
                  "request_failed": response is None}
        results.append(result)
        print(json.dumps({key: value for key, value in result.items() if key not in ("answers", "usage")}), flush=True)
    summary = {
        "model": protocol.model, "threshold": config.pass_threshold, "total": len(results),
        "valid": sum(item["expected_valid"] for item in results),
        "invalid": sum(not item["expected_valid"] for item in results),
        "missed_invalid": sum(item["auto_passed"] and not item["expected_valid"] for item in results),
        "valid_blocked_by_jev": sum(item["expected_valid"] and any(answer["choice"] == "blocked" for answer in item["answers"].values()) for item in results),
        "valid_needing_llm": sum(item["expected_valid"] and not item["auto_passed"] for item in results),
        "llm_fallback_ratio": sum(not item["auto_passed"] for item in results) / len(results),
        "failed_requests": sum(item["request_failed"] for item in results),
        "total_seconds": round(time.monotonic() - started, 3),
        "note": "Small synthetic Chinese sample; fallback is a reference stub, not a measured LLM outcome. Threshold is not measured accuracy.",
    }
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps({"summary": summary, "results": results}, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False), flush=True)
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", required=True)
    args = parser.parse_args()
    path = Path(args.report).resolve()
    path.relative_to(ROOT / ".codex-artifacts")
    try:
        asyncio.run(run(path))
    except AppError as error:
        print(json.dumps({"error_code": error.code}), flush=True)
        raise SystemExit(1) from None
