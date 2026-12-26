"""通用参考图目录和任务使用内存数据库与模拟 Provider，覆盖原图和归属边界。"""

from copy import deepcopy
import asyncio
import json

from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError
import pytest
from sqlalchemy.orm import sessionmaker

import backend.api.references as reference_api
import backend.services.references.generation_service as runtime_module
from backend.services.reference_inputs import frozen_preset
from backend.services.workflow_compiler import WorkflowCompiler, parse_bindings, parse_capabilities
from workflows.register_qwen21 import build_preset
from backend.api.references import reference_task_response
from backend.api.schemas.references import CreateReferenceTaskRequest
from backend.i18n.errors import AppError
from backend.models.comic import (
    ComicImage,
    ComicPage,
    ComicProject,
    ComicScript,
    OutfitVariant,
    ScriptSection,
)
from backend.models.enums import (
    ApprovalStatus,
    GenerationRunStatus,
    GenerationTaskStatus,
    ImageGenerationProvider,
    ReferenceSourceMode,
    ResolvedOutputLanguage,
    ScriptPlanStatus,
    VisualAssetRole,
    VisualEntityType,
)
from backend.repositories.reference_generation_repository import ReferenceGenerationRepository
from backend.repositories.visual_settings_repository import VisualSettingsRepository
from backend.services.references.catalog import CHARACTER_ROLES, selected_task_roles
from backend.services.references.generation_service import ReferenceGenerationService
from backend.services.visual_settings_service import VisualSettingsService
from backend.storage import get_object_store
from backend.storage.ingest import ImageIngestService
from backend.tests.test_reference_generation_service import FakeRenderer, _png_bytes, reference_fixture


def _override_session(factory):
    def _dep():
        with factory() as session:
            yield session

    return _dep


@pytest.fixture()
def catalog_fixture(reference_fixture):
    fixture = reference_fixture
    fixture["service"] = ReferenceGenerationService(ReferenceGenerationRepository(fixture["session"]))
    fixture["assets"] = VisualSettingsService(VisualSettingsRepository(fixture["session"]))
    return fixture


def _selection(fixture, roles=(VisualAssetRole.IDENTITY_SIDE,), **overrides):
    entity_type = overrides.get("entity_type", VisualEntityType.CHARACTER)
    result = {
        "project_id": fixture["project"].id,
        "entity_type": entity_type,
        "tool_preset_id": fixture["tool"].id,
        "roles": roles,
    }
    if entity_type == VisualEntityType.CHARACTER and "character_id" not in overrides:
        result["character_id"] = fixture["character"].id
    result.update(overrides)
    return result


def _task(fixture, **selection):
    preview = asyncio.run(fixture["service"].preview_reference_prompts(**selection))
    return fixture["service"].create_reference_task(candidate_count=2,
        prompts=preview["prompts"], **selection)


def _face(fixture, *, approve=True):
    return fixture["assets"].upload_asset(project_id=fixture["project"].id,
        entity_type=VisualEntityType.CHARACTER, character_id=fixture["character"].id,
        role=VisualAssetRole.IDENTITY_FACE, content=_png_bytes(), approve=approve)


def _sized_tool(fixture):
    payload = build_preset(comfy_base_url="http://127.0.0.1:8188", fixed_size=True)
    tool = fixture["tool"]
    tool.workflow = json.loads(payload["workflow_json"])
    tool.bindings = payload["bindings"]
    tool.capabilities = payload["capabilities"]
    fixture["session"].commit()
    return tool


def test_sizes_are_per_role_and_compiled_with_square_face_reference(catalog_fixture):
    fixture = catalog_fixture
    _sized_tool(fixture)
    _face(fixture)
    task = _task(fixture, **_selection(fixture, (VisualAssetRole.IDENTITY_FACE, VisualAssetRole.IDENTITY_FULL_BODY)))
    assert reference_task_response(task).sizes == {
        "identity_face": {"width": 1024, "height": 1024}, "identity_full_body": {"width": 896, "height": 1344}}
    for run in task.runs:
        spec = deepcopy(run.applied_spec)
        for item in spec["reference_inputs"]["items"]:
            item["renderer_name"] = "approved-square-face.png"
        preset = frozen_preset(fixture["tool"], spec)
        compiled = WorkflowCompiler().compile(workflow=preset.workflow, spec=spec,
            seed=run.seed, capabilities=parse_capabilities(preset.capabilities),
            bindings=parse_bindings(preset.bindings))
        expected = (1024, 1024) if run.role == VisualAssetRole.IDENTITY_FACE else (896, 1344)
        assert (compiled.workflow["8"]["inputs"]["width"], compiled.workflow["8"]["inputs"]["height"]) == expected
        assert compiled.workflow["5"]["inputs"]["latent_image"] == ["8", 0]
        assert len(spec["reference_inputs"]["items"]) == (0 if run.role == VisualAssetRole.IDENTITY_FACE else 1)


def test_scene_default_size_is_1024x1536_and_prop_remains_1024x1024(catalog_fixture):
    fixture = catalog_fixture
    _sized_tool(fixture)
    scene = fixture["assets"].create_scene(
        project_id=fixture["project"].id,
        scene_key="harbor_pier",
        name="Harbor Pier",
        environment_details="Wet wooden pier under fog lamps.",
    )
    prop = fixture["assets"].create_prop(
        project_id=fixture["project"].id,
        prop_key="brass_compass",
        name="Brass Compass",
        description="Aged brass compass with cracked glass.",
    )
    scene_task = _task(
        fixture,
        **_selection(
            fixture,
            (VisualAssetRole.SCENE_MASTER,),
            entity_type=VisualEntityType.SCENE,
            scene_id=scene.id,
        ),
    )
    prop_task = _task(
        fixture,
        **_selection(
            fixture,
            (VisualAssetRole.PROP_REFERENCE,),
            entity_type=VisualEntityType.PROP,
            prop_id=prop.id,
        ),
    )
    assert reference_task_response(scene_task).sizes == {"scene_master": {"width": 1024, "height": 1536}}
    assert reference_task_response(prop_task).sizes == {"prop_reference": {"width": 1024, "height": 1024}}
    scene_spec = scene_task.runs[0].applied_spec
    assert (scene_spec["render"]["width"], scene_spec["render"]["height"]) == (1024, 1536)
    prop_spec = prop_task.runs[0].applied_spec
    assert (prop_spec["render"]["width"], prop_spec["render"]["height"]) == (1024, 1024)


