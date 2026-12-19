"""漫画出图仅消费已准备的提示词，不触发镜头规划或语言转换。"""

from copy import deepcopy

import pytest
from pydantic import ValidationError
from sqlalchemy import delete, select

from backend.tests.job_test_helpers import preview_generation
from backend.api.schemas.image_generation import GenerateImagesRequest
from backend.i18n.errors import AppError, app_error_from_exception
from backend.models.comic import GenerationRun, GenerationTask, ImageSpec, ImagePromptPreset
from backend.tests.test_reference_batch_snapshot import BatchShotPlanner, _setup_batch
from backend.api.image_generation import page_to_response
from backend.models.enums import ImagePromptPresetKind, ImageSpecSource, JobStatus
from backend.repositories.image_spec_repository import ImageSpecRepository
from backend.services.image_spec_service import ImageSpecService
from backend.tests.job_test_helpers import make_image_generation_handler, run_submitted_job


async def deny_planning(*_args, **_kwargs):
    raise AssertionError("Image generation must not prepare prompts")


@pytest.mark.asyncio
@pytest.mark.parametrize("missing", [True, False])
@pytest.mark.parametrize("single_page", [True, False])
async def test_missing_or_stale_prompts_fail_before_upload_without_model_calls(tmp_path, monkeypatch, missing, single_page):
    session, script, pages, preset, client, service = await _setup_batch(tmp_path, monkeypatch)
    if missing:
        session.execute(delete(ImageSpec).where(ImageSpec.page_id == pages[1].id))
    else:
        pages[1].visual_description += " Changed input."
    session.commit()
    before = session.scalars(select(ImageSpec.id)).all()
    monkeypatch.setattr(BatchShotPlanner, "plan", deny_planning)
    with pytest.raises(ValueError) as exc:
        if single_page:
            service.submit_generate_for_page(**preview_generation(service, preset.id, page_id=pages[1].id), page_id=pages[1].id, tool_preset_id=preset.id)
        else:
            service.submit_generate_for_script(**preview_generation(service, preset.id, script_id=script.id), script_id=script.id, tool_preset_id=preset.id)
    assert app_error_from_exception(exc.value).code == ("image_spec.not_found" if missing else "image_spec.stale")
    assert client.queued == client.uploads == []
    assert session.scalars(select(ImageSpec.id)).all() == before
    assert not session.scalars(select(GenerationRun)).all()
    assert not session.scalars(select(GenerationTask)).all()
    session.close()


@pytest.mark.asyncio
async def test_prepared_subset_generates_without_modifying_any_prompt(tmp_path, monkeypatch):
    session, script, pages, preset, client, service = await _setup_batch(tmp_path, monkeypatch)
    before = {spec.id: deepcopy(spec.spec) for spec in session.scalars(select(ImageSpec))}
    monkeypatch.setattr(BatchShotPlanner, "plan", deny_planning)
    _batch, job = service.submit_generate_for_script(
        **preview_generation(service, preset.id, script_id=script.id, page_ids=[pages[1].id]),
        script_id=script.id, tool_preset_id=preset.id,

    )
    final_job, events = await run_submitted_job(session, job.id, make_image_generation_handler(client))
    assert final_job.status == JobStatus.SUCCEEDED
    assert not any((event.data.get("stage") or "").startswith("preparation_") for event in events)
    assert len(client.queued) == 1
    assert {spec.id: spec.spec for spec in session.scalars(select(ImageSpec))} == before
    session.close()


@pytest.mark.asyncio
async def test_page_response_marks_existing_outdated_prompts_without_preparing(tmp_path, monkeypatch):
    session, script, pages, _, client, service = await _setup_batch(tmp_path, monkeypatch)
    spec_service = ImageSpecService(ImageSpecRepository(session))
    hashes = spec_service.current_page_context_hashes(script.id)
    response = page_to_response(pages[1], service.repository, current_context_hash=hashes[pages[1].id])
    assert response.latest_spec_id is not None
    assert response.spec_source == ImageSpecSource.COMPILED
    assert not response.spec_stale
    spec = session.get(ImageSpec, response.latest_spec_id)
    before = deepcopy(spec.spec)
    pages[1].visual_description += " Changed script."
    session.commit()
    monkeypatch.setattr(BatchShotPlanner, "plan", deny_planning)
    hashes = spec_service.current_page_context_hashes(script.id)
    response = page_to_response(pages[1], service.repository, current_context_hash=hashes[pages[1].id])
    assert response.spec_stale
    assert spec.spec == before
    assert client.queued == client.uploads == []
    session.close()


