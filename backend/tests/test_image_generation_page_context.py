"""漫画出图页面只读脚本与参考图上下文接口回归测试。"""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from backend.api.image_generation import router as image_generation_router
from backend.config import sqlite_url_for_path
from backend.db.base import Base
from backend.db.engine import create_db_engine
from backend.db.session import create_session_factory, get_session
from backend.models.comic import (
    ComicImage,
    ComicPage,
    ComicProject,
    ComicScript,
    GenerationRun,
    GenerationTask,
    ImageGenerationToolPreset,
    ImageSpec,
    PageShotPlan,
    ProjectScene,
    ScriptSection,
)
from backend.models.enums import (
    ApprovalStatus,
    ComicPageStatus,
    GenerationRunStatus,
    GenerationTaskKind,
    GenerationTaskStatus,
    ImageGenerationProvider,
    ImagePromptType,
    ImageSpecSource,
    ResolvedOutputLanguage,
    ScriptPlanStatus,
    ScriptSectionWritingStatus,
    SeedStrategy,
    VisualAssetRole,
)
from backend.storage import LocalObjectStore, object_url
from backend.storage.ingest import ImageIngestService
from backend.tests.test_reference_batch_snapshot import _png


def _build_client(session: Session) -> TestClient:
    app = FastAPI()
    from backend.tests.job_test_helpers import isolated_resource_router
    isolated_resource_router(app)
    app.include_router(image_generation_router)

    def _override_session():
        yield session

    app.dependency_overrides[get_session] = _override_session
    return TestClient(app)