@pytest.mark.parametrize(
    "size",
    [
        {"width": 513, "height": 768},
        {"width": 256, "height": 6176},
        {"width": 6144, "height": 6144},
        {"width": True, "height": 768},
        {"width": 512},
        {"width": 512, "height": 768, "ignored": 1},
    ],
)
def test_invalid_sizes_fail_before_task_creation(catalog_fixture, size):
    fixture = catalog_fixture
    _sized_tool(fixture)
    with pytest.raises(AppError) as error:
        _task(fixture, **_selection(fixture, sizes={"identity_side": size}))
    assert error.value.code == "reference.size_invalid"
    assert fixture["service"].list_project_tasks(fixture["project"].id) == []


def test_high_resolution_reference_sizes_accepted(catalog_fixture):
    """参考图支持 2K/3K/4K（单边 256–6144 且总像素不超过 25MP）的 32 倍数尺寸。"""
    fixture = catalog_fixture
    _sized_tool(fixture)
    task = _task(fixture, **_selection(fixture, sizes={"identity_side": {"width": 2112, "height": 3776}}))
    render = task.runs[0].applied_spec["render"]
    assert (render["width"], render["height"]) == (2112, 3776)


@pytest.mark.parametrize("provider", [ImageGenerationProvider.COMFYUI, ImageGenerationProvider.OPENAI_IMAGES_COMPATIBLE])
def test_invalid_tool_blocks_unsized_reference_task_before_creation(catalog_fixture, provider):
    """不指定尺寸时也预检查实际配置，不能排队后才发现工具无法提交。"""
    fixture = catalog_fixture
    tool = fixture["tool"] if provider == ImageGenerationProvider.COMFYUI else fixture["openai_tool"]
    if provider == ImageGenerationProvider.COMFYUI:
        tool.bindings = {"bindings": [{"source": "prompt.positive", "node_id": "missing", "input_name": "text"}]}
    else:
        tool.api_base_url = None
    fixture["session"].commit()
    with pytest.raises((AppError, ValueError)):
        _task(fixture, **_selection(fixture, tool_preset_id=tool.id))
    assert fixture["service"].list_project_tasks(fixture["project"].id) == []


def test_explicit_size_rejected_by_unbound_tool_and_unselected_role(catalog_fixture):
    fixture = catalog_fixture
    with pytest.raises(AppError) as error:
        _task(fixture, **_selection(fixture, sizes={"identity_side": {"width": 512, "height": 768}}))
    assert error.value.code == "reference.size_unsupported"
    _sized_tool(fixture)
    with pytest.raises(AppError) as error:
        _task(fixture, **_selection(fixture, sizes={"identity_face": {"width": 768, "height": 768}}))
    assert error.value.code == "reference.size_invalid"


def test_custom_sizes_survive_pause_and_tool_change(catalog_fixture, monkeypatch):
    fixture = catalog_fixture
    _sized_tool(fixture)
    task = _task(fixture, **_selection(fixture, sizes={"identity_side": {"width": 640, "height": 960}}))
    renderer = FakeRenderer(on_wait=lambda call: fixture["service"].suspend_task(task.id) if call == 1 else None)
    monkeypatch.setattr(runtime_module, "backend_for_preset", lambda *a, **kw: renderer)
    asyncio.run(fixture["service"].run_task(task.id))
    assert fixture["service"].get_task(task.id).status == GenerationTaskStatus.SUSPENDED
    workflow = deepcopy(fixture["tool"].workflow)
    workflow["8"]["inputs"].update(width=1024, height=1024)
    fixture["tool"].workflow = workflow
    fixture["session"].commit()
    fixture["service"].prepare_continue(task.id)
    asyncio.run(fixture["service"].run_task(task.id))
    result = fixture["service"].get_task(task.id)
    assert result.status == GenerationTaskStatus.SUCCEEDED
    assert len(renderer.submissions) == 2
    for spec, _ in renderer.submissions:
        assert (spec["render"]["width"], spec["render"]["height"]) == (640, 960)
        assert spec["renderer_config"]["workflow"]["8"]["inputs"]["width"] == 768
    assert [(image.width, image.height) for run in result.runs for image in run.images] == [(640, 960), (640, 960)]


def test_provider_wrong_size_is_a_failure(catalog_fixture, monkeypatch):
    from backend.services.renderer_backends import RenderedArtifact
    fixture = catalog_fixture
    _sized_tool(fixture)
    task = _task(fixture, **_selection(fixture))
    renderer = FakeRenderer()
    async def wrong_size(*args, **kwargs):
        return [RenderedArtifact(content=_png_bytes(), filename="wrong.png")]
    renderer.wait = wrong_size
    monkeypatch.setattr(runtime_module, "backend_for_preset", lambda *a, **kw: renderer)
    asyncio.run(fixture["service"].run_task(task.id))
    result = fixture["service"].get_task(task.id)
    assert result.status == GenerationTaskStatus.FAILED
    assert all(run.error_code == "reference.size_mismatch" and not run.images for run in result.runs)


