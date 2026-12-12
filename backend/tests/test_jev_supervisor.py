"""逐页路由、完整上下文、延迟模型与取消的离线回归。"""
import asyncio
from copy import deepcopy
from dataclasses import replace

import pytest

from backend.agents.script_supervisor_agent import ScriptSupervisorAgent
from backend.decision_clients.models import DecisionResponse, JevConfigInput
from backend.i18n.errors import AppError
from backend.tests.jev_semantic_cases import review_context
from backend.tests.script_review_mock import assessment_page


ENABLED = JevConfigInput(api_key="test-only", script_supervisor_enabled=True)


class Decision:
    def __init__(self, probabilities=None, choices=None, failure=None):
        self.probabilities = probabilities or {}
        self.choices = choices or {}
        self.failure = failure
        self.calls = []

    async def evaluate(self, state, questions):
        self.calls.append((deepcopy(state), questions))
        if self.failure:
            raise self.failure
        page_no = state["page"]["page_no"]
        probability = self.probabilities.get(page_no, 0.99)
        answers = {key: {"type": "choice", "choice": "pass",
                   "probabilities": {"pass": probability, "blocked": 1 - probability, "uncertain": 0.0},
                   "confidence": probability} for key in questions}
        if page_no in self.choices:
            key = next(iter(answers))
            choice = self.choices[page_no]
            answers[key].update(choice=choice, probabilities={"pass": 0.01, "blocked": 0.0, "uncertain": 0.0, choice: 0.99})
        return DecisionResponse(model="jev-1.13.0", answers=answers, usage={"input_tokens": 42, "output_tokens": 8})


def pages_context(count=2):
    context = review_context()
    context["pages"] = [{**deepcopy(context["pages"][0]), "page_no": number} for number in range(1, count + 1)]
    context["current_section"]["page_end"] = count
    context["current_section"]["page_plan"] = [
        {"page_no": number, "scene_key": "study", "beat": "已拿到钥匙"} for number in range(1, count + 1)]
    return context


def attach_llm(agent, response_pages, messages):
    class LLM:
        async def ainvoke(self, payload, config=None):
            messages.append(payload["messages"][0].content)
            return {"structured_response": {"reviews": [
                assessment_page({"page_no": number}, agent.rules_snapshot)
                for number in response_pages]}}
    agent._agent = LLM()


@pytest.mark.asyncio
async def test_all_pass_does_not_initialize_llm(monkeypatch):
    monkeypatch.setattr("backend.agents.script_supervisor_agent.create_structured_agent", lambda **kw: pytest.fail("LLM initialized"))
    decision = Decision()
    agent = ScriptSupervisorAgent(llm=object(), jev_config=ENABLED, decision_client=decision)
    result = await agent.review_section_pages(**pages_context())
    assert [review["review_source"] for review in result["reviews"]] == ["jev", "jev"]
    assert all(review["summary_code"] == "script.review.jev_passed" for review in result["reviews"])
    assert agent._agent is None and len(decision.calls) == 16
    state, questions = decision.calls[0]
    assert all(len(questions) == 1 and set(next(iter(questions.values())).criteria) == {"pass", "blocked", "uncertain"}
               for _, questions in decision.calls)
    assert state["selected_contexts"] == [] and state["context"] == {} and "scene_conditions" not in state["page"]
    core = next(state for state, questions in decision.calls if "core_story" in questions)
    assert len(core["context"]["section_plan"]["page_plan"]) == 2
    assert "page_plan" not in core["context"] and "review_rules" not in core
    characters = next(state for state, questions in decision.calls if "character_constraints" in questions)
    assert characters["context"]["character_baselines"][0]["appearance"]
    assert "outline_character" not in characters["context"]["characters"][0]


@pytest.mark.parametrize("choice,threshold", [(None, 0.98), ("blocked", 0.98), ("uncertain", 0.98),
                                             ("blocked", 0), ("uncertain", 0)])
