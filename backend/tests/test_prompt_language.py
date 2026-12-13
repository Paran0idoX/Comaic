"""最终漫画提示词的语言切换、缓存隔离与冻结输入，不调用真实模型或 Provider。"""

import json
from copy import deepcopy

import pytest
from pydantic import ValidationError
from sqlalchemy import select

from backend.api.schemas.image_spec import CompileImageSpecsRequest
from backend.models.comic import GenerationTask, ImageSpec
from backend.models.enums import AIOutputLanguage, JobStatus, ResolvedOutputLanguage
from backend.repositories.image_spec_repository import ImageSpecRepository
from backend.services.image_spec_service import ImageSpecService
from backend.services.reference_inputs import prepare_renderer_spec
from backend.tests.job_test_helpers import (
    compile_specs_via_job,
    make_image_generation_handler,
    run_submitted_job,
)
from backend.tests.test_image_spec_service import FakeShotPlannerAgent, _seed_project, _session
from backend.tests.test_reference_batch_snapshot import BatchShotPlanner, _setup_batch


TRANSLATIONS = {
    ResolvedOutputLanguage.CHINESE: {
        "tag_text": "琥珀色眼睛，左眉小伤疤，蓝色工作服，检查发电机，湿衣，背面，门已打开",
        "natural_language_text": "角色的琥珀色眼睛和左眉小伤疤保持固定，穿蓝色工作服检查发电机，湿衣清晰可见。背面镜头不露出脸，门已打开。",
        "negative_tag_text": "多余人物，额外窗户，文字，水印",
        "negative_natural_language_text": "避免多余人物、额外窗户、文字和水印。",
    },
    ResolvedOutputLanguage.ENGLISH: {
        "tag_text": "amber eyes, small left-eyebrow scar, blue work shirt, checks generator, wet clothing, rear view, open door",
        "natural_language_text": "Keep amber eyes and a small left-eyebrow scar. Wear a blue work shirt and check the generator with visible wet clothing. The rear view hides the face. The door is open.",
        "negative_tag_text": "extra people, extra windows, text, watermark",
        "negative_natural_language_text": "Avoid extra people, extra windows, text and watermarks.",
    },
}


class LanguagePlanner(FakeShotPlannerAgent):
    plans = []
    translations = []
    fail_translation = False

    def __init__(self, *, output_language=ResolvedOutputLanguage.CHINESE, **kwargs):
        super().__init__(**kwargs)
        self.output_language = output_language

    async def plan(self, **kwargs):
        self.plans.append((kwargs["page"]["page_id"], self.output_language))
        plan = await super().plan(**kwargs)
        for subject in plan["subjects"]:
            subject["visible_state"] = "wet clothing"
        plan["scene"]["framing_notes"] += "; the door is open"
        return plan

    async def translate_prompt_components(self, components, language):
        self.translations.append((deepcopy(components), language))
        if self.fail_translation:
            raise ValueError("mock conversion failed")
        return deepcopy(TRANSLATIONS[language])


@pytest.fixture
def language_planner(monkeypatch):
    LanguagePlanner.plans, LanguagePlanner.translations = [], []
    LanguagePlanner.fail_translation = False
    monkeypatch.setattr("backend.services.image_spec_service.ShotPlannerAgent", LanguagePlanner)
    return LanguagePlanner


async def compile_script(service, script, language, **extra):
    return await compile_specs_via_job(
        service,
        script_id=script.id,
        shot_planner_preset_id=None,
        negative_prompt_preset_id=None,
        output_language=language,
        **extra,
    )


