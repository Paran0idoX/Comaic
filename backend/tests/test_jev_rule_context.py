"""上下文投影、兼容保存和跨 worker 并发的离线行为验证。"""
import asyncio
from copy import deepcopy
from uuid import uuid4
import json

import httpx
import pytest

from backend.agents.script_review_context import build_rule_state, ReviewContextUnavailable
from backend.agents.script_supervisor_agent import ScriptSupervisorAgent, JEV_REVIEW_CONCURRENCY
from backend.decision_clients.models import ChoiceQuestion, NoulAnswer
from backend.tests.jev_rule_cases import samples
from backend.i18n.errors import AppError
from backend.models.comic import AppSettings
from backend.models.enums import ScriptReviewContextSource as Source
from backend.models.script_review_rules import ScriptReviewRuleSnapshot
from backend.tests.test_jev_supervisor import Decision, ENABLED, pages_context, attach_llm
from backend.tests.test_script_review_rules import rules_app, db_snapshot
from backend.utils.script_review_rule_loader import default_script_review_rules, render_script_review_rules


def state_for(sources, context=None):
    context = deepcopy(context or pages_context(1))
    page = context.pop('pages')[0]
    return build_rule_state(sources=sources, page=page, **context)


def only(*ids):
    return ScriptReviewRuleSnapshot.from_rules([
        rule.model_copy(update={'enabled': rule.id in ids}) for rule in default_script_review_rules().rules])


def test_default_profiles_frozen_and_supervision_prompts_ignore_context_selection():
    snapshot = default_script_review_rules()
    profiles = {rule.id: tuple(source.value for source in rule.jev_context_sources) for rule in snapshot.rules}
    assert profiles['single_space'] == profiles['single_moment'] == ()
    assert profiles['visible_bindings'] == ('bound_characters',)
    assert profiles['scene_constraints'] == ('bound_scene',)
    assert profiles['core_story'] == ('outline', 'section_plan', 'page_plan', 'bound_scene')
    with pytest.raises(TypeError):
        snapshot.rules[2].jev_context_sources[0] = Source.OUTLINE
    changed = ScriptReviewRuleSnapshot.from_rules([rule.model_copy(update={'jev_context_sources': ()}) for rule in snapshot.rules])
    assert render_script_review_rules(snapshot) == render_script_review_rules(changed)


def test_eighty_fixed_chinese_cases_have_even_held_out_split():
    dataset = samples()
    assert len(dataset) == len({sample['id'] for sample in dataset}) == 80
    for rule in default_script_review_rules().rules:
        cases = [sample for sample in dataset if sample['target_rule'] == rule.id]
        assert len(cases) == 10
        for split in ('development', 'acceptance'):
            part = [sample for sample in cases if sample['split'] == split]
            assert len(part) == 5 and {sample['expected'] for sample in part} == {'pass', 'blocked', 'uncertain'}


@pytest.mark.asyncio
async def test_legacy_json_and_omitted_put_fields_preserve_choices(rules_app):
    app, sessions = rules_app
    legacy = [rule.model_dump(mode='json', exclude={'jev_context_sources'}) for rule in default_script_review_rules().rules]
    with sessions() as db:
        db.add(AppSettings(id=1, script_review_rules_json=json.dumps(legacy))); db.commit()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
        config = (await client.get('/api/settings/script-review-rules')).json()
        assert config['context_options'] == [source.value for source in Source]
        assert all(rule['jev_context_sources'] == config['context_options'] for rule in config['rules'])
        assert config['defaults'][0]['jev_context_sources'] == []
        rules = config['rules']; rules[0]['jev_context_sources'] = ['page_plan']
        assert (await client.put('/api/settings/script-review-rules', json={'rules': rules})).status_code == 200
        for rule in rules:
            rule.pop('jev_context_sources')
        rules[0]['criterion'] = '旧客户端只修改文本'
        custom_id = str(uuid4())
        rules.append({'id': custom_id, 'name': '新增规则', 'criterion': '标准'})
        response = await client.put('/api/settings/script-review-rules', json={'rules': rules})
        assert response.status_code == 200
        saved = response.json()['rules']
        assert saved[0]['jev_context_sources'] == ['page_plan']
        assert saved[-1]['jev_context_sources'] == config['context_options']
        assert (await client.get('/api/settings/script-review-rules')).json() == response.json()