def _seed_two_pages(tmp_path: Path):
    engine = create_db_engine(sqlite_url_for_path(tmp_path / "context.sqlite3"))
    Base.metadata.create_all(engine)
    session_factory = create_session_factory(engine)
    session = session_factory()
    store = LocalObjectStore(tmp_path / "objects")
    ingest = ImageIngestService(session, store)

    ref_face = ingest.ingest(_png((30, 80, 140))).stored_object
    ref_scene = ingest.ingest(_png((120, 90, 40))).stored_object
    ref_plan_only = ingest.ingest(_png((50, 140, 90))).stored_object
    comic_obj = ingest.ingest(_png((180, 120, 60))).stored_object

    project = ComicProject(title="雾港故事")
    session.add(project)
    session.flush()

    script = ComicScript(
        project_id=project.id,
        title="雾港第一话",
        plan_status=ScriptPlanStatus.CONFIRMED,
        total_pages=2,
    )
    session.add(script)
    session.flush()

    section = ScriptSection(
        script_id=script.id,
        section_no=1,
        page_start=1,
        page_end=2,
        title="第一章",
        description="维修店开端",
        writing_status=ScriptSectionWritingStatus.COMPLETED,
    )
    scene = ProjectScene(
        project_id=project.id,
        scene_key="harbor",
        name="雾港维修店",
        location_type="室内",
        environment_details="木制工作台与圆窗",
        color_palette="暖橙、灰蓝",
        status=ApprovalStatus.APPROVED,
    )
    session.add_all([section, scene])
    session.flush()
    section.scenes.append(scene)

    page1 = ComicPage(
        project_id=project.id,
        script_id=script.id,
        section_id=section.id,
        planned_scene_id=scene.id,
        scene_id=scene.id,
        page_no=1,
        visual_description="第 1 页：林夏俯身检查发出声响的旧机器",
        composition="中近景，侧耳贴近机箱倾听",
        dialogue="这声音是谁留下的？",
        status=ComicPageStatus.SPEC_READY,
    )
    page2 = ComicPage(
        project_id=project.id,
        script_id=script.id,
        section_id=section.id,
        planned_scene_id=scene.id,
        scene_id=scene.id,
        page_no=2,
        visual_description="第 2 页：林夏举起黄铜齿轮对着圆窗端详",
        composition="特写，双手捏住齿轮边缘借着晨光查看刻度",
        dialogue="刻度里刻着父亲的缩写。",
        status=ComicPageStatus.SPEC_READY,
    )
    session.add_all([page1, page2])
    session.flush()

    preset = ImageGenerationToolPreset(
        name="测试工具",
        provider=ImageGenerationProvider.COMFYUI,
        prompt_type=ImagePromptType.NATURAL_LANGUAGE,
        is_default=True,
    )
    session.add(preset)
    session.flush()

    shot1 = PageShotPlan(page_id=page1.id, context={}, context_hash="ctx-1", plan={}, plan_hash="plan-1")
    shot2 = PageShotPlan(page_id=page2.id, context={}, context_hash="ctx-2", plan={}, plan_hash="plan-2")
    session.add_all([shot1, shot2])
    session.flush()

    # 第 1 页：spec 计划含 ref_plan_only，但实际 GenerationRun.resolved_assets 传入 ref_face + ref_scene
    spec1 = ImageSpec(
        page_id=page1.id,
        shot_plan_id=shot1.id,
        context_hash="ctx-1",
        prompt_type=ImagePromptType.NATURAL_LANGUAGE,
        spec={
            "reference_plan": {
                "schema_version": 1,
                "items": [
                    {
                        "asset_id": 99,
                        "object_id": ref_plan_only.id,
                        "local_path": "C:/secret/plan-only.png",
                        "owner": {"category": "prop", "key": "key", "name": "计划道具"},
                        "role": VisualAssetRole.PROP_REFERENCE.value,
                        "order": 1,
                    }
                ],
            }
        },
        positive_prompt="Lin Xia checks the brass machine.",
        required_capabilities=["txt2img"],
        warnings=[],
        source_hash="src-1",
        spec_hash="spec-1",
        compiler_key="test",
    )
    # 第 2 页：尚无 GenerationRun，应回退到 spec.spec["reference_plan"]，且过滤掉仅有 local_path 的脏条目
    spec2 = ImageSpec(
        page_id=page2.id,
        shot_plan_id=shot2.id,
        context_hash="ctx-2",
        prompt_type=ImagePromptType.NATURAL_LANGUAGE,
        spec={
            "reference_plan": {
                "schema_version": 1,
                "items": [
                    {
                        "asset_id": 101,
                        "object_id": ref_plan_only.id,
                        "local_path": "/private/secret/never-expose.png",
                        "owner": {"category": "prop", "key": "gear", "name": "黄铜齿轮"},
                        "role": VisualAssetRole.PROP_REFERENCE.value,
                        "order": 1,
                    },
                    {
                        "asset_id": 102,
                        "local_path": "/private/secret/local-only.png",
                        "owner": {"category": "scene", "key": "secret", "name": "仅本地路径"},
                        "role": VisualAssetRole.SCENE_MASTER.value,
                        "order": 2,
                    },
                ],
            }
        },
        positive_prompt="Lin Xia inspects the gear by the window.",
        required_capabilities=["txt2img"],
        warnings=[],
        source_hash="src-2",
        spec_hash="spec-2",
        compiler_key="test",
    )
    session.add_all([spec1, spec2])
    session.flush()

    batch = GenerationTask(
        project_id=project.id,
        script_id=script.id,
        tool_preset_id=preset.id,
        task_kind=GenerationTaskKind.BATCH,
        seed_strategy=SeedStrategy.PER_PAGE,
        candidate_count=1,
        status=GenerationTaskStatus.SUCCEEDED,
        batch_size=1,
    )
    session.add(batch)
    session.flush()

    run1 = GenerationRun(
        generation_task_id=batch.id,
        batch_task_id=batch.id,
        page_id=page1.id,
        image_spec_id=spec1.id,
        tool_preset_id=preset.id,
        provider=ImageGenerationProvider.COMFYUI,
        prompt_type=ImagePromptType.NATURAL_LANGUAGE,
        candidate_index=1,
        seed=42,
        seed_strategy=SeedStrategy.PER_PAGE,
        status=GenerationRunStatus.SUCCEEDED,
        bindings={},
        resolved_assets=[
            {
                "asset_id": 1,
                "object_id": ref_face.id,
                "local_path": "C:/Users/private/face.png",
                "owner": {"category": "character", "id": 11, "key": "hero", "name": "林夏"},
                "role": VisualAssetRole.IDENTITY_FACE.value,
                "order": 1,
                "label": "<image1>",
            },
            {
                "asset_id": 2,
                "object_id": ref_scene.id,
                "local_path": "/var/private/scene.png",
                "owner": {"category": "scene", "id": 51, "key": "harbor", "name": "雾港维修店"},
                "role": VisualAssetRole.SCENE_MASTER.value,
                "order": 2,
                "label": "<image2>",
            },
        ],
        degradations=[],
        applied_spec={},
    )
    session.add(run1)
    session.flush()

    image1 = ComicImage(
        page_id=page1.id,
        generation_run_id=run1.id,
        artifact_index=1,
        object_id=comic_obj.id,
        seed=42,
        workflow_name=preset.name,
        prompt=spec1.positive_prompt,
        negative_prompt="",
        sha256="abc",
        width=1,
        height=1,
        is_selected=False,
    )
    session.add(image1)
    session.commit()

    return {
        "engine": engine,
        "session": session,
        "script": script,
        "page1": page1,
        "page2": page2,
        "image1": image1,
        "ref_face": ref_face,
        "ref_scene": ref_scene,
        "ref_plan_only": ref_plan_only,
    }