@pytest.mark.asyncio
async def test_mixed_review_only_calls_llm_for_pending_pages(choice, threshold):
    decision = Decision(probabilities={2: 0.97}, choices={2: choice} if choice else {})
    agent = ScriptSupervisorAgent(llm=object(), jev_config=replace(ENABLED, pass_threshold=threshold), decision_client=decision)
    messages = []
    attach_llm(agent, [2], messages)
    result = await agent.review_section_pages(**pages_context())
    assert [review["review_source"] for review in result["reviews"]] == ["jev", "llm"]
    assert "待审页码：第 2 页" in messages[0] and "只读页码：无" in messages[0]
    assert '"readonly_pages"' in messages[0] and len(messages) == 1


@pytest.mark.parametrize("config,failure", [
    (replace(ENABLED, script_supervisor_enabled=False), None),
    (replace(ENABLED, api_key=None), None), (ENABLED, AppError("jev.timeout")),
])
@pytest.mark.asyncio
async def test_disabled_missing_key_and_call_failure_use_original_llm(config, failure):
    decision = Decision(failure=failure)
    agent = ScriptSupervisorAgent(llm=object(), jev_config=config, decision_client=decision)
    messages = []
    class LLM:
        async def ainvoke(self, payload, config=None):
            content = payload["messages"][0].content
            messages.append(content)
            page_no = 1 if "待审页码：第 1 页" in content else 2
            return {"structured_response": {"reviews": [assessment_page({"page_no": page_no}, agent.rules_snapshot)]}}
    agent._agent = LLM()
    result = await agent.review_section_pages(**pages_context())
    assert all(review["review_source"] == "llm" for review in result["reviews"])
    assert len(messages) == 2
    if not config.script_supervisor_enabled or not config.api_key:
        assert not decision.calls


@pytest.mark.parametrize("kind", ["missing_baseline", "unknown_scene", "partial_scene", "missing_outline", "too_large"])
@pytest.mark.asyncio
async def test_incomplete_context_is_never_truncated_and_passed(kind):
    context = pages_context(1)
    if kind == "missing_baseline":
        context["outline_characters"] = []
        context["section_characters"][0].pop("outline_character")
    elif kind == "unknown_scene":
        context["pages"][0]["scene_key"] = "missing"
    elif kind == "partial_scene":
        context["section_scenes"][0].pop("environment_details")
    elif kind == "missing_outline":
        context["outline"] = ""
    else:
        context["outline"] = "完整剧情" * 20000
    decision = Decision()
    agent = ScriptSupervisorAgent(llm=object(), jev_config=ENABLED, decision_client=decision)
    messages = []
    attach_llm(agent, [1], messages)
    result = await agent.review_section_pages(**context)
    assert result["reviews"][0]["review_source"] == "llm" and 0 < len(decision.calls) < 8
    assert context["outline"] in messages[0]


@pytest.mark.asyncio
async def test_no_people_and_manual_rebound_scene_use_actual_bindings():
    context = pages_context(1)
    context["pages"][0].update(character_keys=[], characters="无", clothing="无", character_action="无", dialogue="无")
    context["pages"][0]["scene_key"] = "rebound"
    context["section_scenes"].append({**context["section_scenes"][0], "scene_key": "rebound", "name": "人工绑定的走廊"})
    decision = Decision()
    agent = ScriptSupervisorAgent(llm=object(), jev_config=ENABLED, decision_client=decision)
    result = await agent.review_section_pages(**context)
    assert result["reviews"][0]["passed"]
    scene_state = next(state for state, questions in decision.calls if "scene_constraints" in questions)
    people_state = next(state for state, questions in decision.calls if "visible_bindings" in questions)
    story_state = next(state for state, questions in decision.calls if "core_story" in questions)
    assert scene_state["context"]["scenes"][0]["scene_key"] == "rebound"
    assert people_state["context"]["characters"] == []
    assert story_state["context"]["section_plan"]["page_plan"][0]["scene_key"] == "study"


@pytest.mark.parametrize("response_pages", [[], [2, 2], [1, 2], [3]])
@pytest.mark.asyncio
async def test_llm_missing_duplicate_or_readonly_pages_fail_validation(response_pages):
    agent = ScriptSupervisorAgent(llm=object(), jev_config=ENABLED, decision_client=Decision(probabilities={2: 0.97}), max_structured_retries=1)
    attach_llm(agent, response_pages, [])
    with pytest.raises(AppError, match="script.review.response_invalid"):
        await agent.review_section_pages(**pages_context())