@pytest.mark.parametrize('sources', [['outline', 'outline'], ['unknown'], None])
@pytest.mark.asyncio
async def test_invalid_context_is_atomic(rules_app, sources):
    app, sessions = rules_app
    rules = [rule.model_dump(mode='json') for rule in default_script_review_rules().rules]
    rules[0]['jev_context_sources'] = sources
    before = db_snapshot(sessions)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
        response = await client.put('/api/settings/script-review-rules', json={'rules': rules})
    assert response.status_code == 422 and response.json()['detail']['code'] == 'common.validation_error'
    assert db_snapshot(sessions) == before


@pytest.mark.parametrize('source, expected', [
    (Source.OUTLINE, 'outline'), (Source.SECTION_PLAN, 'section_plan'), (Source.PAGE_PLAN, 'page_plan'),
    (Source.BOUND_SCENE, 'scenes'), (Source.BOUND_CHARACTER_BASELINES, 'character_baselines'),
    (Source.BOUND_CHARACTERS, 'characters'), (Source.PAGE_CONDITIONS, 'scene_conditions'),
    (Source.SECTION_SCENES, 'scenes'), (Source.SECTION_CHARACTERS, 'characters'),
    (Source.OUTLINE_CHARACTERS, 'character_baselines'),
])
def test_each_context_only_supplies_selected_category(source, expected):
    ctx = pages_context(1)
    ctx['pages'][0]['created_at'] = 'private timestamp'
    ctx['section_characters'][0]['outline_character']['background'] = 'baseline-marker'
    ctx['section_characters'][0]['updated_at'] = 'runtime-marker'
    state = state_for([source], ctx)
    assert set(state['context']) == {expected}
    assert 'created_at' not in state['page'] and 'scene_conditions' not in state['page']
    serialized = json.dumps(state, ensure_ascii=False)
    assert 'runtime-marker' not in serialized
    if source not in (Source.BOUND_CHARACTER_BASELINES, Source.OUTLINE_CHARACTERS):
        assert 'baseline-marker' not in serialized
    assert state['page']['summary'] == ctx['pages'][0]['summary']


def test_overlaps_deduplicated_actual_bindings_take_precedence_and_legacy_conditions():
    ctx = pages_context(1)
    ctx['current_section']['characters'] = [{'appearance': 'hidden-baseline'}]
    ctx['current_section']['created_at'] = 'runtime-marker'
    ctx['outline_characters'][0]['appearance'] = 'stale identity'
    ctx['section_characters'][0]['outline_character']['appearance'] = 'actual identity'
    state = state_for(list(Source), ctx)
    context = state['context']
    assert len(context['scenes']) == len(context['characters']) == len(context['character_baselines']) == 1
    assert context['character_baselines'][0]['appearance'] == 'actual identity'
    assert 'page_plan' not in context and 'characters' not in context['section_plan']
    assert 'hidden-baseline' not in json.dumps(state)
    ctx['pages'][0].pop('scene_conditions')
    ctx['section_scenes'][0].update(scene_definition_version=1, time_of_day='午夜', weather='暴雨', lighting='月光')
    legacy = state_for([Source.PAGE_CONDITIONS], ctx)
    assert legacy['context']['scene_conditions']['weather'] == '暴雨'
    assert 'weather' not in state_for([Source.BOUND_SCENE], ctx)['context']['scenes'][0]


def test_missing_context_only_blocks_its_selected_rule_and_empty_people_are_valid():
    ctx = pages_context(1); ctx['outline'] = ''; ctx['section_scenes'] = []
    state = state_for([], ctx)
    assert state['context'] == {}
    with pytest.raises(ReviewContextUnavailable) as error:
        state_for([Source.OUTLINE, Source.BOUND_SCENE], ctx)
    assert error.value.sources == (Source.OUTLINE, Source.BOUND_SCENE)
    ctx['pages'][0]['character_keys'] = []
    ctx['section_characters'] = []; ctx['outline_characters'] = []
    state = state_for([Source.BOUND_CHARACTERS, Source.BOUND_CHARACTER_BASELINES], ctx)
    assert state['context'] == {'characters': [], 'character_baselines': []}