def test_list_generation_pages_exposes_script_context_and_prioritizes_resolved_assets(tmp_path: Path):
    ctx = _seed_two_pages(tmp_path)
    try:
        client = _build_client(ctx["session"])
        resp = client.get(f"/api/image-generation/scripts/{ctx['script'].id}/pages")
        assert resp.status_code == 200
        raw_text = resp.text
        assert "local_path" not in raw_text
        assert "private" not in raw_text
        assert "plan-only.png" not in raw_text

        payload = resp.json()
        assert payload["script_id"] == ctx["script"].id
        assert len(payload["items"]) == 2
        item1, item2 = payload["items"]

        # 第 1 页：优先展示 GenerationRun.resolved_assets 中的实际传图，并透出 spec_source
        assert item1["spec_source"] == ImageSpecSource.COMPILED.value
        assert item2["spec_source"] == ImageSpecSource.COMPILED.value
        assert item1["script_visual_description"] == "第 1 页：林夏俯身检查发出声响的旧机器"
        assert item1["script_composition"] == "中近景，侧耳贴近机箱倾听"
        assert item1["script_dialogue"] == "这声音是谁留下的？"
        assert item1["reference_images"] == [
            {
                "object_id": ctx["ref_face"].id,
                "object_url": object_url(ctx["ref_face"].id),
                "label": "林夏",
                "role": VisualAssetRole.IDENTITY_FACE.value,
                "slot_label": "<image1>",
            },
            {
                "object_id": ctx["ref_scene"].id,
                "object_url": object_url(ctx["ref_scene"].id),
                "label": "雾港维修店",
                "role": VisualAssetRole.SCENE_MASTER.value,
                "slot_label": "<image2>",
            },
        ]

        # 第 2 页：尚无 GenerationRun，回退到 spec.spec["reference_plan"]，且跳过无 object_id/object_url 的条目
        assert item2["script_visual_description"] == "第 2 页：林夏举起黄铜齿轮对着圆窗端详"
        assert item2["script_composition"] == "特写，双手捏住齿轮边缘借着晨光查看刻度"
        assert item2["script_dialogue"] == "刻度里刻着父亲的缩写。"
        assert item2["reference_images"] == [
            {
                "object_id": ctx["ref_plan_only"].id,
                "object_url": object_url(ctx["ref_plan_only"].id),
                "label": "黄铜齿轮",
                "role": VisualAssetRole.PROP_REFERENCE.value,
                "slot_label": "#1",
            }
        ]
    finally:
        ctx["session"].close()
        ctx["engine"].dispose()


def test_select_image_returns_consistent_readonly_script_and_reference_context(tmp_path: Path):
    ctx = _seed_two_pages(tmp_path)
    try:
        client = _build_client(ctx["session"])
        list_resp = client.get(f"/api/image-generation/scripts/{ctx['script'].id}/pages")
        assert list_resp.status_code == 200
        listed_page1 = list_resp.json()["items"][0]

        select_resp = client.post(
            f"/api/image-generation/pages/{ctx['page1'].id}/images/{ctx['image1'].id}/select?expected_revision=0"
        )
        assert select_resp.status_code == 200
        assert "local_path" not in select_resp.text
        selected_page1 = select_resp.json()

        assert selected_page1["selected_image_id"] == ctx["image1"].id
        assert selected_page1["spec_stale"] == listed_page1["spec_stale"]
        assert selected_page1["spec_stale"] is True
        assert selected_page1["script_visual_description"] == listed_page1["script_visual_description"]
        assert selected_page1["script_composition"] == listed_page1["script_composition"]
        assert selected_page1["script_dialogue"] == listed_page1["script_dialogue"]
        assert selected_page1["reference_images"] == listed_page1["reference_images"]
    finally:
        ctx["session"].close()
        ctx["engine"].dispose()