def test_openai_size_is_frozen_and_cannot_be_overridden_by_tool_extra_body(catalog_fixture, monkeypatch):
    from unittest.mock import Mock
    import backend.services.renderer_backends as renderers
    fixture = catalog_fixture
    tool = _image_tool(fixture)
    tool.extra_body = {"size": "1024x1024"}
    fixture["session"].commit()
    task = _task(fixture, **_selection(fixture, tool_preset_id=tool.id,
        sizes={"identity_side": {"width": 640, "height": 960}}))
    spec = deepcopy(task.runs[0].applied_spec)
    assert spec["renderer_config"]["size"] == "640x960"
    tool.size = "256x256"
    fixture["session"].commit()
    transport = Mock(return_value=Mock(json=lambda: {"data": []}))
    monkeypatch.setattr(renderers.requests, "post", transport)
    renderers.OpenAIImagesBackend(tool)._request(spec=spec, seed=7)
    assert transport.call_args.kwargs["json"]["size"] == "640x960"


def test_reference_size_preview_create_and_reload_api(catalog_fixture, monkeypatch):
    fixture = catalog_fixture
    _sized_tool(fixture)
    from backend.db.session import get_session, get_session_factory
    from backend.jobs.runner import get_job_runtime
    from backend.models.enums import JobKind, JobLane, JobStatus

    session_factory = sessionmaker(bind=fixture["session"].bind, expire_on_commit=False)
    woken = []
    runtime = get_job_runtime()
    monkeypatch.setattr(runtime, "wake_lane", woken.append)
    app = FastAPI()
    from backend.tests.job_test_helpers import isolated_resource_router
    isolated_resource_router(app)
    app.include_router(reference_api.router)
    app.dependency_overrides[get_session_factory] = lambda: session_factory
    app.dependency_overrides[get_session] = _override_session(session_factory)
    app.dependency_overrides[get_job_runtime] = lambda: runtime
    client = TestClient(app)
    project_id = fixture["project"].id
    payload = {"entity_type": "character", "character_id": fixture["character"].id,
        "tool_preset_id": fixture["tool"].id, "roles": ["identity_face", "identity_full_body"],
        "source_mode": "none", "sizes": {"identity_full_body": {"width": 640, "height": 960}}}
    preview = client.post(f"/api/references/projects/{project_id}/prompt-preview", json=payload)
    assert preview.status_code == 200
    expected = {"identity_face": {"width": 1024, "height": 1024}, "identity_full_body": {"width": 640, "height": 960}}
    assert preview.json()["sizes"] == expected
    created = client.post(f"/api/references/projects/{project_id}/generation-tasks",
        json={**payload, "prompts": preview.json()["prompts"], "candidate_count": 1})
    assert created.status_code == 202
    body = created.json()
    task, job = body["task"], body["job"]
    assert job["kind"] == JobKind.REFERENCE_GENERATION.value
    assert job["lane"] == JobLane.RENDER.value
    assert job["status"] == JobStatus.QUEUED.value
    assert job["target_id"] == task["id"]
    assert task["sizes"] == expected
    assert client.get(f"/api/references/generation-tasks/{task['id']}").json()["sizes"] == expected
    assert woken == [JobLane.RENDER]
    payload["sizes"]["identity_full_body"]["width"] = 513
    invalid = client.post(f"/api/references/projects/{project_id}/prompt-preview", json=payload)
    assert invalid.status_code == 422 and invalid.json()["detail"]["code"] == "reference.size_invalid"


def _image_tool(fixture, *, requires_canvas=False, capacity=3):
    tool = fixture["openai_tool"]
    tool.capabilities = {"features": ["txt2img", "img2img"],
        "reference_images": {"max_images": capacity, "label_format": "picture_N",
            "transport": "json_data_url", "edit_endpoint_path": "images/edits",
            "requires_canvas": requires_canvas}}
    fixture["session"].commit()
    return tool


@pytest.mark.parametrize("roles", [(VisualAssetRole.IDENTITY_BACK,),
    (VisualAssetRole.IDENTITY_FACE, VisualAssetRole.IDENTITY_SIDE), CHARACTER_ROLES])
def test_selected_roles_determine_candidate_runs_without_style(catalog_fixture, roles):
    fixture = catalog_fixture
    task = _task(fixture, **_selection(fixture, roles))
    assert len(task.runs) == len(roles) * 2
    assert selected_task_roles(task) == roles
    response = reference_task_response(task)
    assert response.selected_roles == list(roles)
    assert response.subject_name == fixture["character"].name
    assert response.progress["total"] == len(roles) * 2
    assert all("Ink Graphic Novel" not in run.positive_prompt for run in task.runs)
    for run in task.runs:
        if run.role in {VisualAssetRole.IDENTITY_SIDE, VisualAssetRole.IDENTITY_BACK}:
            assert "front-facing" not in run.positive_prompt


def test_new_api_rejects_style_and_wrong_category_roles(catalog_fixture):
    fixture = catalog_fixture
    values = _selection(fixture)
    values.pop("project_id")
    with pytest.raises(ValidationError):
        CreateReferenceTaskRequest(**values, prompts={}, style_profile_id=99)
    with pytest.raises(AppError) as exc:
        asyncio.run(
            fixture["service"].preview_reference_prompts(**_selection(fixture, (VisualAssetRole.SCENE_MASTER,)))
        )
    assert exc.value.code == "reference.roles_invalid"