@pytest.mark.parametrize('source, category, field', [
    (Source.BOUND_CHARACTERS, 'section_characters', 'current_clothing'),
    (Source.SECTION_CHARACTERS, 'section_characters', 'current_hairstyle'),
    (Source.SECTION_SCENES, 'section_scenes', 'environment_details'),
    (Source.OUTLINE_CHARACTERS, 'outline_characters', 'appearance'),
])
def test_partial_selected_material_is_missing_but_unselected_material_is_ignored(source, category, field):
    ctx = pages_context(1); ctx[category][0].pop(field)
    with pytest.raises(ReviewContextUnavailable) as error:
        state_for([source], ctx)
    assert error.value.sources == (source,)
    assert state_for([], ctx)['context'] == {}


def test_structured_criteria_keep_user_text_literal():
    rule = default_script_review_rules().rules[0].model_copy(update={
        'criterion': '原文 {literal} "引号"', 'allowed_examples': '允许 {a}', 'blocked_examples': '违规 {b}'})
    agent = ScriptSupervisorAgent(llm=object(), jev_config=ENABLED)
    question = agent._build_rule_question(rule)
    assert question.criteria['pass']['criterion'] == rule.criterion
    assert question.criteria['pass']['allowed_examples'] == rule.allowed_examples
    assert question.criteria['blocked']['blocked_examples'] == rule.blocked_examples
    assert rule.criterion not in question.instructions
    assert ChoiceQuestion.model_validate(question.model_dump()) == question


@pytest.mark.asyncio
async def test_single_rule_failure_does_not_skip_other_diagnostics():
    class OneFailure(Decision):
        async def evaluate(self, state, questions):
            response = await super().evaluate(state, questions)
            if 'single_space' in questions:
                raise AppError('jev.timeout')
            return response
    decision = OneFailure()
    agent = ScriptSupervisorAgent(llm=object(), jev_config=ENABLED, decision_client=decision)
    messages = []; attach_llm(agent, [1], messages)
    result = await agent.review_section_pages(**pages_context(1))
    assert result['reviews'][0]['review_source'] == 'llm'
    assert len(decision.calls) == 8 and len(messages) == 1
    stage = agent.diagnostics[1]['jev']
    assert stage['usage'] == {'input_tokens': 7 * 42, 'output_tokens': 7 * 8}
    assert stage['rule_results'][0]['reason_code'] == 'jev.timeout'
    assert all(check['status'] == 'completed' for check in stage['rule_results'][1:])


@pytest.mark.parametrize('problem', ['low_probability', 'missing_answer', 'wrong_type'])
@pytest.mark.asyncio
async def test_one_uncleared_answer_prevents_page_auto_pass(problem):
    class OneUnclear(Decision):
        async def evaluate(self, state, questions):
            result = await super().evaluate(state, questions)
            if 'single_space' in questions:
                if problem == 'low_probability':
                    result.answers['single_space'].probabilities = {'pass': .97, 'blocked': .03, 'uncertain': 0.0}
                elif problem == 'missing_answer':
                    result.answers.clear()
                else:
                    result.answers['single_space'] = NoulAnswer(type='noul', noul=.99)
            return result
    decision = OneUnclear(); agent = ScriptSupervisorAgent(llm=object(), jev_config=ENABLED, decision_client=decision)
    messages = []; attach_llm(agent, [1], messages)
    result = await agent.review_section_pages(**pages_context(1))
    assert result['reviews'][0]['review_source'] == 'llm' and len(messages) == 1 and len(decision.calls) == 8
    checks = agent.diagnostics[1]['jev']['rule_results']
    assert checks[0]['reason_code'] == ('jev.not_cleared' if problem == 'low_probability' else 'jev.response_invalid')
    assert all(check['passed'] for check in checks[1:])


@pytest.mark.asyncio
async def test_page_only_rule_can_pass_when_unselected_outline_and_bindings_are_missing():
    ctx = pages_context(1); ctx['outline'] = ''; ctx['section_scenes'] = []
    agent = ScriptSupervisorAgent(llm=object(), jev_config=ENABLED, decision_client=Decision(), rules_snapshot=only('single_space'))
    result = await agent.review_section_pages(**ctx)
    assert result['reviews'][0]['review_source'] == 'jev' and agent._agent is None