@pytest.mark.asyncio
async def test_manual_spec_exposes_manual_spec_source_and_generates_cleanly(tmp_path, monkeypatch):
    session, script, pages, preset, client, service = await _setup_batch(tmp_path, monkeypatch)
    spec_service = ImageSpecService(ImageSpecRepository(session))
    hashes = spec_service.current_page_context_hashes(script.id)
    initial = page_to_response(pages[0], service.repository, current_context_hash=hashes[pages[0].id])
    assert initial.spec_source == ImageSpecSource.COMPILED
    spec_service.update_image_spec(
        spec_id=initial.latest_spec_id,
        positive_prompt="Manual positive prompt for generation",
    )
    hashes = spec_service.current_page_context_hashes(script.id)
    manual_resp = page_to_response(pages[0], service.repository, current_context_hash=hashes[pages[0].id])
    assert manual_resp.spec_source == ImageSpecSource.MANUAL
    assert manual_resp.spec_stale is False
    _batch, job = service.submit_generate_for_script(
        **preview_generation(service, preset.id, script_id=script.id, page_ids=[pages[0].id]),
        script_id=script.id,
        tool_preset_id=preset.id,

    )
    final_job, _ = await run_submitted_job(session, job.id, make_image_generation_handler(client))
    assert final_job.status == JobStatus.SUCCEEDED
    assert "Manual positive prompt for generation" in client.queued[0]["1"]["inputs"]["text"]
    session.close()


@pytest.mark.asyncio
async def test_comic_generation_unified_negative_prompt_override_and_clear_without_mutating_preset(
    tmp_path, monkeypatch
):
    """漫画出图支持按工具 prompt_type 注入全局默认负向词、本次覆盖或清空，且不回写全局预设。"""
    session, script, pages, preset, client, service = await _setup_batch(tmp_path, monkeypatch)
    neg_preset = ImagePromptPreset(
        name="Global Default Negative",
        kind=ImagePromptPresetKind.NEGATIVE_PROMPT,
        content="",
        tag_content="lowres, watermark",
        natural_language_content="Avoid blurry details, text overlays, and watermarks.",
        is_default=True,
    )
    session.add(neg_preset)
    session.commit()
    original_nl = neg_preset.natural_language_content

    # 1) 未传 negative_prompt：自动注入全局默认负向预设（匹配工具 natural_language）
    b1, j1 = service.submit_generate_for_page(**preview_generation(service, preset.id, page_id=pages[0].id), page_id=pages[0].id, tool_preset_id=preset.id)
    fj1, _ = await run_submitted_job(session, j1.id, make_image_generation_handler(client))
    assert fj1.status == JobStatus.SUCCEEDED
    assert client.queued[-1]["6"]["inputs"]["text"] == original_nl
    assert session.get(GenerationTask, b1.id).input_snapshot["negative_prompt"] == original_nl

    # 2) 本次显式覆盖负向词：仅影响本次任务，不修改全局预设
    b2, j2 = service.submit_generate_for_page(
        **preview_generation(service, preset.id, page_id=pages[0].id),
        page_id=pages[0].id,
        tool_preset_id=preset.id,
        negative_prompt="Custom per-run negative override",
    )
    fj2, _ = await run_submitted_job(session, j2.id, make_image_generation_handler(client))
    assert fj2.status == JobStatus.SUCCEEDED
    assert client.queued[-1]["6"]["inputs"]["text"] == "Custom per-run negative override"
    assert session.get(GenerationTask, b2.id).input_snapshot["negative_prompt"] == "Custom per-run negative override"

    # 3) 本次显式清空负向词（""）：本次传空串，不回退到全局预设
    b3, j3 = service.submit_generate_for_script(
        **preview_generation(service, preset.id, script_id=script.id, page_ids=[pages[0].id]),
        script_id=script.id,

        tool_preset_id=preset.id,
        negative_prompt="",
    )
    fj3, _ = await run_submitted_job(session, j3.id, make_image_generation_handler(client))
    assert fj3.status == JobStatus.SUCCEEDED
    assert client.queued[-1]["6"]["inputs"]["text"] == ""
    assert session.get(GenerationTask, b3.id).input_snapshot["negative_prompt"] == ""

    session.refresh(neg_preset)
    assert neg_preset.natural_language_content == original_nl
    session.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("page_ids", [[], [999999]])
async def test_invalid_page_scope_rejected(tmp_path, monkeypatch, page_ids):
    session, script, _, preset, client, service = await _setup_batch(tmp_path, monkeypatch)
    with pytest.raises(AppError) as exc:
        service.submit_generate_for_script(
            **preview_generation(service, preset.id, script_id=script.id, page_ids=page_ids),
            script_id=script.id, tool_preset_id=preset.id,
        )
    assert exc.value.code == "image_generation.page_scope_invalid"
    assert client.queued == client.uploads == []
    session.close()