@pytest.mark.asyncio
async def test_language_change_isolates_shot_plans_and_translates_four_components_once_per_page(
    language_planner,
):
    with _session() as session:
        script, _pages = _seed_project(session)
        service = ImageSpecService(ImageSpecRepository(session))

        shot_plan_ids_by_lang = {}
        for index, language in enumerate(
            (ResolvedOutputLanguage.CHINESE, ResolvedOutputLanguage.ENGLISH), start=1
        ):
            compilation, job, _events = await compile_script(service, script, language)
            assert job.status == JobStatus.SUCCEEDED
            assert compilation.completed_specs == 6
            specs = service.repository.list_latest_specs(script_id=script.id)
            shot_plan_ids_by_lang[language] = {spec.page_id: spec.shot_plan_id for spec in specs}
            for spec in specs:
                data = spec.spec
                assert data["prompt_language"] == language.value
                assert spec.source_hash == service.current_image_spec_source_hash(spec)
                for key, value in TRANSLATIONS[language].items():
                    assert data["prompt"][key] == value
                if spec.prompt_type.value == "hybrid":
                    assert (
                        spec.positive_prompt
                        == TRANSLATIONS[language]["natural_language_text"]
                        + "\n"
                        + TRANSLATIONS[language]["tag_text"]
                    )
                    assert (
                        spec.negative_prompt
                        == TRANSLATIONS[language]["negative_natural_language_text"]
                        + "\n"
                        + TRANSLATIONS[language]["negative_tag_text"]
                    )
                assert data["subjects"][0]["identity"]["appearance"] == "amber eyes and a small left-eyebrow scar"
            assert len(language_planner.plans) == 2 * index
            assert len(language_planner.translations) == 2 * index

        # 不同目标语言必须隔离 ShotPlan 缓存，避免复用另一种语言的镜头描述。
        assert (
            shot_plan_ids_by_lang[ResolvedOutputLanguage.CHINESE]
            != shot_plan_ids_by_lang[ResolvedOutputLanguage.ENGLISH]
        )
        assert all(
            "wet clothing" in source["natural_language_text"]
            and "door is open" in source["natural_language_text"]
            for source, _ in language_planner.translations
        )

        # 相同语言二次编译应直接命中复用，不重复规划也不重复转换。
        _c_resume, j_resume, events = await compile_script(
            service, script, ResolvedOutputLanguage.ENGLISH
        )
        assert j_resume.status == JobStatus.SUCCEEDED
        assert any(ev.type == "progress" and ev.data.get("kind") == "resume" for ev in events)
        assert len(language_planner.plans) == 4
        assert len(language_planner.translations) == 4


@pytest.mark.asyncio
async def test_translation_failure_saves_no_partial_prompts(language_planner):
    with _session() as session:
        script, _ = _seed_project(session)
        language_planner.fail_translation = True
        compilation, job, _events = await compile_script(
            ImageSpecService(ImageSpecRepository(session)),
            script,
            ResolvedOutputLanguage.CHINESE,
        )
        assert job.status == JobStatus.FAILED
        assert job.error_code == "image_spec.prompt_language_failed"
        assert compilation.error_code == "image_spec.prompt_language_failed"
        assert not session.scalars(select(ImageSpec)).all()


@pytest.mark.asyncio
@pytest.mark.parametrize("single_page", [False, True])
@pytest.mark.parametrize("language", [ResolvedOutputLanguage.CHINESE, ResolvedOutputLanguage.ENGLISH])
async def test_generation_consumes_prepared_language_without_converting_again(
    tmp_path, monkeypatch, single_page, language
):
    session, script, pages, preset, client, service = await _setup_batch(tmp_path, monkeypatch)
    monkeypatch.setattr(
        BatchShotPlanner,
        "translate_prompt_components",
        LanguagePlanner.translate_prompt_components,
        raising=False,
    )
    BatchShotPlanner.translations, BatchShotPlanner.fail_translation = [], False
    spec_service = ImageSpecService(ImageSpecRepository(session))
    _comp, spec_job, _spec_events = await compile_script(
        spec_service, script, language, page_ids=[pages[1].id], resume_existing=False
    )
    assert spec_job.status == JobStatus.SUCCEEDED
    BatchShotPlanner.fail_translation = True
    common = dict(tool_preset_id=preset.id)
    batch, job = (
        service.submit_generate_for_page(page_id=pages[1].id, **common)
        if single_page
        else service.submit_generate_for_script(script_id=script.id, page_ids=[pages[1].id], **common)
    )
    final_job, events = await run_submitted_job(session, job.id, make_image_generation_handler(client))
    assert final_job.status == JobStatus.SUCCEEDED
    assert not any((ev.data.get("stage") or "").startswith("preparation_") for ev in events)
    assert len(BatchShotPlanner.translations) == 1
    assert len(client.queued) == 1
    batch = session.get(GenerationTask, batch.id)
    frozen = batch.input_snapshot
    assert frozen["page_order"] == [pages[1].id]
    spec = frozen["pages"][str(pages[1].id)]["spec"]
    assert spec["prompt_language"] == language.value
    assert TRANSLATIONS[language]["natural_language_text"] in spec["prompt"]["positive"]
    if language == ResolvedOutputLanguage.CHINESE:
        assert "reference sources" not in spec["prompt"]["positive"]
    assert spec["prompt"]["negative"] == TRANSLATIONS[language]["negative_natural_language_text"]
    # 冻结输入重复准备不会追加说明或重新翻译。
    assert prepare_renderer_spec(spec, preset) == spec
    session.close()