def test_run_with_empty_resolved_assets_does_not_fabricate_planned_references(tmp_path: Path):
    """工具不支持传图导致 GenerationRun.resolved_assets=[] 时，如实返回空列表而不谎称计划图已发送。"""

    ctx = _seed_two_pages(tmp_path)
    try:
        session: Session = ctx["session"]
        run = session.query(GenerationRun).filter(GenerationRun.page_id == ctx["page1"].id).one()
        run.resolved_assets = []
        run.applied_spec = {"reference_inputs": {"order_known": True, "capacity": 0, "items": []}}
        session.commit()

        client = _build_client(session)
        resp = client.get(f"/api/image-generation/scripts/{ctx['script'].id}/pages")
        assert resp.status_code == 200
        item1 = resp.json()["items"][0]
        assert item1["reference_images"] == []
    finally:
        ctx["session"].close()
        ctx["engine"].dispose()


def test_select_image_preserves_non_default_prompt_type_context_and_filters_unsafe_urls(tmp_path: Path):
    """非默认 prompt_type（如 tag）选图时仍返回对应规格与实际传图，且拒绝非 API 路径。"""

    ctx = _seed_two_pages(tmp_path)
    try:
        session: Session = ctx["session"]
        page2 = ctx["page2"]
        shot2 = session.query(PageShotPlan).filter(PageShotPlan.page_id == page2.id).one()
        preset = session.query(ImageGenerationToolPreset).first()
        batch = session.query(GenerationTask).first()
        tag_spec = ImageSpec(
            page_id=page2.id,
            shot_plan_id=shot2.id,
            context_hash="ctx-2-tag",
            prompt_type=ImagePromptType.TAG,
            spec={},
            positive_prompt="1girl, brass gear, harbor workshop",
            required_capabilities=["txt2img"],
            warnings=[],
            source_hash="src-2-tag",
            spec_hash="spec-2-tag",
            compiler_key="test",
        )
        session.add(tag_spec)
        session.flush()

        tag_run = GenerationRun(
            generation_task_id=batch.id,
            batch_task_id=batch.id,
            page_id=page2.id,
            image_spec_id=tag_spec.id,
            tool_preset_id=preset.id,
            provider=ImageGenerationProvider.COMFYUI,
            prompt_type=ImagePromptType.TAG,
            candidate_index=1,
            seed=99,
            seed_strategy=SeedStrategy.PER_PAGE,
            status=GenerationRunStatus.SUCCEEDED,
            bindings={},
            resolved_assets=[
                {
                    "object_id": None,
                    "object_url": "/api/objects/777/content",
                    "local_path": "D:/secret/leak.png",
                    "label": "林夏标签参考",
                    "role": VisualAssetRole.IDENTITY_FACE.value,
                    "slot_label": "image_1",
                },
                {
                    "object_id": None,
                    "object_url": "file:///etc/passwd",
                    "label": "危险路径",
                },
                {
                    "object_id": None,
                    "object_url": "/api/objects/../../etc/passwd",
                    "label": "路径穿越",
                },
            ],
            degradations=[],
            applied_spec={},
        )
        session.add(tag_run)
        session.flush()

        img2 = ComicImage(
            page_id=page2.id,
            generation_run_id=tag_run.id,
            artifact_index=1,
            object_id=ctx["ref_face"].id,
            seed=99,
            workflow_name=preset.name,
            prompt=tag_spec.positive_prompt,
            negative_prompt="",
            sha256="def",
            width=1,
            height=1,
            is_selected=False,
        )
        session.add(img2)
        session.commit()

        client = _build_client(session)
        resp = client.post(f"/api/image-generation/pages/{page2.id}/images/{img2.id}/select?expected_revision=0")
        assert resp.status_code == 200
        assert "local_path" not in resp.text
        assert "file://" not in resp.text
        body = resp.json()
        assert body["prompt_type"] == ImagePromptType.TAG.value
        assert body["script_visual_description"] == page2.visual_description
        assert body["script_composition"] == page2.composition
        assert body["script_dialogue"] == page2.dialogue
        assert body["reference_images"] == [
            {
                "object_id": None,
                "object_url": "/api/objects/777/content",
                "label": "林夏标签参考",
                "role": VisualAssetRole.IDENTITY_FACE.value,
                "slot_label": "image_1",
            }
        ]
    finally:
        ctx["session"].close()
        ctx["engine"].dispose()