def test_automatic_face_falls_back_for_text_tool_and_freezes_actual_images(catalog_fixture):
    fixture = catalog_fixture
    face = _face(fixture)
    selection = _selection(fixture)
    selection["output_language"] = ResolvedOutputLanguage.ENGLISH
    preview = asyncio.run(fixture["service"].preview_reference_prompts(**selection))
    assert preview["sources"] == []
    assert preview["warnings"] == ["reference.auto.text_only_tool"]
    text_task = _task(fixture, **selection)
    assert text_task.source_asset_ids == []
    assert text_task.runs[0].applied_spec["reference_plan"]["warnings"] == preview["warnings"]
    tool = _image_tool(fixture)
    selection["tool_preset_id"] = tool.id
    task = _task(fixture, **selection)
    assert task.source_asset_ids == [face.id]
    spec = task.runs[0].applied_spec
    assert spec["reference_inputs"]["items"][0]["asset_id"] == face.id
    assert spec["reference_inputs"]["items"][0]["label"] == "<Picture 1>"
    assert spec["reference_inputs"]["items"][0]["object_id"] == face.object_id
    assert spec["reference_inputs"]["items"][0]["object_key"] == face.stored_object.key
    assert spec["reference_inputs"]["items"][0]["owner"]["key"] == "hero"
    assert spec["reference_inputs"]["items"][0]["purpose"] == "identity"
    assert fixture["character"].appearance not in spec["prompt"]["positive"]
    assert "<Picture 1>" in spec["prompt"]["positive"]
    assert "<image1>" not in spec["prompt"]["positive"]
    assert "\n" in spec["prompt"]["positive"]  # 用户正文和 Hybrid 顺序保留换行。
    assert task.runs[0].positive_prompt == spec["prompt"]["positive"]


def test_automatic_mode_attaches_both_face_and_side_for_body_views(catalog_fixture):
    """AUTO 模式生成全身/背面时，自动组合已确认的正脸与侧面图并排除自身视角。"""
    fixture = catalog_fixture
    face = _face(fixture)
    side = fixture["assets"].upload_asset(
        project_id=fixture["project"].id,
        entity_type=VisualEntityType.CHARACTER,
        character_id=fixture["character"].id,
        role=VisualAssetRole.IDENTITY_SIDE,
        content=_png_bytes((22, 88, 144)),
        approve=True,
    )
    tool = _image_tool(fixture, capacity=4)
    task = _task(
        fixture,
        **_selection(
            fixture,
            (VisualAssetRole.IDENTITY_SIDE, VisualAssetRole.IDENTITY_FULL_BODY, VisualAssetRole.IDENTITY_BACK),
            tool_preset_id=tool.id,
        ),
    )
    by_role = {run.role: [item["asset_id"] for item in run.applied_spec["reference_inputs"]["items"]] for run in task.runs}
    assert by_role[VisualAssetRole.IDENTITY_SIDE] == [face.id]
    assert by_role[VisualAssetRole.IDENTITY_FULL_BODY] == [face.id, side.id]
    assert by_role[VisualAssetRole.IDENTITY_BACK] == [face.id, side.id]


def test_face_role_does_not_implicitly_copy_face_and_none_means_text_only(catalog_fixture):
    fixture = catalog_fixture
    face = _face(fixture)
    tool = _image_tool(fixture)
    task = _task(fixture, **_selection(fixture,
        (VisualAssetRole.IDENTITY_FACE, VisualAssetRole.IDENTITY_BACK), tool_preset_id=tool.id))
    for run in task.runs:
        inputs = run.applied_spec["reference_inputs"]["items"]
        assert [item["asset_id"] for item in inputs] == ([] if run.role == VisualAssetRole.IDENTITY_FACE else [face.id])
    task = _task(fixture, **_selection(fixture, tool_preset_id=tool.id, source_mode=ReferenceSourceMode.NONE))
    assert task.source_asset_ids == []


def test_manual_inputs_reject_unapproved_foreign_and_unsupported_tool(catalog_fixture):
    fixture = catalog_fixture
    draft = _face(fixture, approve=False)
    selection = _selection(fixture, source_mode=ReferenceSourceMode.MANUAL, source_asset_ids=[draft.id])
    with pytest.raises(AppError) as exc:
        _task(fixture, **selection)
    assert exc.value.code == "reference.sources_invalid"
    face = _face(fixture)
    selection["source_asset_ids"] = [face.id]
    with pytest.raises(AppError) as exc:
        _task(fixture, **selection)
    assert exc.value.code == "reference.tool_capability_missing"
    other = ComicProject(title="Other")
    fixture["session"].add(other)
    fixture["session"].commit()
    selection["project_id"] = other.id
    with pytest.raises(AppError) as exc:
        fixture["service"]._source_assets(project_id=other.id, entity_type=VisualEntityType.CHARACTER,
            character_id=None, roles=selection["roles"], source_mode=ReferenceSourceMode.MANUAL, source_asset_ids=[face.id])
    assert exc.value.code == "reference.sources_invalid"


def test_canvas_must_be_explicit_and_all_inputs_must_fit(catalog_fixture):
    fixture = catalog_fixture
    face = _face(fixture)
    tool = _image_tool(fixture, requires_canvas=True, capacity=1)
    selection = _selection(fixture, tool_preset_id=tool.id)
    with pytest.raises(AppError) as exc:
        _task(fixture, **selection)
    assert exc.value.code == "reference.input.canvas_required"
    task = _task(fixture, **{**selection, "canvas_asset_id": face.id})
    items = task.runs[0].applied_spec["reference_inputs"]["items"]
    assert len(items) == 1 and items[0]["purpose"] == "canvas"
    second = fixture["assets"].upload_asset(project_id=fixture["project"].id,
        entity_type=VisualEntityType.CHARACTER, character_id=fixture["character"].id,
        role=VisualAssetRole.IDENTITY_FULL_BODY, content=_png_bytes((1, 2, 3)), approve=True)
    with pytest.raises(AppError) as exc:
        _task(fixture, **{**selection, "canvas_asset_id": second.id})
    assert exc.value.code == "reference.input.capacity_exceeded"