@pytest.mark.parametrize("page_ids", [[], [0], [-1]])
def test_request_rejects_invalid_page_ids(page_ids):
    with pytest.raises(ValidationError):
        GenerateImagesRequest(tool_preset_id=1, page_ids=page_ids)


def test_comic_size_request_defaults_and_validation():
    request = GenerateImagesRequest(tool_preset_id=1, page_ids=[1], expected_scope={1: 'preview'})
    assert (request.width, request.height) == (1024, 1536)
    assert GenerateImagesRequest(tool_preset_id=1, page_ids=[1], expected_scope={1: 'preview'}, width=768, height=1024).width == 768
    # 支持 2K(4MP)、3K(8MP, 如 9:16 2112x3776) 与 4K(16MP, 如 3008x5344 / 4096x4096) 高分辨率模型。
    for valid_w, valid_h in [(1632, 2464), (2112, 3776), (2304, 3456), (3008, 5344), (4096, 4096)]:
        high_res = GenerateImagesRequest(tool_preset_id=1, page_ids=[1], expected_scope={1: 'preview'}, width=valid_w, height=valid_h)
        assert (high_res.width, high_res.height) == (valid_w, valid_h)
    for invalid in [0, 255, 1025, 6176, True, "1024"]:
        with pytest.raises(ValidationError):
            GenerateImagesRequest(tool_preset_id=1, page_ids=[1], expected_scope={1: 'preview'}, width=invalid)
        with pytest.raises(ValidationError):
            GenerateImagesRequest(tool_preset_id=1, page_ids=[1], expected_scope={1: 'preview'}, height=invalid)
    with pytest.raises(ValidationError):
        GenerateImagesRequest(tool_preset_id=1, page_ids=[1], expected_scope={1: 'preview'}, width=6144, height=6144)


@pytest.mark.asyncio
@pytest.mark.parametrize("single_page", [False, True])
async def test_requested_comic_size_is_applied_and_frozen(tmp_path, monkeypatch, single_page):
    """单页和批量都应用本次宽高，不能改写已准备的模型无关规格。"""
    session, script, pages, preset, client, service = await _setup_batch(tmp_path, monkeypatch)
    before = {spec.id: deepcopy(spec.spec) for spec in session.scalars(select(ImageSpec))}
    workflow, bindings = deepcopy(preset.workflow), deepcopy(preset.bindings)
    workflow["7"] = {"inputs": {"width": 1024, "height": 1536}}
    bindings["bindings"].extend([
        {"source": "render.width", "node_id": "7", "input_name": "width"},
        {"source": "render.height", "node_id": "7", "input_name": "height"},
    ])
    preset.workflow, preset.bindings = workflow, bindings
    session.commit()
    kwargs = dict(tool_preset_id=preset.id, width=768, height=1024)
    batch, job = (
        service.submit_generate_for_page(**preview_generation(service, preset.id, page_id=pages[1].id), page_id=pages[1].id, **kwargs)
        if single_page
        else service.submit_generate_for_script(**preview_generation(service, preset.id, script_id=script.id, page_ids=[pages[1].id]), script_id=script.id,  **kwargs)
    )
    final_job, _events = await run_submitted_job(session, job.id, make_image_generation_handler(client))
    assert final_job.status == JobStatus.SUCCEEDED
    assert client.queued[0]["7"]["inputs"] == {"width": 768, "height": 1024}
    batch = session.get(GenerationTask, batch.id)
    frozen = batch.input_snapshot["pages"][str(pages[1].id)]["spec"]
    assert frozen["render"] == {"width": 768, "height": 1024}
    assert {spec.id: spec.spec for spec in session.scalars(select(ImageSpec))} == before
    session.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["reorder", "wrong_ids", "prompt", "missing_ids"])
async def test_preview_revision_guard_before_enqueue(tmp_path, monkeypatch, change):
    session, script, pages, preset, client, service = await _setup_batch(tmp_path, monkeypatch)
    page = pages[1]
    preview = page_to_response(page, service.repository, prompt_type=preset.prompt_type)
    expected = {page.id: preview.scope_revision}
    if change == "reorder":
        page.page_no += 10
    elif change == "wrong_ids":
        expected = {pages[0].id: preview.scope_revision}
    elif change == "prompt":
        session.get(ImageSpec, preview.latest_spec_id).positive_prompt += " changed"
    session.commit()
    with pytest.raises(AppError) as exc:
        service.submit_generate_for_script(
            script_id=script.id, tool_preset_id=preset.id,
            page_ids=None if change == "missing_ids" else [page.id], expected_scope=expected,
        )
    assert exc.value.status_code == (422 if change == "missing_ids" else 409)
    assert session.scalar(select(GenerationTask.id)) is None
