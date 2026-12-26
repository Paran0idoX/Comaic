"""通过模拟 ComfyUI 与临时数据库验证整批预检查及暂停后的冻结输入。"""

import asyncio
from copy import deepcopy
import hashlib
from io import BytesIO
import json

from PIL import Image
import pytest
from sqlalchemy import select

from backend.tests.job_test_helpers import preview_generation
from backend.i18n.errors import AppError
from backend.models.comic import ComicPage, GenerationRun, GenerationTask, ImageSpec, VisualAsset
from backend.models.enums import (
    ApprovalStatus, ComicPageStatus, GenerationTaskKind,
    GenerationTaskStatus, ImageGenerationProvider, ImagePromptType,
    JobStatus, PageScriptReviewStatus, SeedStrategy, VisualAssetRole,
)
from backend.repositories.comic_repository import ComicRepository
from backend.repositories.image_spec_repository import ImageSpecRepository
from backend.services.image_generation_service import ImageGenerationService
from backend.services.image_spec_service import ImageSpecService
from backend.services.renderer_backends import ComfyUIBackend
from backend.storage import get_object_store
from backend.storage.ingest import ImageIngestService
from backend.tests.job_test_helpers import (
    compile_specs_via_job,
    make_image_generation_handler,
    run_submitted_job,
)
from backend.tests.test_image_spec_service import (
    FakeShotPlannerAgent, _seed_project, _session,
)
from backend.tests.test_reference_inputs import _preset, _spec


def _png(color=(40, 70, 100)) -> bytes:
    content = BytesIO()
    Image.new("RGB", (16, 16), color).save(content, format="PNG")
    return content.getvalue()


class FakeComfyClient:
    """模拟所有图片/队列操作，确保测试不连接本地或远程生图服务。"""

    def __init__(self):
        self.base_url = "http://mock-comfy.invalid"
        self.uploads = []
        self.queued = []

    def upload_image(self, **kwargs):
        self.uploads.append(kwargs)
        return f"mock-upload-{len(self.uploads)}.png"

    def queue_prompt(self, workflow):
        self.queued.append(deepcopy(workflow))
        return f"mock-request-{len(self.queued)}"

    def get_history(self, external_id):
        return {external_id: {
            "status": {"completed": True, "status_str": "success"},
            "outputs": {"save": {"images": [{"filename": f"{external_id}.png", "type": "output"}]}},
        }}

    def get_queue(self):
        return {"queue_running": [], "queue_pending": []}

    def extract_output_images(self, _history, external_id):
        return [{"filename": f"{external_id}.png", "subfolder": "", "type": "output"}]

    def extract_execution_error(self, _history, _external_id):
        return None

    def download_view_image(self, **_kwargs):
        return _png()


class BatchShotPlanner(FakeShotPlannerAgent):
    """参考图测试显式声明第二页物品入镜，不再依赖前页拾取事件。"""

    async def plan(self, *, page, snapshot, **kwargs):
        plan = await super().plan(page=page, snapshot=snapshot, **kwargs)
        plan["scene"]["visible_prop_keys"] = ["brass_key"] if page["page_no"] == 2 else []
        for subject in plan["subjects"]:
            subject["visible_prop_keys"] = []
        return plan