def test_project_scenes_and_props_are_project_scoped_with_unique_keys(catalog_fixture):
    fixture = catalog_fixture
    session = fixture["session"]
    project = fixture["project"]
    scene = fixture["assets"].create_scene(
        project_id=project.id,
        scene_key="station",
        name="Old station",
        environment_details="round clock",
    )
    assert [item.scene_key for item in fixture["assets"].list_scenes(project_id=project.id)] == ["station"]
    with pytest.raises(AppError) as exc:
        fixture["assets"].create_scene(
            project_id=project.id,
            scene_key=scene.scene_key,
            name="Duplicate",
        )
    assert exc.value.code == "visual.scene_key_exists"
    other = ComicProject(title="Other")
    session.add(other)
    session.commit()
    foreign_scene = fixture["assets"].create_scene(
        project_id=other.id, name="Foreign", environment_details="marble floor"
    )
    with pytest.raises(AppError) as exc:
        asyncio.run(
            fixture["service"].preview_reference_prompts(
                **_selection(
                    fixture,
                    (VisualAssetRole.SCENE_MASTER,),
                    entity_type=VisualEntityType.SCENE,
                    scene_id=foreign_scene.id,
                )
            )
        )
    assert exc.value.code == "reference.owner_invalid"


@pytest.mark.parametrize(
    "category,role",
    [
        (VisualEntityType.SCENE, VisualAssetRole.SCENE_MASTER),
        (VisualEntityType.PROP, VisualAssetRole.PROP_REFERENCE),
    ],
)
def test_scene_and_prop_upload_and_generation_preserve_strong_owner_fk(
    catalog_fixture, category, role, monkeypatch
):
    fixture = catalog_fixture
    if category == VisualEntityType.SCENE:
        owner = fixture["assets"].create_scene(
            project_id=fixture["project"].id,
            name="Round clock hall",
            environment_details="bronze case",
        )
        fk = {"scene_id": owner.id}
    else:
        owner = fixture["assets"].create_prop(
            project_id=fixture["project"].id,
            name="Round clock",
            description="bronze case",
        )
        fk = {"prop_id": owner.id}

    uploaded = fixture["assets"].upload_asset(
        project_id=fixture["project"].id,
        entity_type=category,
        **fk,
        role=role,
        content=_png_bytes(),
        approve=True,
    )
    if category == VisualEntityType.SCENE:
        assert uploaded.scene_id == owner.id and uploaded.character_id is None and uploaded.prop_id is None
    else:
        assert uploaded.prop_id == owner.id and uploaded.character_id is None and uploaded.scene_id is None

    selection = _selection(fixture, (role,), entity_type=category, **fk)
    task = _task(fixture, **selection)
    assert task.character_id is None
    if category == VisualEntityType.SCENE:
        assert task.scene_id == owner.id and task.prop_id is None
    else:
        assert task.prop_id == owner.id and task.scene_id is None
    assert "bronze case" in task.runs[0].positive_prompt
    assert task.runs[0].negative_prompt == ""

    renderer = FakeRenderer(fail_wait_calls={2})
    monkeypatch.setattr(runtime_module, "backend_for_preset", lambda *args, **kwargs: renderer)
    result = asyncio.run(fixture["service"].run_task(task.id))
    assert result.status == GenerationTaskStatus.FAILED
    image = next(run.images[0] for run in result.runs if run.status == GenerationRunStatus.SUCCEEDED)
    approved = fixture["service"].approve_image(image.id)
    if category == VisualEntityType.SCENE:
        assert approved.scene_id == owner.id and approved.character_id is None
    else:
        assert approved.prop_id == owner.id and approved.character_id is None
    assert approved.status == ApprovalStatus.APPROVED
    assert fixture["service"].approve_image(image.id).id == approved.id
    assert result.approved_candidate_index is None


def test_scene_reference_uses_only_fixed_scene_fields_and_rejects_mismatched_fks(catalog_fixture):
    """固定场景参考图只消费 ProjectScene 固定字段，拒绝混入其他实体外键。"""
    fixture = catalog_fixture
    scene = fixture["assets"].create_scene(
        project_id=fixture["project"].id,
        name="Storage room",
        environment_details="brick walls, steel shelving, wooden door",
        landmarks=["steel shelving"],
    )
    selection = _selection(
        fixture,
        (VisualAssetRole.SCENE_MASTER,),
        entity_type=VisualEntityType.SCENE,
        scene_id=scene.id,
    )
    preview = asyncio.run(fixture["service"].preview_reference_prompts(**selection))
    positive = preview["prompts"]["scene_master"]
    assert "brick walls" in positive and "steel shelving" in positive

    generated = _task(fixture, **selection)
    assert generated.character_id is None and generated.scene_id == scene.id and generated.prop_id is None
    with pytest.raises(AppError, match="reference.owner_invalid"):
        asyncio.run(
            fixture["service"].preview_reference_prompts(
                **{**selection, "character_id": fixture["character"].id}
            )
        )
    with pytest.raises(AppError, match="reference.owner_invalid"):
        fixture["assets"].upload_asset(
            project_id=fixture["project"].id,
            entity_type=VisualEntityType.SCENE,
            character_id=fixture["character"].id,
            scene_id=scene.id,
            role=VisualAssetRole.SCENE_MASTER,
            content=_png_bytes(),
        )


