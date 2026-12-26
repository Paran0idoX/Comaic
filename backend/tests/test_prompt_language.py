"""最终漫画提示词的语言切换、单轨编译隔离与冻结输入（含统一负向词注入），不调用真实模型或 Provider。"""

from __future__ import annotations

import pytest
from pydantic import ValidationError
from sqlalchemy import select

from backend.tests.job_test_helpers import preview_generation
from backend.api.schemas.image_spec import CompileImageSpecsRequest
from backend.models.comic import GenerationTask, ImagePromptPreset, ImageSpec
from backend.models.enums import (
    AIOutputLanguage,
    ImagePromptPresetKind,
    ImagePromptType,
    JobStatus,
    ResolvedOutputLanguage,
)
from backend.repositories.image_spec_repository import ImageSpecRepository
from backend.services.image_spec_service import ImageSpecService
from backend.services.reference_inputs import prepare_renderer_spec
from backend.tests.job_test_helpers import (
    compile_specs_via_job,
    make_image_generation_handler,
    run_submitted_job,
)
from backend.tests.test_image_spec_service import FakeShotPlannerAgent, _seed_project, _session
from backend.tests.test_reference_batch_snapshot import _setup_batch


PROMPTS_BY_LANG = {
    ResolvedOutputLanguage.CHINESE: {
        ImagePromptType.TAG: "琥珀色眼睛，左眉小伤疤，蓝色工作服，检查发电机，湿衣，背面，门已打开",
        ImagePromptType.NATURAL_LANGUAGE: "角色的琥珀色眼睛和左眉小伤疤保持固定，穿蓝色工作服检查发电机，湿衣清晰可见。背面镜头不露出脸，门已打开。",
        ImagePromptType.HYBRID: "角色的琥珀色眼睛和左眉小伤疤保持固定，穿蓝色工作服检查发电机。\n琥珀色眼睛，蓝色工作服，检查发电机，湿衣",
    },
    ResolvedOutputLanguage.ENGLISH: {
        ImagePromptType.TAG: "amber eyes, small left-eyebrow scar, blue work shirt, checks generator, wet clothing, rear view, open door",
        ImagePromptType.NATURAL_LANGUAGE: "Keep amber eyes and a small left-eyebrow scar. Wear a blue work shirt and check the generator with visible wet clothing. The rear view hides the face. The door is open.",
        ImagePromptType.HYBRID: "Keep amber eyes and wear a blue work shirt checking the generator.\namber eyes, blue work shirt, checks generator, wet clothing",
    },
}


class LanguagePlanner(FakeShotPlannerAgent):
    plans: list[tuple[int, ResolvedOutputLanguage, ImagePromptType]] = []
    fail_plan: bool = False

    def __init__(
        self,
        *,
        output_language=ResolvedOutputLanguage.CHINESE,
        prompt_type=ImagePromptType.NATURAL_LANGUAGE,
        **kwargs,
    ):
        super().__init__(prompt_type=prompt_type, output_language=output_language, **kwargs)
        self.output_language = output_language
        self.prompt_type = ImagePromptType(prompt_type)

    async def plan(self, **kwargs):
        resolved_type = ImagePromptType(kwargs.get("prompt_type") or self.prompt_type)
        self.plans.append((kwargs["page"]["page_id"], self.output_language, resolved_type))
        if self.fail_plan:
            raise ValueError("mock planning failed")
        plan = await super().plan(**kwargs)
        plan["positive_prompt"] = PROMPTS_BY_LANG[self.output_language][resolved_type]
        return plan


@pytest.fixture
def language_planner(monkeypatch):
    LanguagePlanner.plans = []
    LanguagePlanner.fail_plan = False
    monkeypatch.setattr("backend.services.image_spec_service.ShotPlannerAgent", LanguagePlanner)
    return LanguagePlanner


async def compile_script(
    service,
    script,
    language,
    *,
    prompt_type=ImagePromptType.NATURAL_LANGUAGE,
    **extra,
):
    return await compile_specs_via_job(
        service,
        script_id=script.id,
        shot_planner_preset_id=None,
        prompt_type=prompt_type,
        output_language=language,
        **extra,
    )