async def _setup_batch(tmp_path, monkeypatch, *, capacity=3):
    del tmp_path
    def no_api_requests(*_args, **_kwargs):
        raise AssertionError("Tests must not contact an image API")
    monkeypatch.setattr("backend.services.renderer_backends.requests.post", no_api_requests)
    monkeypatch.setattr("backend.services.image_spec_service.ShotPlannerAgent", BatchShotPlanner)
    session = _session()
    script, pages = _seed_project(session)
    ingest = ImageIngestService(session, get_object_store())
    for index, asset in enumerate(session.scalars(select(VisualAsset)).all(), 1):
        content = _png((index * 10, 40, 70))
        ingested = ingest.ingest(content)
        asset.object_id = ingested.stored_object.id
        asset.mime_type = ingested.content_type
        asset.width = ingested.width
        asset.height = ingested.height
        asset.sha256 = ingested.sha256
    preset = _preset(comfy=True, capacity=capacity)
    bindings, workflow = deepcopy(preset.bindings), deepcopy(preset.workflow)
    bindings["bindings"].append({"source": "prompt.negative", "node_id": "6", "input_name": "text"})
    workflow["6"] = {"inputs": {"text": "old negative"}}
    preset.bindings, preset.workflow = bindings, workflow
    session.add(preset)
    session.commit()
    spec_service = ImageSpecService(ImageSpecRepository(session))
    _comp, spec_job, _spec_events = await compile_specs_via_job(
        spec_service,
        script_id=script.id,
        shot_planner_preset_id=None,
        prompt_type=preset.prompt_type,
        concurrency=1,
    )
    assert spec_job.status == JobStatus.SUCCEEDED
    client = FakeComfyClient()
    service = ImageGenerationService(ComicRepository(session), comfy_client=client)
    return session, script, pages, preset, client, service


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["invalid_binding", "missing_second_page_file"])
async def test_second_page_preflight_failure_has_zero_uploads_and_submissions(tmp_path, monkeypatch, failure):
    session, script, _pages, preset, client, service = await _setup_batch(tmp_path, monkeypatch)
    if failure == "invalid_binding":
        bindings = deepcopy(preset.bindings)
        bindings["bindings"][0]["node_id"] = "nonexistent-node"
        preset.bindings = bindings
        session.commit()
    if failure == "missing_second_page_file":
        # brass_key 只在第二页入镜；第一页的所有参考均有效。
        prop = session.scalar(select(VisualAsset).where(VisualAsset.role == VisualAssetRole.PROP_REFERENCE))
        get_object_store().delete(prop.stored_object.key)
    with pytest.raises((AppError, ValueError)):
        service.submit_generate_for_script(**preview_generation(service, preset.id, script_id=script.id), script_id=script.id, tool_preset_id=preset.id, candidates_per_page=1)
    assert client.uploads == client.queued == []
    assert session.scalars(select(GenerationRun)).all() == []
    assert session.scalars(select(GenerationTask).where(GenerationTask.task_kind == GenerationTaskKind.BATCH)).all() == []


@pytest.mark.asyncio
async def test_stale_context_hash_fails_before_any_submission(tmp_path, monkeypatch):
    """未开始批次中过期上下文的规格必须重新准备，不能在校验前上传或提交。"""
    session, script, _pages, preset, client, service = await _setup_batch(tmp_path, monkeypatch)
    for spec in session.scalars(select(ImageSpec).where(ImageSpec.page_id == _pages[0].id)).all():
        spec.context_hash = "0" * 64
    session.commit()
    with pytest.raises(ValueError, match="ImageSpec is stale"):
        service.submit_generate_for_script(
            **preview_generation(service, preset.id, script_id=script.id),
            script_id=script.id,
            tool_preset_id=preset.id,
            candidates_per_page=1,
            seed_strategy=SeedStrategy.PER_PAGE,
        )
    assert client.uploads == client.queued == []
    assert session.scalars(select(GenerationRun)).all() == []