def test_props_reject_mismatched_owner_fks(catalog_fixture):
    fixture = catalog_fixture
    prop = fixture["assets"].create_prop(
        project_id=fixture["project"].id, name="Compass", description="silver compass"
    )
    selection = _selection(
        fixture,
        (VisualAssetRole.PROP_REFERENCE,),
        entity_type=VisualEntityType.PROP,
        character_id=fixture["character"].id,
        prop_id=prop.id,
    )
    with pytest.raises(AppError) as exc:
        asyncio.run(fixture["service"].preview_reference_prompts(**selection))
    assert exc.value.code == "reference.owner_invalid"
    with pytest.raises(AppError) as exc:
        fixture["assets"].upload_asset(
            project_id=fixture["project"].id,
            entity_type=VisualEntityType.PROP,
            character_id=fixture["character"].id,
            prop_id=prop.id,
            role=VisualAssetRole.PROP_REFERENCE,
            content=_png_bytes(),
        )
    assert exc.value.code == "reference.owner_invalid"


def test_resume_uses_frozen_face_tool_seed_and_only_missing_run(catalog_fixture, monkeypatch):
    fixture = catalog_fixture
    face = _face(fixture)
    tool = _image_tool(fixture)
    task = _task(fixture, **_selection(fixture, tool_preset_id=tool.id))
    snapshots = {run.id: deepcopy(run.applied_spec) for run in task.runs}
    seeds = {run.id: run.seed for run in task.runs}
    def pause(wait_call):
        if wait_call == 1:
            fixture["service"].suspend_task(task.id)
    first = FakeRenderer(on_wait=pause)
    monkeypatch.setattr(runtime_module, "backend_for_preset", lambda *args, **kwargs: first)
    assert asyncio.run(fixture["service"].run_task(task.id)).status == GenerationTaskStatus.SUSPENDED
    _face(fixture)
    tool.model = "changed-model"
    tool.capabilities = {"features": ["txt2img"]}
    tool.provider = ImageGenerationProvider.COMFYUI
    tool.workflow = {}
    fixture["session"].commit()
    fixture["service"].prepare_continue(task.id)
    second = FakeRenderer()
    recovered_tool = []
    def backend(preset, **kwargs):
        recovered_tool.append(preset)
        return second
    monkeypatch.setattr(runtime_module, "backend_for_preset", backend)
    assert asyncio.run(fixture["service"].run_task(task.id)).status == GenerationTaskStatus.SUCCEEDED
    assert len(second.submissions) == 1
    spec, seed = second.submissions[0]
    missing = task.runs[1]
    assert seed == seeds[missing.id]
    assert spec["reference_inputs"] == snapshots[missing.id]["reference_inputs"]
    assert spec["renderer_config"] == snapshots[missing.id]["renderer_config"]
    assert spec["reference_inputs"]["items"][0]["asset_id"] == face.id
    assert recovered_tool[0].model == "fake-image-model"
    assert recovered_tool[0].provider == ImageGenerationProvider.OPENAI_IMAGES_COMPATIBLE
    assert spec["render"]["seed"] == seed


def test_selected_outfit_and_promotion_validate_same_character_owner(catalog_fixture):
    fixture = catalog_fixture
    outfit = OutfitVariant(project_id=fixture["project"].id, character_id=fixture["character"].id,
        key="coat", version=1, name="Red coat", garment_components=["red coat"], status=ApprovalStatus.APPROVED)
    fixture["session"].add(outfit)
    fixture["session"].commit()
    selection = _selection(fixture, outfit_variant_id=outfit.id)
    assert "red coat" in asyncio.run(fixture["service"].preview_reference_prompts(**selection))["prompts"]["identity_side"]
    selection["character_id"] = fixture["unused_character"].id
    with pytest.raises(AppError) as exc:
        asyncio.run(fixture["service"].preview_reference_prompts(**selection))
    assert exc.value.code == "reference.outfit_invalid"
    script = ComicScript(project_id=fixture["project"].id, title="S1", total_pages=1, plan_status=ScriptPlanStatus.CONFIRMED)
    section = ScriptSection(script=script, section_no=1, page_start=1, page_end=1)
    page = ComicPage(project_id=fixture["project"].id, script=script, section=section, page_no=1)
    ingested = ImageIngestService(fixture["session"], get_object_store()).ingest(_png_bytes())
    image = ComicImage(
        page=page,
        object_id=ingested.stored_object.id,
        sha256=ingested.sha256,
        width=ingested.width,
        height=ingested.height,
    )
    fixture["session"].add_all([script, section, page, image])
    fixture["session"].commit()
    prop = fixture["assets"].create_prop(project_id=fixture["project"].id, name="Compass")
    asset = fixture["assets"].promote_image(image_id=image.id, entity_type=VisualEntityType.PROP,
        prop_id=prop.id, role=VisualAssetRole.PROP_REFERENCE, approve=True)
    assert asset.prop_id == prop.id and asset.source_image_id == image.id


