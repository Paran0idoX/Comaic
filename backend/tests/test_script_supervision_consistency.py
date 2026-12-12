"""生成标准、证据协议与依据不足路由的离线回归。"""
import asyncio
import json
from copy import deepcopy
from dataclasses import replace

import pytest
from pydantic import BaseModel

from backend.agents.page_script_writer_agent import PageScriptWriterAgent
from backend.agents.script_supervisor_agent import ScriptSupervisorAgent
from backend.agents.script_review_context import build_review_facts, resolve_json_pointer
from backend.agents.script_prompt_formatters import format_section_characters
from backend.agents.script_agent_models import PageScriptItem
from backend.decision_clients.models import JevConfigInput
from backend.i18n.errors import AppError
from backend.llm_clients.factory import LLMConfigInput
from backend.models.enums import LLMProvider
from backend.tests.jev_semantic_cases import review_context
from backend.tests.script_review_mock import assessment_page
from backend.tests.script_review_acceptance_cases import samples
from backend.utils.prompt_loader import PromptLoader
from backend.utils.script_review_rule_loader import default_script_review_rules
from backend.utils.script_writer_prompt import load_writer_prompt


def supervisor(*, trial=False, retries=1):
    return ScriptSupervisorAgent(llm=object(), jev_config=JevConfigInput(), read_only=True,
                                 rules_snapshot=default_script_review_rules(), include_rule_results=trial,
                                 max_structured_retries=retries)


def attach(agent, responses, messages=None):
    class LLM:
        calls = 0

        async def ainvoke(self, payload, config=None):
            if messages is not None:
                messages.append(payload["messages"][0].content)
            self.calls += 1
            return {"structured_response": {"reviews": deepcopy(responses[min(self.calls - 1, len(responses) - 1)])}}
    agent._agent = LLM()
    return agent._agent


@pytest.mark.asyncio
async def test_production_and_trial_have_identical_prompt_schema_and_input():
    context = review_context()
    normal, trial = supervisor(), supervisor(trial=True)
    assert normal.prompt == trial.prompt and normal._response_model is trial._response_model
    messages = []
    for agent in (normal, trial):
        attach(agent, [[assessment_page(context["pages"][0], agent.rules_snapshot)]], messages)
    left = await normal.review_section_pages(**context)
    right = await trial.review_section_pages(**context)
    assert messages[0] == messages[1] and left == right
    assert len(left["reviews"][0]["rule_results"]) == 8


@pytest.mark.asyncio
async def test_uncertain_does_not_revise_or_claim_confirmed_pass():
    context = review_context()
    agent = supervisor()
    attach(agent, [[assessment_page(context["pages"][0], agent.rules_snapshot, uncertain=["core_story"]) ]])
    review = (await agent.review_section_pages(**context))["reviews"][0]
    assert review["passed"] is True and review["revision_suggestions"] == [] and review["violated_rule_ids"] == []
    assert review["summary_code"] == "script.review.llm_uncertain"
    check = next(item for item in review["rule_results"] if item["rule_id"] == "core_story")
    assert check["decision"] == "uncertain" and check["passed"] is True and check["evidence"] == []


@pytest.mark.asyncio
async def test_blocked_evidence_and_feedback_are_derived_only_from_blocked_rules():
    context = review_context()
    agent = supervisor()
    page = assessment_page(context["pages"][0], agent.rules_snapshot,
                           blocked=["consistent_state"], uncertain=["core_story"])
    attach(agent, [[page]])
    review = (await agent.review_section_pages(**context))["reviews"][0]
    assert review["passed"] is False and review["violated_rule_ids"] == ["consistent_state"]
    assert review["revision_suggestions"] == ["按启用规则修正本页"]
    check = next(item for item in review["rule_results"] if item["rule_id"] == "consistent_state")
    assert check["evidence"][0]["quote"] == context["pages"][0]["character_action"]


@pytest.mark.parametrize("invalid", ["quote", "path", "escape", "negative_index", "only_context", "readonly",
                                     "missing_rule", "duplicate_rule", "foreign_rule", "nonblocked_revision",
                                     "missing_evidence", "missing_revision", "blank_reason", "long_reason", "extra_boolean"])