@pytest.mark.asyncio
@pytest.mark.parametrize("legacy_prompt", [False, True])
async def test_continue_uses_frozen_page_ids_tool_images_prompt_and_seeds(tmp_path, monkeypatch, legacy_prompt):
    session, script, pages, preset, client, service = await _setup_batch(tmp_path, monkeypatch)
    original_tool_id = preset.id
    original_bindings = deepcopy(preset.bindings)
    cancel_token = asyncio.Event()
    original_queue = client.queue_prompt

    def queue_then_cancel(workflow):
        result = original_queue(workflow)
        cancel_token.set()
        return result

    monkeypatch.setattr(client, "queue_prompt", queue_then_cancel)
    batch, job = service.submit_generate_for_script(**preview_generation(service, preset.id, script_id=script.id), script_id=script.id, tool_preset_id=preset.id, candidates_per_page=1)
    batch_id = batch.id
    final_job, _events = await run_submitted_job(
        session,
        job.id,
        make_image_generation_handler(client),
        cancel_token=cancel_token,
    )
    assert final_job.status == JobStatus.SUSPENDED
    assert len(client.queued) == 1
    monkeypatch.setattr(client, "queue_prompt", original_queue)
    batch = session.get(GenerationTask, batch_id)
    frozen = deepcopy(batch.input_snapshot)
    if legacy_prompt:
        # 模拟升级前保存的 Prompt，续跑不能用新编译器或编号逻辑重建它。
        historical_spec = frozen["pages"][str(pages[1].id)]["spec"]
        historical_spec["prompt"]["positive"] = "Historical frozen positive prompt with original image labels."
        historical_spec["prompt"]["negative"] = "Historical frozen negative prompt."
        historical_spec["compiler"]["version"] = "historical"
    batch.input_snapshot = frozen
    session.commit()
    before_snapshot = deepcopy(batch.input_snapshot)
    saved_page = frozen["pages"][str(pages[1].id)]
    frozen_asset_ids = [item["asset_id"] for item in saved_page["spec"]["reference_inputs"]["items"]]
    frozen_seed = saved_page["seeds"][0][1]

    # 同一工具可修改 Provider、容量、workflow 和 prompt type，但原批次继续用冻结配置。
    preset.provider = ImageGenerationProvider.OPENAI_IMAGES_COMPATIBLE
    preset.prompt_type = ImagePromptType.TAG
    preset.workflow = {}
    preset.bindings = {}
    preset.capabilities = {"features": ["txt2img"], "reference_images": {"max_images": 0}}
    preset.api_base_url, preset.model = "https://should-not-be-called.invalid", "changed-model"
    for page in pages:
        page.script_review_status = PageScriptReviewStatus.UNREVIEWED
        page.visual_description = "changed after batch start"
        page.scene_conditions = {"time_of_day": "day", "weather": "snow", "lighting": "daylight", "atmosphere": "calm"}
    later_page = ComicPage(project_id=script.project_id, script_id=script.id, section=pages[0].section, page_no=3, visual_description="added later", status=ComicPageStatus.SCRIPT_READY, script_review_status=PageScriptReviewStatus.UNREVIEWED)
    session.add(later_page)
    for asset in session.scalars(select(VisualAsset)).all():
        asset.status = ApprovalStatus.DRAFT
    session.commit()

    def no_live_sources(*_args, **_kwargs):
        raise AssertionError("Frozen continuation must not consult current source hashes")
    monkeypatch.setattr(ImageSpecService, "current_page_context_source_hash", no_live_sources)
    monkeypatch.setattr(ImageSpecService, "current_page_context_hashes", no_live_sources)
    monkeypatch.setattr(ImageSpecService, "current_image_spec_source_hash", no_live_sources)
    monkeypatch.setattr("backend.services.reference_inputs.apply_reference_prompt", no_live_sources)
    monkeypatch.setattr("backend.services.image_spec_compilers.BaseImageSpecCompiler.compile", no_live_sources)
    _batch2, cont_job = service.submit_continue_for_batch(
        batch_task_id=batch_id,
        tool_preset_id=original_tool_id,
        seed_strategy=SeedStrategy.PER_PAGE,
        candidates_per_page=1,
    )
    final_cont, cont_events = await run_submitted_job(session, cont_job.id, make_image_generation_handler(client))
    assert final_cont.status == JobStatus.SUCCEEDED
    final_status = next(ev.data for ev in reversed(cont_events) if ev.type == "status")
    assert final_status["result"]["total"] == 1
    assert final_status["result"]["failed"] == 0
    assert len(client.queued) == 2
    assert client.queued[-1]["1"]["inputs"]["text"] == saved_page["spec"]["prompt"]["positive"]
    assert client.queued[-1]["6"]["inputs"]["text"] == saved_page["spec"]["prompt"]["negative"]
    assert client.queued[-1]["2"]["inputs"]["seed"] == frozen_seed
    resumed_run = session.scalars(select(GenerationRun).where(GenerationRun.page_id == pages[1].id)).one()
    assert resumed_run.tool_preset_id == original_tool_id
    assert resumed_run.provider == ImageGenerationProvider.COMFYUI
    assert resumed_run.prompt_type == ImagePromptType.NATURAL_LANGUAGE
    assert resumed_run.bindings == original_bindings
    applied = resumed_run.applied_spec
    assert [item["asset_id"] for item in applied["reference_inputs"]["items"]] == frozen_asset_ids
    assert session.get(GenerationTask, batch_id).input_snapshot == before_snapshot
    assert session.get(GenerationTask, batch_id).status == GenerationTaskStatus.SUCCEEDED