def test_api_catalog_history_and_old_route_share_task_ids(catalog_fixture, monkeypatch):
    fixture = catalog_fixture
    from backend.db.session import get_session, get_session_factory
    from backend.jobs.runner import get_job_runtime
    from backend.models.enums import JobLane

    session_factory = sessionmaker(bind=fixture["session"].bind, future=True)
    woken = []
    runtime = get_job_runtime()
    monkeypatch.setattr(runtime, "wake_lane", woken.append)
    app = FastAPI()
    from backend.tests.job_test_helpers import isolated_resource_router
    isolated_resource_router(app)
    app.include_router(reference_api.router)
    app.dependency_overrides[get_session_factory] = lambda: session_factory
    app.dependency_overrides[get_session] = _override_session(session_factory)
    app.dependency_overrides[get_job_runtime] = lambda: runtime
    client = TestClient(app)
    catalog = client.get("/api/references/catalog").json()
    assert [item["entity_type"] for item in catalog["categories"]] == ["character", "scene", "prop"]
    assert catalog["categories"][0]["roles"][0]["label_key"] == "visualSettings.roleLabels.identity_face"
    assert [item["role"] for item in catalog["categories"][0]["roles"]] == ["identity_face", "identity_full_body", "identity_side", "identity_back"]
    rejected = client.post(f"/api/references/projects/{fixture['project'].id}/prompt-preview",
        json={"entity_type": "character", "character_id": fixture["character"].id,
              "tool_preset_id": fixture["tool"].id, "roles": ["identity_half_body"]})
    assert rejected.status_code == 422
    assert woken == []
    payload = {key: value for key, value in _selection(fixture).items() if key != "project_id"}
    preview = client.post(f"/api/references/projects/{fixture['project'].id}/prompt-preview", json=payload)
    assert preview.status_code == 200
    response = client.post(f"/api/references/projects/{fixture['project'].id}/generation-tasks",
        json={**payload, "prompts": preview.json()["prompts"], "candidate_count": 1})
    assert response.status_code == 202
    body = response.json()
    task, job = body["task"], body["job"]
    assert job["target_id"] == task["id"]
    assert woken == [JobLane.RENDER]
    fetched = client.get(f"/api/references/generation-tasks/{task['id']}")
    assert fetched.status_code == 200 and fetched.json()["selected_roles"] == ["identity_side"]
    history = client.get(f"/api/references/projects/{fixture['project'].id}/generation-tasks").json()["items"]
    assert [item["id"] for item in history] == [task["id"]]



def _batch_items(fixture):
    """混合三个类别，保持每个对象的参考用途和原图归属独立。"""
    result = []
    for kind, roles in [(VisualEntityType.CHARACTER, [VisualAssetRole.IDENTITY_FACE, VisualAssetRole.IDENTITY_BACK]),
                        (VisualEntityType.SCENE, [VisualAssetRole.SCENE_MASTER]),
                        (VisualEntityType.PROP, [VisualAssetRole.PROP_REFERENCE])]:
        if kind == VisualEntityType.CHARACTER:
            selection = _selection(fixture, roles=roles, source_mode=ReferenceSourceMode.NONE)
        elif kind == VisualEntityType.SCENE:
            scene = fixture["assets"].create_scene(
                project_id=fixture["project"].id,
                name="scene",
                environment_details="blue",
            )
            selection = {"project_id": fixture["project"].id, "entity_type": kind, "scene_id": scene.id,
                "tool_preset_id": fixture["tool"].id, "roles": roles, "source_mode": ReferenceSourceMode.NONE}
        else:
            prop = fixture["assets"].create_prop(
                project_id=fixture["project"].id,
                name="prop",
                description="blue",
            )
            selection = {"project_id": fixture["project"].id, "entity_type": kind, "prop_id": prop.id,
                "tool_preset_id": fixture["tool"].id, "roles": roles, "source_mode": ReferenceSourceMode.NONE}
        preview = asyncio.run(fixture["service"].preview_reference_prompts(**selection))
        result.append({key: value for key, value in {**selection, "candidate_count": 2, "prompts": preview["prompts"]}.items() if key != "project_id"})
    return result


def test_reference_batch_creates_independent_pending_tasks_with_frozen_inputs(catalog_fixture):
    fixture = catalog_fixture
    items = _batch_items(fixture)
    tasks = fixture["service"].create_reference_tasks(project_id=fixture["project"].id, items=items)
    assert [task.entity_type for task in tasks] == [VisualEntityType.CHARACTER, VisualEntityType.SCENE, VisualEntityType.PROP]
    assert [len(task.runs) for task in tasks] == [4, 2, 2]
    assert all(task.status == GenerationTaskStatus.PENDING for task in tasks)
    for task in tasks:
        assert task.subject_snapshot["name"]
        assert all(run.applied_spec["reference_target"]["category"] == task.entity_type.value for run in task.runs)
    assert len({task.id for task in tasks}) == 3


def _outfit_batch_items(fixture):
    """同人物的两个合成造型和一组共用脸图，所有模型输出均使用测试替身。"""
    outfits = [OutfitVariant(project_id=fixture["project"].id, character_id=fixture["character"].id,
        key=f"look-{index}", version=1, name=f"Look {index}",
        garment_components=[clothing], status=ApprovalStatus.APPROVED)
        for index, clothing in enumerate(("red coat", "green raincoat"))]
    fixture["session"].add_all(outfits); fixture["session"].commit()
    selections = [_selection(fixture, roles=[VisualAssetRole.IDENTITY_FACE], source_mode=ReferenceSourceMode.NONE),
        *[_selection(fixture, roles=[VisualAssetRole.IDENTITY_FULL_BODY, VisualAssetRole.IDENTITY_SIDE],
            outfit_variant_id=outfit.id, source_mode=ReferenceSourceMode.NONE) for outfit in outfits]]
    result = []
    for selection in selections:
        preview = asyncio.run(fixture["service"].preview_reference_prompts(**selection))
        result.append({key: value for key, value in {**selection, "candidate_count": 2,
            "prompts": preview["prompts"]}.items() if key != "project_id"})
    return outfits, result