def test_language_request_validation():
    assert CompileImageSpecsRequest().output_language is None
    assert CompileImageSpecsRequest(output_language="follow_ui").output_language == AIOutputLanguage.FOLLOW_UI
    assert CompileImageSpecsRequest(output_language="zh").output_language == AIOutputLanguage.CHINESE
    assert CompileImageSpecsRequest(output_language="en").output_language == AIOutputLanguage.ENGLISH
    with pytest.raises(ValidationError):
        CompileImageSpecsRequest(output_language="original")
    with pytest.raises(ValidationError):
        CompileImageSpecsRequest(output_language="unsupported")


@pytest.mark.asyncio
async def test_legacy_original_spec_tolerated_on_read_and_marked_stale(language_planner):
    with _session() as session:
        script, _pages = _seed_project(session)
        service = ImageSpecService(ImageSpecRepository(session))
        _comp, job, _events = await compile_script(service, script, ResolvedOutputLanguage.ENGLISH)
        assert job.status == JobStatus.SUCCEEDED
        spec = service.repository.list_latest_specs(script_id=script.id)[0]
        legacy_payload = deepcopy(spec.spec)
        legacy_payload["prompt_language"] = "original"
        spec.spec = legacy_payload
        session.commit()

        # 历史 original 规格读取不抛异常，但标记为已过期以引导按明确语言重编。
        current_hash = service.current_image_spec_source_hash(spec)
        assert current_hash != spec.source_hash


@pytest.mark.asyncio
async def test_conversion_uses_selected_language_and_retries_only_structured_response(monkeypatch):
    from backend.agents.shot_planner_agent import ShotPlannerAgent
    from backend.agents.visual_agent_models import PromptLanguageResponse

    calls = []

    class FakeAgent:
        async def ainvoke(self, payload, **_kwargs):
            calls.append(payload)
            if len(calls) == 1:
                return {"messages": ["A natural-language answer must not be parsed."]}
            return {"structured_response": PromptLanguageResponse(**TRANSLATIONS[ResolvedOutputLanguage.ENGLISH])}

    monkeypatch.setattr("backend.agents.shot_planner_agent.create_structured_agent", lambda **_kwargs: FakeAgent())
    planner = ShotPlannerAgent(llm=object(), max_structured_retries=2)
    output = await planner.translate_prompt_components(
        TRANSLATIONS[ResolvedOutputLanguage.CHINESE],
        ResolvedOutputLanguage.ENGLISH,
    )
    assert output == TRANSLATIONS[ResolvedOutputLanguage.ENGLISH]
    assert len(calls) == 2
    content = json.loads(calls[0]["messages"][0].content)
    assert content["output_language"] == "en"
    assert content["components"]["negative_tag_text"] == TRANSLATIONS[ResolvedOutputLanguage.CHINESE]["negative_tag_text"]