@pytest.mark.asyncio
async def test_partial_failure_keeps_batch_retryable_and_only_retries_missing_page(tmp_path, monkeypatch):
    """批次部分失败不能显示为全部成功；继续仅补齐失败页面且沿用冻结 seed。"""
    session, script, pages, preset, client, service = await _setup_batch(tmp_path, monkeypatch)
    queue = client.queue_prompt
    failed_once = False

    def fail_second_submission_once(workflow):
        nonlocal failed_once
        if len(client.queued) == 1 and not failed_once:
            failed_once = True
            raise RuntimeError("Simulated temporary submission failure")
        return queue(workflow)

    monkeypatch.setattr(client, "queue_prompt", fail_second_submission_once)
    batch, job = service.submit_generate_for_script(
        **preview_generation(service, preset.id, script_id=script.id),
        script_id=script.id, tool_preset_id=preset.id,
        candidates_per_page=1,
    )
    batch_id = batch.id
    final_job, events = await run_submitted_job(session, job.id, make_image_generation_handler(client))
    assert final_job.status == JobStatus.FAILED
    final_status = next(ev.data for ev in reversed(events) if ev.type == "status")
    assert final_status["result"]["succeeded"] == final_status["result"]["failed"] == 1
    assert session.get(GenerationTask, batch_id).status == GenerationTaskStatus.FAILED
    assert session.get(GenerationTask, batch_id).error_message is None
    assert session.get(GenerationTask, batch_id).error_code == "image_generation.partial_failure"
    failed_run = session.scalars(select(GenerationRun).where(GenerationRun.page_id == pages[1].id)).one()

    _batch2, cont_job = service.submit_continue_for_batch(
        batch_task_id=batch_id, tool_preset_id=preset.id,
        seed_strategy=SeedStrategy.PER_PAGE, candidates_per_page=1,
    )
    final_cont, cont_events = await run_submitted_job(session, cont_job.id, make_image_generation_handler(client))
    assert [ev.data["page_id"] for ev in cont_events if ev.type == "progress" and ev.data.get("stage") == "page_done"] == [pages[1].id]
    assert final_cont.status == JobStatus.SUCCEEDED
    cont_status = next(ev.data for ev in reversed(cont_events) if ev.type == "status")
    assert cont_status["result"]["total"] == 1
    assert len(client.queued) == 2
    retried_run = session.scalars(select(GenerationRun).order_by(GenerationRun.id.desc())).first()
    assert retried_run.candidate_index == failed_run.candidate_index
    assert retried_run.seed == failed_run.seed