def test_multi_outfit_batch_freezes_correct_prompts_and_approves_each_scope_independently(catalog_fixture, monkeypatch):
    fixture = catalog_fixture
    outfits, items = _outfit_batch_items(fixture)
    tasks = fixture["service"].create_reference_tasks(project_id=fixture["project"].id, items=items)
    assert [task.outfit_variant_id for task in tasks] == [None, outfits[0].id, outfits[1].id]
    assert [len(task.runs) for task in tasks] == [2, 4, 4]
    assert "red coat" in tasks[1].runs[0].positive_prompt
    assert "green raincoat" in tasks[2].runs[0].positive_prompt
    frozen = [deepcopy(task.runs[0].applied_spec) for task in tasks]
    outfits[0].garment_components = ["white shirt"]
    fixture["session"].commit()
    renderer = FakeRenderer()
    monkeypatch.setattr(runtime_module, "backend_for_preset", lambda *args, **kwargs: renderer)
    approved = []
    for task in tasks:
        result = asyncio.run(fixture["service"].run_task(task.id))
        assert result.status == GenerationTaskStatus.SUCCEEDED
        assert result.runs[0].applied_spec == frozen[tasks.index(task)]
        approved.append(fixture["service"].approve_image(result.runs[0].images[0].id))
    assert all(asset.status == ApprovalStatus.APPROVED for asset in approved)
    assert [asset.outfit_variant_id for asset in approved] == [None, outfits[0].id, outfits[1].id]
    assert "red coat" in renderer.submissions[2][0]["prompt"]["positive"]
    replacement = fixture["service"].approve_image(tasks[1].runs[2].images[0].id)
    assert approved[1].status == ApprovalStatus.DRAFT
    assert approved[0].status == ApprovalStatus.APPROVED and approved[2].status == ApprovalStatus.APPROVED
    assert replacement.outfit_variant_id == outfits[0].id


@pytest.mark.parametrize("duplicate_face", [False, True])
def test_multi_outfit_batch_rejects_overlapping_body_purposes_and_shared_faces(catalog_fixture, duplicate_face):
    fixture = catalog_fixture
    outfits, items = _outfit_batch_items(fixture)
    duplicate = dict(items[0] if duplicate_face else items[1])
    if duplicate_face:
        duplicate["outfit_variant_id"] = outfits[1].id
    with pytest.raises(AppError, match="reference.batch_duplicate"):
        fixture["service"].create_reference_tasks(project_id=fixture["project"].id,
            items=[items[0], items[1], items[2], duplicate])
    assert fixture["service"].list_project_tasks(fixture["project"].id) == []


def test_multi_outfit_batch_wrong_owner_rolls_back_every_task(catalog_fixture):
    fixture = catalog_fixture
    _, items = _outfit_batch_items(fixture)
    items[2]["character_id"] = fixture["unused_character"].id
    with pytest.raises(AppError, match="reference.outfit_invalid"):
        fixture["service"].create_reference_tasks(project_id=fixture["project"].id, items=items)
    assert fixture["service"].list_project_tasks(fixture["project"].id) == []


def test_reference_batch_rolls_back_earlier_tasks_when_later_input_is_invalid(catalog_fixture):
    from sqlalchemy import func, select
    from backend.models.comic import ReferenceGenerationTask, ReferenceGenerationRun
    fixture = catalog_fixture
    items = _batch_items(fixture)
    items[-1]["prompts"]["prop_reference"] = ""
    with pytest.raises(AppError, match="reference.prompts_invalid"):
        fixture["service"].create_reference_tasks(project_id=fixture["project"].id, items=items)
    assert fixture["session"].scalar(select(func.count()).select_from(ReferenceGenerationTask)) == 0
    assert fixture["session"].scalar(select(func.count()).select_from(ReferenceGenerationRun)) == 0


def test_reference_batch_api_queues_after_commit_and_rejects_duplicate_subjects(catalog_fixture, monkeypatch):
    from backend.api.schemas.references import CreateReferenceBatchRequest
    from sqlalchemy import func, select
    from backend.jobs.models import BackgroundJob
    from backend.jobs.runner import get_job_runtime
    from backend.models.comic import ReferenceGenerationTask
    from backend.models.enums import JobLane, JobStatus

    fixture = catalog_fixture
    items = _batch_items(fixture)
    payload = CreateReferenceBatchRequest(items=items).model_dump(mode="json")
    from backend.db.session import get_session, get_session_factory
    factory = sessionmaker(bind=fixture["session"].bind, expire_on_commit=False)
    woken = []
    runtime = get_job_runtime()

    def wake(lane):
        with factory() as db:
            jobs = list(db.scalars(select(BackgroundJob).order_by(BackgroundJob.id)))
            assert len(jobs) == 3
            for job in jobs:
                assert db.get(ReferenceGenerationTask, job.target_id) is not None
        woken.append(lane)

    monkeypatch.setattr(runtime, "wake_lane", wake)
    app = FastAPI()
    from backend.tests.job_test_helpers import isolated_resource_router
    isolated_resource_router(app); app.include_router(reference_api.router)
    app.dependency_overrides[get_session_factory] = lambda: factory
    app.dependency_overrides[get_session] = _override_session(factory)
    app.dependency_overrides[get_job_runtime] = lambda: runtime
    with TestClient(app) as client:
        url = f"/api/references/projects/{fixture['project'].id}/generation-tasks/batch"
        duplicate = client.post(url, json={"items": [payload["items"][0], payload["items"][0]]})
        assert duplicate.status_code == 422
        assert duplicate.json()["detail"]["code"] == "reference.batch_duplicate"
        assert woken == []
        assert client.post(url, json={"items": []}).status_code == 422
        bad = {"items": [payload["items"][0], {**payload["items"][1], "scene_id": 99999}]}
        assert client.post(url, json=bad).status_code == 422
        assert woken == []
        assert fixture["session"].scalar(select(func.count()).select_from(ReferenceGenerationTask)) == 0
        assert fixture["session"].scalar(select(func.count()).select_from(BackgroundJob)) == 0
        response = client.post(url, json=payload)
        assert response.status_code == 202, response.text
        entries = response.json()["items"]
        assert len(entries) == 3
        assert all(entry["job"]["status"] == JobStatus.QUEUED.value for entry in entries)
        assert all(entry["job"]["target_id"] == entry["task"]["id"] for entry in entries)
        assert woken == [JobLane.RENDER]