@pytest.mark.asyncio
async def test_duplicate_input_pages_fail_before_decision():
    context = pages_context()
    context["pages"][1]["page_no"] = 1
    decision = Decision()
    agent = ScriptSupervisorAgent(llm=object(), jev_config=ENABLED, decision_client=decision)
    with pytest.raises(ValueError, match="unique"):
        await agent.review_section_pages(**context)
    assert not decision.calls


@pytest.mark.asyncio
async def test_invalid_decision_falls_back():
    class MissingAnswer(Decision):
        async def evaluate(self, state, questions):
            result = await super().evaluate(state, questions)
            result.answers.pop(next(iter(result.answers)))
            return result
    agent = ScriptSupervisorAgent(llm=object(), jev_config=ENABLED, decision_client=MissingAnswer())
    attach_llm(agent, [1], [])
    assert (await agent.review_section_pages(**pages_context(1)))["reviews"][0]["review_source"] == "llm"


@pytest.mark.asyncio
async def test_supervisor_cancellation_propagates():
    entered = asyncio.Event()
    class Slow:
        async def evaluate(self, *args):
            entered.set()
            await asyncio.Future()
    agent = ScriptSupervisorAgent(llm=object(), jev_config=ENABLED, decision_client=Slow())
    pending = asyncio.create_task(agent.review_section_pages(**pages_context()))
    await entered.wait()
    pending.cancel()
    with pytest.raises(asyncio.CancelledError):
        await pending


@pytest.mark.asyncio
async def test_fallback_chat_config_and_prompt_are_frozen(monkeypatch):
    from backend.llm_clients.factory import LLMConfigInput
    from backend.models.enums import LLMProvider
    current = LLMConfigInput(provider=LLMProvider.DEEPSEEK, base_url="", model="old-model", api_key="test-only", global_system_prompt="old prompt")
    monkeypatch.setattr("backend.llm_clients.factory.get_active_chat_config_snapshot", lambda **kw: current)
    monkeypatch.setattr("backend.agents.script_supervisor_agent.get_jev_config_snapshot", lambda: ENABLED)
    agent = ScriptSupervisorAgent(decision_client=Decision(probabilities={1: 0.96}))
    frozen_prompt = agent.prompt
    current = replace(current, model="new-model", global_system_prompt="new prompt")
    monkeypatch.setattr("backend.agents.script_supervisor_agent.get_jev_config_snapshot", lambda: replace(ENABLED, pass_threshold=0.999))
    monkeypatch.setattr("backend.agents.script_supervisor_agent.PromptLoader.load_system", lambda name: "UPDATED TASK PROMPT")
    created = []
    monkeypatch.setattr("backend.llm_clients.factory.create_chat_model", lambda config: created.append(config) or object())
    class FakeAgent:
        async def ainvoke(self, payload, config=None):
            return {"structured_response": {"reviews": [assessment_page({"page_no": 1}, agent.rules_snapshot)]}}
    monkeypatch.setattr("backend.agents.script_supervisor_agent.create_structured_agent", lambda **kwargs: FakeAgent())
    assert not created and agent._agent is None
    await agent.review_section_pages(**pages_context(1))
    assert created[0].model == "old-model" and created[0].global_system_prompt == ""
    assert agent.prompt == frozen_prompt
    assert agent.jev_config.pass_threshold == 0.98
    new_agent = ScriptSupervisorAgent(llm=object())
    assert new_agent.jev_config.pass_threshold == 0.999 and new_agent.prompt.startswith("UPDATED TASK PROMPT")


@pytest.mark.asyncio
async def test_all_jev_passes_do_not_need_a_chat_key_or_model(monkeypatch):
    from backend.llm_clients.factory import LLMConfigInput
    from backend.models.enums import LLMProvider
    snapshot = LLMConfigInput(provider=LLMProvider.DEEPSEEK, base_url="", model="chat", api_key=None)
    monkeypatch.setattr("backend.llm_clients.factory.get_active_chat_config_snapshot", lambda **kwargs: snapshot)
    monkeypatch.setattr("backend.llm_clients.factory.create_chat_model", lambda config: pytest.fail("Chat model initialized"))
    agent = ScriptSupervisorAgent(jev_config=ENABLED, decision_client=Decision())
    result = await agent.review_section_pages(**pages_context(1))
    assert result["reviews"][0]["passed"] and agent.llm is None