@pytest.mark.asyncio
@pytest.mark.parametrize("missing_order", [False, True])
async def test_fifty_page_resume_preserves_numeric_page_order(tmp_path, monkeypatch, missing_order):
    """两位数页 ID 经规范 JSON 排序后，续跑仍必须按冻结的页序提交。"""
    session, script, pages, preset, client, service = await _setup_batch(tmp_path, monkeypatch)
    template = session.scalar(select(ImageSpec).where(
        ImageSpec.page_id == pages[-1].id,
        ImageSpec.prompt_type == ImagePromptType.NATURAL_LANGUAGE,
    ))
    # 模拟分段并行落库：页面主键与页码不一致，不能按数字 page_id 修复。
    for page_no in range(50, 2, -1):
        page = ComicPage(project_id=script.project_id, script_id=script.id, section=pages[-1].section,
                         page_no=page_no, visual_description=f"Page {page_no}",
                         status=ComicPageStatus.SPEC_READY,
                         script_review_status=PageScriptReviewStatus.PASSED)
        session.add(page)
        session.flush()
        # 只放大已编译的本地 fixture，测试提交顺序而不调用规划/生图模型。
        values = {column.name: getattr(template, column.name)
                  for column in ImageSpec.__table__.columns
                  if column.name not in {"id", "page_id", "created_at", "updated_at"}}
        session.add(ImageSpec(page_id=page.id, **values))
        pages.append(page)
    pages.sort(key=lambda page: page.page_no)
    session.commit()
    monkeypatch.setattr(ImageSpecService, "current_page_context_hashes",
                        lambda _self, _script_id, **_kwargs: {
                            item.page_id: item.context_hash
                            for item in session.scalars(select(ImageSpec)).all()
                        })
    monkeypatch.setattr(ImageSpecService, "current_image_spec_source_hash",
                        lambda _self, spec: spec.source_hash)

    cancel_token = asyncio.Event()
    original_queue = client.queue_prompt

    def queue_three_then_cancel(workflow):
        result = original_queue(workflow)
        if len(client.queued) == 3:
            cancel_token.set()
        return result

    monkeypatch.setattr(client, "queue_prompt", queue_three_then_cancel)
    batch, job = service.submit_generate_for_script(
        **preview_generation(service, preset.id, script_id=script.id),
        script_id=script.id, tool_preset_id=preset.id,
        candidates_per_page=1,
    )
    batch_id = batch.id
    final_job, first_events = await run_submitted_job(
        session,
        job.id,
        make_image_generation_handler(client),
        cancel_token=cancel_token,
    )
    assert final_job.status == JobStatus.SUSPENDED
    completed_pages = [
        ev.data["page_no"] for ev in first_events if ev.type == "progress" and ev.data.get("stage") == "page_done"
    ]
    assert completed_pages == [1, 2, 3]
    monkeypatch.setattr(client, "queue_prompt", original_queue)
    batch = session.get(GenerationTask, batch_id)
    snapshot = deepcopy(batch.input_snapshot)
    assert snapshot["page_order"] == [page.id for page in pages]
    # 模拟 JSONB 等字典键按字符串排序重排，确保续跑始终按 page_order 顺序执行。
    snapshot["pages"] = dict(sorted(snapshot["pages"].items()))
    assert list(snapshot["pages"]) != [str(page.id) for page in pages]
    if missing_order:
        snapshot.pop("page_order")
        with pytest.raises(AppError, match=".*") as exc:
            service._ordered_frozen_pages(snapshot)
        assert exc.value.code == "image_generation.page_scope_invalid"
        return
    batch.input_snapshot = snapshot
    session.commit()
    before_snapshot = deepcopy(batch.input_snapshot)

    _batch2, cont_job = service.submit_continue_for_batch(
        batch_task_id=batch_id, tool_preset_id=preset.id,
        seed_strategy=SeedStrategy.PER_PAGE, candidates_per_page=1,
    )
    final_cont, cont_events = await run_submitted_job(session, cont_job.id, make_image_generation_handler(client))
    assert final_cont.status == JobStatus.SUCCEEDED
    assert [ev.data["page_no"] for ev in cont_events if ev.type == "progress" and ev.data.get("stage") == "page_done"] == list(range(4, 51))
    cont_status = next(ev.data for ev in reversed(cont_events) if ev.type == "status")
    assert cont_status["result"]["total"] == cont_status["result"]["succeeded"] == 47
    assert cont_status["result"]["failed"] == 0
    assert len(client.queued) == 50
    assert session.get(GenerationTask, batch_id).input_snapshot == before_snapshot
    assert [run.page.page_no for run in session.scalars(select(GenerationRun).order_by(GenerationRun.id))] == list(range(1, 51))


@pytest.mark.asyncio
async def test_missing_explicit_control_is_rejected_before_any_reference_upload(tmp_path):
    preset, spec = _preset(comfy=True), _spec(tmp_path, count=1)
    capabilities = deepcopy(preset.capabilities)
    capabilities["features"].append("pose")
    preset.capabilities = capabilities
    bindings, workflow = deepcopy(preset.bindings), deepcopy(preset.workflow)
    bindings["bindings"].append({"source": "subjects[0].controls.pose", "node_id": "7", "input_name": "image"})
    workflow["7"] = {"inputs": {"image": "example-pose.png"}}
    preset.bindings, preset.workflow = bindings, workflow
    spec["subjects"] = [{"controls": {"pose": {"storage_kind": "local_file", "object_key": "images/test/missing-pose.png", "role": "pose"}}}]
    spec["required_capabilities"].append("pose")
    client = FakeComfyClient()
    with pytest.raises(AppError):
        await ComfyUIBackend(preset, client).submit(spec=spec, seed=10)
    assert client.uploads == client.queued == []