@pytest.mark.asyncio
async def test_question_bytes_and_missing_selected_beat_are_per_rule_fallbacks():
    rules = default_script_review_rules().rules
    huge = rules[0].model_copy(update={'criterion': '完整标准' * 2000, 'jev_context_sources': ()})
    snapshot = ScriptReviewRuleSnapshot.from_rules([huge, *rules[1:]])
    ctx = pages_context(1); ctx['current_section'].pop('page_plan')
    decision = Decision(); agent = ScriptSupervisorAgent(llm=object(), jev_config=ENABLED, decision_client=decision, rules_snapshot=snapshot)
    attach_llm(agent, [1], [])
    await agent.review_section_pages(**ctx)
    checks = {check['rule_id']: check for check in agent.diagnostics[1]['jev']['rule_results']}
    assert checks['single_space']['reason_code'] == 'jev.context_too_large'
    assert checks['single_space']['request_bytes'] > 32000 and 'probabilities' not in checks['single_space']
    assert checks['core_story']['missing_context_sources'] == ['page_plan']
    assert len(decision.calls) == 6 and 'page_plan' not in ctx['current_section']


@pytest.mark.asyncio
async def test_shared_controller_limits_multiple_agents_and_tracks_queue_wall_time():
    entered, release = asyncio.Event(), asyncio.Event()
    class Slow(Decision):
        active = maximum = 0
        async def evaluate(self, state, questions):
            self.active += 1; self.maximum = max(self.maximum, self.active)
            if self.active == JEV_REVIEW_CONCURRENCY:
                entered.set()
            try:
                await release.wait()
                return await super().evaluate(state, questions)
            finally:
                self.active -= 1
    assert JEV_REVIEW_CONCURRENCY == 50
    decision = Slow(); slots = asyncio.Semaphore(JEV_REVIEW_CONCURRENCY)
    agents = [ScriptSupervisorAgent(llm=object(), jev_config=ENABLED, decision_client=decision, decision_slots=slots) for _ in range(2)]
    pending = asyncio.gather(*(agent.review_section_pages(**pages_context(4)) for agent in agents))
    try:
        await asyncio.wait_for(entered.wait(), 5)
        # 等名额占满后才测排队时间，避免请求输入构造耗时吞掉固定延时。
        await asyncio.sleep(0.025)
        release.set()
        await asyncio.wait_for(pending, 5)
    finally:
        release.set()
        if not pending.done():
            pending.cancel()
        await asyncio.gather(pending, return_exceptions=True)
    assert decision.maximum == JEV_REVIEW_CONCURRENCY and decision.active == 0 and len(decision.calls) == 64
    checks = [check for agent in agents for stage in agent.diagnostics.values() for check in stage['jev']['rule_results']]
    assert any(check['queue_ms'] >= 15 for check in checks)
    assert all(check['elapsed_ms'] >= 0 for check in checks) and any(check['elapsed_ms'] >= 10 for check in checks)
    assert all(stage['jev']['usage']['input_tokens'] == 8 * 42 for agent in agents for stage in agent.diagnostics.values())
    # 页面墙钟还包括输入构造；不能与只记录排队和请求的累计值比较。
    # 三处分别取整，允许两毫秒误差；并行性由上面的实际峰值独立验证。
    assert all(stage['jev']['elapsed_ms'] >= max(check['elapsed_ms'] + check['queue_ms']
                                               for check in stage['jev']['rule_results']) - 2
               for agent in agents for stage in agent.diagnostics.values())


@pytest.mark.asyncio
async def test_cancel_shared_running_and_queued_rules_without_llm_or_orphans():
    entered = asyncio.Event()
    class Hanging:
        active = calls = cancelled = 0
        async def evaluate(self, state, questions):
            self.active += 1; self.calls += 1
            if self.active == JEV_REVIEW_CONCURRENCY: entered.set()
            try:
                await asyncio.Future()
            except asyncio.CancelledError:
                self.cancelled += 1
                raise
            finally:
                self.active -= 1
    decision = Hanging(); slots = asyncio.Semaphore(JEV_REVIEW_CONCURRENCY)
    agents = [ScriptSupervisorAgent(llm=object(), jev_config=ENABLED, decision_client=decision, decision_slots=slots) for _ in range(2)]
    pending = asyncio.gather(*(agent.review_section_pages(**pages_context(4)) for agent in agents))
    await asyncio.wait_for(entered.wait(), 1); pending.cancel()
    with pytest.raises(asyncio.CancelledError): await pending
    assert decision.active == 0 and decision.calls == decision.cancelled == JEV_REVIEW_CONCURRENCY
    assert slots._value == JEV_REVIEW_CONCURRENCY and all(agent._agent is None for agent in agents)