@pytest.mark.asyncio
async def test_language_change_isolates_shot_plans_with_single_call_per_page(
    language_planner,
):
    with _session() as session:
        script, _pages = _seed_project(session)
        service = ImageSpecService(ImageSpecRepository(session))

        shot_plan_ids_by_lang = {}
        for index, language in enumerate(
            (ResolvedOutputLanguage.CHINESE, ResolvedOutputLanguage.ENGLISH), start=1
        ):
            compilation, job, _events = await compile_script(
                service, script, language, prompt_type=ImagePromptType.HYBRID
            )
            assert job.status == JobStatus.SUCCEEDED
            assert compilation.completed_specs == 2
            specs = service.repository.list_latest_specs(
                script_id=script.id, prompt_type=ImagePromptType.HYBRID
            )
            shot_plan_ids_by_lang[language] = {spec.page_id: spec.shot_plan_id for spec in specs}
            for spec in specs:
                data = spec.spec
                assert data["prompt_language"] == language.value
                assert spec.source_hash == service.current_image_spec_source_hash(spec)
                assert spec.positive_prompt == PROMPTS_BY_LANG[language][ImagePromptType.HYBRID]
                assert "negative" not in data["prompt"]
                assert data["subjects"][0]["identity"]["appearance"] == "amber eyes and a small left-eyebrow scar"
            # 每页只调用一次 ShotPlanner，无二次翻译
            assert len(language_planner.plans) == 2 * index

        # 不同目标语言必须隔离 ShotPlan 缓存
        assert (
            shot_plan_ids_by_lang[ResolvedOutputLanguage.CHINESE]
            != shot_plan_ids_by_lang[ResolvedOutputLanguage.ENGLISH]
        )

        # 相同语言与 prompt_type 二次编译应直接命中复用，不重复规划
        _c_resume, j_resume, events = await compile_script(
            service, script, ResolvedOutputLanguage.ENGLISH, prompt_type=ImagePromptType.HYBRID
        )
        assert j_resume.status == JobStatus.SUCCEEDED
        assert any(ev.type == "progress" and ev.data.get("kind") == "resume" for ev in events)
        assert len(language_planner.plans) == 4


@pytest.mark.asyncio
async def test_planning_failure_saves_no_partial_specs(language_planner):
    with _session() as session:
        script, _ = _seed_project(session)
        language_planner.fail_plan = True
        compilation, job, _events = await compile_script(
            ImageSpecService(ImageSpecRepository(session)),
            script,
            ResolvedOutputLanguage.CHINESE,
        )
        assert job.status == JobStatus.FAILED
        assert job.error_code == "image_spec.shot_plan_invalid"
        assert compilation.error_code == "image_spec.shot_plan_invalid"
        assert not session.scalars(select(ImageSpec)).all()


@pytest.mark.asyncio
@pytest.mark.parametrize("single_page", [False, True])
@pytest.mark.parametrize("language", [ResolvedOutputLanguage.CHINESE, ResolvedOutputLanguage.ENGLISH])
async def test_generation_consumes_prepared_language_and_injects_unified_negative_prompt(
    tmp_path, monkeypatch, single_page, language
):
    session, script, pages, preset, client, service = await _setup_batch(tmp_path, monkeypatch)
    neg_preset = ImagePromptPreset(
        name="Global Default Negative",
        kind=ImagePromptPresetKind.NEGATIVE_PROMPT,
        content="",
        tag_content="bad anatomy, watermark",
        natural_language_content="Avoid text overlays, watermarks, and extra limbs.",
        is_default=True,
    )
    session.add(neg_preset)
    session.commit()

    monkeypatch.setattr("backend.services.image_spec_service.ShotPlannerAgent", LanguagePlanner)
    LanguagePlanner.plans = []
    LanguagePlanner.fail_plan = False
    spec_service = ImageSpecService(ImageSpecRepository(session))
    _comp, spec_job, _spec_events = await compile_script(
        spec_service,
        script,
        language,
        prompt_type=preset.prompt_type,
        page_ids=[pages[1].id],
        resume_existing=False,
    )
    assert spec_job.status == JobStatus.SUCCEEDED
    LanguagePlanner.fail_plan = True
    common = dict(tool_preset_id=preset.id)
    batch, job = (
        service.submit_generate_for_page(**preview_generation(service, preset.id, page_id=pages[1].id), page_id=pages[1].id, **common)
        if single_page
        else service.submit_generate_for_script(**preview_generation(service, preset.id, script_id=script.id, page_ids=[pages[1].id]), script_id=script.id,  **common)
    )
    final_job, events = await run_submitted_job(session, job.id, make_image_generation_handler(client))
    assert final_job.status == JobStatus.SUCCEEDED
    assert not any((ev.data.get("stage") or "").startswith("preparation_") for ev in events)
    assert len(client.queued) == 1
    batch = session.get(GenerationTask, batch.id)
    frozen = batch.input_snapshot
    assert frozen["page_order"] == [pages[1].id]
    spec = frozen["pages"][str(pages[1].id)]["spec"]
    assert spec["prompt_language"] == language.value
    assert PROMPTS_BY_LANG[language][preset.prompt_type] in spec["prompt"]["positive"]
    if language == ResolvedOutputLanguage.CHINESE:
        assert "reference sources" not in spec["prompt"]["positive"]
    assert spec["prompt"]["negative"] == "Avoid text overlays, watermarks, and extra limbs."
    assert prepare_renderer_spec(spec, preset) == spec
    session.close()


def test_language_request_validation():
    assert CompileImageSpecsRequest(page_ids=[1]).output_language is None
    assert CompileImageSpecsRequest(page_ids=[1], output_language="follow_ui").output_language == AIOutputLanguage.FOLLOW_UI
    assert CompileImageSpecsRequest(page_ids=[1], output_language="zh").output_language == AIOutputLanguage.CHINESE
    assert CompileImageSpecsRequest(page_ids=[1], output_language="en").output_language == AIOutputLanguage.ENGLISH
    with pytest.raises(ValidationError):
        CompileImageSpecsRequest(page_ids=[1], output_language="original")
    with pytest.raises(ValidationError):
        CompileImageSpecsRequest(page_ids=[1], output_language="unsupported")