@pytest.mark.asyncio
async def test_miswired_reference_consumer_is_rejected_before_any_upload(tmp_path):
    preset, spec = _preset(comfy=True), _spec(tmp_path, count=1)
    workflow = deepcopy(preset.workflow)
    workflow["8"] = {"inputs": {"image": "unrelated-example.png"}}
    # 声明的第一个slot是loader3，而消费节点实际上仍指向样例loader8。
    workflow["10"]["inputs"]["image1"] = ["8", 0]
    preset.workflow = workflow
    client = FakeComfyClient()
    with pytest.raises((AppError, ValueError)):
        await ComfyUIBackend(preset, client).submit(spec=spec, seed=10)
    assert client.uploads == client.queued == []


@pytest.mark.asyncio
@pytest.mark.parametrize("output_index", [0, 1])
async def test_undeclared_reference_consumer_is_rejected_before_any_upload(tmp_path, output_index):
    preset, spec = _preset(comfy=True), _spec(tmp_path, count=1)
    workflow = deepcopy(preset.workflow)
    # 第二槽为空；遗漏图片或 mask 消费者都会在移除 loader 后留下悬空连接。
    workflow["11"] = {"inputs": {"condition": ["4", output_index]}}
    preset.workflow = workflow
    client = FakeComfyClient()
    with pytest.raises(ValueError, match="undeclared consumer"):
        await ComfyUIBackend(preset, client).submit(spec=spec, seed=10)
    assert client.uploads == client.queued == []


@pytest.mark.asyncio
async def test_all_declared_consumers_are_disconnected_for_empty_reference_slot(tmp_path):
    preset, spec = _preset(comfy=True), _spec(tmp_path, count=1)
    workflow, bindings = deepcopy(preset.workflow), deepcopy(preset.bindings)
    workflow["11"] = {"inputs": {"mask": ["4", 1], "strength": 0.5}}
    bindings["reference_slots"][1]["disconnect"].append({"node_id": "11", "input_name": "mask"})
    preset.workflow, preset.bindings = workflow, bindings
    client = FakeComfyClient()
    submission = await ComfyUIBackend(preset, client).submit(spec=spec, seed=10)
    assert "4" not in submission.workflow
    assert submission.workflow["11"]["inputs"] == {"strength": 0.5}
    assert len(client.uploads) == len(client.queued) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["capacity", "missing_file"])
async def test_comfy_reference_omissions_are_reported_as_run_degradations(tmp_path, failure):
    preset, spec = _preset(comfy=True, capacity=2), _spec(tmp_path)
    if failure == "missing_file":
        spec["reference_plan"]["items"][1]["object_key"] = "images/test/missing-auxiliary.png"
    client = FakeComfyClient()
    submission = await ComfyUIBackend(preset, client).submit(spec=spec, seed=10)
    # 未选中的辅助图不传输；它的文件缺失不会阻止能成功提交的主图。
    expected = "reference.capacity_exceeded"
    assert [item["code"] for item in submission.degradations] == [expected]
    assert submission.degradations == submission.applied_spec["reference_inputs"]["degradations"]
    assert [item["asset_id"] for item in submission.applied_spec["reference_inputs"]["items"]] == [1, 3]
    assert len(client.uploads) == 2


@pytest.mark.asyncio
async def test_legacy_renderer_name_child_binding_still_resolves_after_local_preflight(tmp_path):
    preset = _preset(comfy=True)
    original = _spec(tmp_path, count=1)["reference_plan"]["items"][0]
    spec = {"prompt": {"positive": "legacy prompt", "negative": ""}, "subjects": [{"identity": {"references": [original]}}], "scene": {}, "required_capabilities": ["txt2img", "reference_image"]}
    bindings = deepcopy(preset.bindings)
    bindings["reference_slots"] = []
    bindings["bindings"].append({"source": "subjects[0].identity.references[0].renderer_name", "node_id": "3", "input_name": "image"})
    preset.bindings = bindings
    client = FakeComfyClient()
    submitted = await ComfyUIBackend(preset, client).submit(spec=spec, seed=10)
    assert client.uploads[0]["content"] == b"original image 0"
    assert submitted.workflow["3"]["inputs"]["image"] == "mock-upload-1.png"