def test_select_image_honors_explicit_prompt_type_query_and_preserves_fresh_stale_state(tmp_path: Path):
    """切换不同 prompt_type 工具后单页选图，应按调用方传入的 prompt_type 返回规格、过期态与参考图。"""

    from backend.repositories.image_spec_repository import ImageSpecRepository
    from backend.services.image_spec_service import ImageSpecService

    ctx = _seed_two_pages(tmp_path)
    try:
        session: Session = ctx["session"]
        page1 = ctx["page1"]
        shot1 = session.query(PageShotPlan).filter(PageShotPlan.page_id == page1.id).one()
        spec_service = ImageSpecService(ImageSpecRepository(session))
        real_hash = spec_service.current_page_context_hashes(
            ctx["script"].id, page_ids=[page1.id]
        )[page1.id]
        shot1.context_hash = real_hash
        shot1.prompt_type = ImagePromptType.HYBRID
        shot1.plan_hash = spec_service._shot_plan_source_hash(
            plan=shot1.plan or {},
            planner_preset=None,
            planner_model=shot1.planner_model,
            prompt_type=ImagePromptType.HYBRID,
            output_language=ResolvedOutputLanguage.ENGLISH,
        )
        hybrid_spec = ImageSpec(
            page_id=page1.id,
            shot_plan_id=shot1.id,
            context_hash=real_hash,
            prompt_type=ImagePromptType.HYBRID,
            spec={
                "prompt_language": ResolvedOutputLanguage.ENGLISH.value,
                "reference_plan": {
                    "schema_version": 1,
                    "items": [
                        {
                            "asset_id": 501,
                            "object_id": ctx["ref_plan_only"].id,
                            "owner": {"category": "prop", "key": "gear", "name": "混合模式齿轮"},
                            "role": VisualAssetRole.PROP_REFERENCE.value,
                            "order": 1,
                        }
                    ],
                },
            },
            positive_prompt="Hybrid prompt for page 1",
            required_capabilities=["txt2img"],
            warnings=[],
            source_hash=spec_service._image_spec_source_hash(
                context_hash=real_hash,
                plan_hash=shot1.plan_hash,
                prompt_type=ImagePromptType.HYBRID,
                output_language=ResolvedOutputLanguage.ENGLISH,
            ),
            spec_hash="spec-hybrid-1",
            compiler_key="test",
        )
        session.add(hybrid_spec)
        session.commit()

        client = _build_client(session)
        # image1 来自 natural_language run，但当前工作台选中 hybrid 工具，应保留 hybrid 上下文且 spec_stale=False
        resp = client.post(
            f"/api/image-generation/pages/{page1.id}/images/{ctx['image1'].id}/select",
            params={"expected_revision": 0, "prompt_type": ImagePromptType.HYBRID.value},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["selected_image_id"] == ctx["image1"].id
        assert body["prompt_type"] == ImagePromptType.HYBRID.value
        assert body["latest_spec_id"] == hybrid_spec.id
        assert body["spec_stale"] is False
        assert body["positive_prompt"] == "Hybrid prompt for page 1"
        assert body["reference_images"] == [
            {
                "object_id": ctx["ref_plan_only"].id,
                "object_url": object_url(ctx["ref_plan_only"].id),
                "label": "混合模式齿轮",
                "role": VisualAssetRole.PROP_REFERENCE.value,
                "slot_label": "#1",
            }
        ]
    finally:
        ctx["session"].close()
        ctx["engine"].dispose()