@pytest.mark.asyncio
async def test_invalid_outputs_cannot_pass_and_do_not_log_story(invalid, caplog):
    context = review_context()
    context["pages"][0]["character_action"] = "SYNTHETIC_PRIVATE_STORY: 林澄握钥匙"
    agent = supervisor()
    page = assessment_page(context["pages"][0], agent.rules_snapshot, blocked=["single_space"])
    check = page["rule_results"][0]
    if invalid == "quote": check["evidence"][0]["quote"] = "虚构原文 SYNTHETIC_PRIVATE_STORY"
    if invalid == "path": check["evidence"][0]["source_path"] = "/pages/1/absent"
    if invalid == "escape": check["evidence"][0]["source_path"] = "/pages/1/~9bad"
    if invalid == "negative_index": check["evidence"][0]["source_path"] = "/section_characters/-1/name"
    if invalid == "only_context": check["evidence"] = [{"source_path": "/outline", "quote": context["outline"]}]
    if invalid == "readonly": check["evidence"][0]["source_path"] = "/readonly_pages/1/character_action"
    if invalid == "missing_rule": page["rule_results"].pop()
    if invalid == "duplicate_rule": page["rule_results"][-1] = deepcopy(check)
    if invalid == "foreign_rule": check["rule_id"] = "not-enabled"
    if invalid == "nonblocked_revision": check["decision"] = "uncertain"
    if invalid == "missing_evidence": check["evidence"] = []
    if invalid == "missing_revision": check["revision_suggestions"] = []
    if invalid == "blank_reason": check["reason"] = "  "
    if invalid == "long_reason": check["reason"] = "试探说明" * 100
    if invalid == "extra_boolean": page["passed"] = True
    attach(agent, [[page]])
    with pytest.raises(AppError) as error:
        await agent.review_section_pages(**context)
    assert error.value.code == "script.review.response_invalid"
    assert agent.diagnostics[1]["llm"]["status"] == "failed"
    assert agent.diagnostics[1]["llm"]["reason_code"] == "script.review.response_invalid"
    assert "SYNTHETIC_PRIVATE_STORY" not in caplog.text


@pytest.mark.asyncio
async def test_bad_evidence_retries_then_uses_valid_output():
    context = review_context()
    agent = supervisor(retries=2)
    good = assessment_page(context["pages"][0], agent.rules_snapshot, blocked=["single_moment"])
    bad = deepcopy(good)
    bad["rule_results"][1]["evidence"][0]["quote"] = "不存在的引用"
    llm = attach(agent, [[bad], [good]])
    assert not (await agent.review_section_pages(**context))["reviews"][0]["passed"]
    assert llm.calls == 2


@pytest.mark.asyncio
async def test_llm_cancellation_propagates_without_conversion_or_retry():
    entered = asyncio.Event()
    agent = supervisor(retries=3)
    class Waiting:
        calls = 0
        async def ainvoke(self, *args, **kwargs):
            self.calls += 1
            entered.set()
            await asyncio.Future()
    waiting = agent._agent = Waiting()
    task = asyncio.create_task(agent.review_section_pages(**review_context()))
    await entered.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError): await task
    assert waiting.calls == 1


@pytest.mark.asyncio
async def test_provider_error_cannot_echo_request_into_logs(caplog):
    agent = supervisor()
    class BrokenProvider:
        async def ainvoke(self, *args, **kwargs):
            raise RuntimeError("provider echoed SYNTHETIC_PRIVATE_STORY and test credential")
    agent._agent = BrokenProvider()
    with pytest.raises(AppError): await agent.review_section_pages(**review_context())
    assert "SYNTHETIC_PRIVATE_STORY" not in caplog.text and "test credential" not in caplog.text


def test_supervisor_config_and_injected_model_isolated_without_mutation(monkeypatch):
    config = LLMConfigInput(provider=LLMProvider.DEEPSEEK, base_url="", model="test-model",
                           api_key="test-only", global_system_prompt="creative prompt")
    monkeypatch.setattr("backend.llm_clients.factory.get_active_chat_config_snapshot", lambda **kw: config)
    agent = ScriptSupervisorAgent(jev_config=JevConfigInput(), rules_snapshot=default_script_review_rules())
    assert agent._llm_config.global_system_prompt == "" and config.global_system_prompt == "creative prompt"
    assert agent.llm is None and agent._agent is None
    class Model(BaseModel):
        global_system_prompt: str = "creative prompt"
    original = Model()
    agent = ScriptSupervisorAgent(llm=original, jev_config=JevConfigInput(), rules_snapshot=default_script_review_rules())
    assert agent.llm.global_system_prompt == "" and original.global_system_prompt == "creative prompt"


def test_writer_preserves_custom_text_and_removes_only_exact_known_segments(monkeypatch):
    legacy = json.loads(PromptLoader.load("script_writer_legacy_rules.json"))
    exact = next(line for line in legacy if "若固定配件" in line)
    custom = "用户自定义创作偏好\r\n" + exact + "\r\n" + exact + "（用户改写）\r\n"
    monkeypatch.setattr(PromptLoader, "load_system", lambda name: custom)
    actual = load_writer_prompt("script_writer_prompt.md")
    assert actual == "用户自定义创作偏好\r\n" + exact + "（用户改写）\r\n"
    assert load_writer_prompt("custom_writer_prompt.md") == custom
    monkeypatch.setattr("backend.agents.page_script_writer_agent.create_structured_agent", lambda **kw: object())
    disabled = replace(default_script_review_rules(), rules=tuple(rule.model_copy(update={"enabled": False})
                                                               for rule in default_script_review_rules().rules))
    agent = PageScriptWriterAgent(llm=object(), rules_snapshot=disabled)
    assert "用户自定义创作偏好" in agent.prompt and exact + "\r\n" not in agent.prompt


def test_missing_narrative_reference_not_rendered_as_none_and_schema_neutral():
    context = review_context()
    text = format_section_characters(context["section_characters"])
    assert "分段基础配件" in text and "剧情参考临时变化：未提供" in text
    context["section_characters"][0]["temporary_changes"] = "无"
    assert "剧情参考临时变化：无" in format_section_characters(context["section_characters"])
    fields = PageScriptItem.model_json_schema()["properties"]
    assert all("不能包含先后动作" not in value.get("description", "") for value in fields.values())


def test_writer_missing_context_is_not_rendered_as_explicit_none():
    from backend.agents.script_prompt_formatters import (
        format_scenes, format_outline_characters, format_previous_context, format_pages,
    )
    for formatter in (format_scenes, format_section_characters, format_outline_characters, format_previous_context, format_pages):
        assert "未提供" in formatter(None)
    assert "无可引用" in format_section_characters([])
    assert "角色 key：未提供" in format_pages([{"page_no": 1}])
    assert "本页环境条件：未提供" in format_pages([{"page_no": 1}])
    assert "角色 key：无" in format_pages([{"page_no": 1, "character_keys": []}])


def test_fact_context_keeps_full_selected_independent_bindings_and_legacy_conditions():
    context = review_context()
    context["section_scenes"][0].update(scene_definition_version=1, weather="小雨", updated_at="excluded")
    context["pages"][0].pop("scene_conditions")
    context["section_characters"][0]["updated_at"] = "excluded"
    facts = build_review_facts(readonly_pages=[], **context)
    assert facts["pages"]["1"]["scene_conditions"]["weather"] == "小雨"
    assert facts["outline"] == context["outline"] and "updated_at" not in str(facts)
    assert "temporary_changes" not in facts["section_characters"][0]


def test_json_pointer_escaped_keys_and_index_validation():
    document = {"a/b": {"~key": ["真实值"]}}
    assert resolve_json_pointer(document, "/a~1b/~0key/0") == "真实值"
    for path in ("", "a", "/a~2b", "/a~1b/~0key/-1", "/a~1b/~0key/00", "/a~1b/~0key/1"):
        with pytest.raises(ValueError): resolve_json_pointer(document, path)


def test_fact_context_distinguishes_unprovided_from_explicit_empty_collections():
    context = review_context()
    for key in ("current_section", "section_scenes", "section_characters", "outline_characters"):
        context[key] = None
    facts = build_review_facts(readonly_pages=[], **context)
    assert all(facts[key] is None for key in ("section_plan", "section_scenes", "section_characters", "outline_characters"))
    for key in ("section_scenes", "section_characters", "outline_characters"):
        context[key] = []
    facts = build_review_facts(readonly_pages=[], **context)
    assert all(facts[key] == [] for key in ("section_scenes", "section_characters", "outline_characters"))


def test_fresh_acceptance_set_has_fixed_five_cases_per_rule():
    cases = samples()
    assert len(cases) == len({case["id"] for case in cases}) == 40
    for rule in default_script_review_rules().rules:
        group = [case for case in cases if case["target_rule"] == rule.id]
        assert [case["expected"] for case in group] == ["pass", "pass", "blocked", "blocked", "uncertain"]
        assert all(case["evidence_fields"] and case["split"] == "fresh_acceptance" for case in group)


def test_agreement_metrics_keep_uncertain_distinct_from_compatible_passed():
    from backend.tests.run_script_supervision_agreement import metrics
    rows = []
    for choice in ("pass", "blocked", "uncertain"):
        rows.append({"id": choice, "target_rule": "single_space", "expected": choice,
            "jev": {"auto_passed": False, "checks": [{"rule_id": "single_space", "choice": choice,
                    "probabilities": {"pass": .9 if choice == "pass" else .1}}]},
            "llm": {"reviews": [{"passed": choice != "blocked", "rule_results": [
                {"rule_id": "single_space", "decision": choice, "passed": choice != "blocked", "reason": "合成说明"}]}]}})
    result = metrics(rows)
    assert result["binary_rule_agreement"] == result["three_way_rule_agreement"] == 1
    assert result["comparable_rule_pairs"] == 2 and result["three_way_rule_pairs"] == 3
    assert result["target_details"][-1]["llm"] == "uncertain"
