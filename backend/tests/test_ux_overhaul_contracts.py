"""覆盖 UX 与边缘流程改造的全部后端契约：无 LLM 手工闭环、草稿保存与 page_id 保页、影响预览、引用查询、物品删除保护与 409 结构化参数。"""

from __future__ import annotations

import asyncio
from io import BytesIO
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy.orm import Session, sessionmaker

from backend.api import (
    image_generation as image_generation_api,
    image_specs as image_specs_api,
    outline as outline_api,
    projects as projects_api,
    references as references_api,
    scripts as scripts_api,
    settings as settings_api,
    visual_settings as visual_settings_api,
)
from backend.db.session import get_session, get_session_factory
from backend.i18n.errors import translate
from backend.jobs.context import JobContext
from backend.jobs.handlers.script_review import ScriptReviewHandler
from backend.jobs.notifier import InMemoryEventNotifier
from backend.jobs.repository import JobRepository
from backend.jobs.runner import get_job_runtime
from backend.models.comic import (
    ComicImage,
    ComicPage,
    GenerationTask,
    ImageGenerationToolPreset,
    ReferenceGenerationTask,
)
from backend.models.enums import (
    ApprovalStatus,
    ComicPageStatus,
    GenerationTaskKind,
    GenerationTaskStatus,
    ImageGenerationProvider,
    ImagePromptType,
    ImageSpecSource,
    JobKind,
    JobLane,
    JobStatus,
    JobTargetType,
    LLMProvider,
    PageScriptReviewStatus,
    PageScriptSource,
    ScriptPlanStatus,
    SeedStrategy,
    VisualAssetRole,
    VisualEntityType,
)
from backend.repositories.comic_repository import ComicRepository
from backend.repositories.visual_settings_repository import VisualSettingsRepository
from backend.services.image_spec_service import make_image_spec_compile_active_key
from backend.services.outline_service import make_character_extraction_active_key
from backend.services.visual_settings_service import VisualSettingsService
from backend.storage import get_object_store
from backend.storage.ingest import ImageIngestService


class _NoopRuntime:
    def wake_lane(self, _lane) -> None:
        return None


def _png_bytes(color: tuple[int, int, int] = (20, 90, 180)) -> bytes:
    buf = BytesIO()
    Image.new("RGB", (64, 64), color=color).save(buf, format="PNG")
    return buf.getvalue()


def _make_client(session_factory: sessionmaker[Session]) -> TestClient:
    app = FastAPI()
    from backend.tests.job_test_helpers import isolated_resource_router
    isolated_resource_router(app)
    app.include_router(projects_api.router)
    app.include_router(outline_api.router)
    app.include_router(scripts_api.router)
    app.include_router(scripts_api.project_pages_router)
    app.include_router(visual_settings_api.router)
    app.include_router(image_specs_api.router)
    app.include_router(image_generation_api.router)
    app.include_router(references_api.router)
    app.include_router(settings_api.router)

    def _override_session():
        with session_factory() as session:
            yield session

    app.dependency_overrides[get_session] = _override_session
    app.dependency_overrides[get_session_factory] = lambda: session_factory
    app.dependency_overrides[get_job_runtime] = lambda: _NoopRuntime()
    return TestClient(app)


def _create_base_project(client: TestClient) -> dict:
    project = client.post("/api/projects", json={"title": "测试项目"}).json()
    outline = client.post(
        f"/api/outline/projects/{project['id']}/versions",
        json={"content": "雨夜车站重逢的故事。", "confirm": True},
    ).json()
    character = client.post(
        f"/api/outline/projects/{project['id']}/characters",
        json={
            "character_key": "lin_mo",
            "name": "林默",
            "appearance": "短发，黑色长风衣",
        },
    ).json()
    scene_a = client.post(
        f"/api/visual-settings/projects/{project['id']}/scenes",
        json={
            "scene_key": "rainy_station",
            "name": "雨夜车站",
            "location_type": "火车站月台",
            "environment_details": "老式铁皮雨棚与湿润石砖",
            "status": "approved",
        },
    ).json()
    scene_b = client.post(
        f"/api/visual-settings/projects/{project['id']}/scenes",
        json={
            "scene_key": "old_cafe",
            "name": "旧咖啡馆",
            "location_type": "室内咖啡馆",
            "environment_details": "暖黄吊灯与木桌",
            "status": "approved",
        },
    ).json()
    script = client.post(
        f"/api/projects/{project['id']}/scripts",
        json={
            "outline_version_id": outline["version_id"],
            "title": "第一卷",
            "total_pages": 2,
        },
    ).json()
    return {
        "project": project,
        "outline": outline,
        "character": character,
        "scene_a": scene_a,
        "scene_b": scene_b,
        "script": script,
    }


def _seed_approved_asset(session: Session, project_id: int, character_id: int) -> int:
    service = VisualSettingsService(
        VisualSettingsRepository(session), store=get_object_store()
    )
    asset = service.upload_asset(
        project_id=project_id,
        entity_type=VisualEntityType.CHARACTER,
        character_id=character_id,
        role=VisualAssetRole.IDENTITY_FACE,
        content=_png_bytes(),
        approve=True,
    )
    return asset.id


# ---------------------------------------------------------------------------
# 1. Manual-First Flow without LLM (F28)
# ---------------------------------------------------------------------------


def test_manual_first_flow_without_llm_approve_review_and_manual_spec(
    db_session_factory: sessionmaker[Session],
) -> None:
    """全程不配置 LLM：关闭语义规则复审、单页人工本地通过、直接创建 manual ImageSpec。"""

    client = _make_client(db_session_factory)
    base = _create_base_project(client)
    project_id = base["project"]["id"]
    script_id = base["script"]["id"]
    char_id = base["character"]["id"]
    scene_a_id = base["scene_a"]["id"]

    # 确认没有配置任何 LLMConfig
    with db_session_factory() as session:
        assert ComicRepository(session).get_active_llm_config() is None

    # 保存完整规划并确认
    save_res = client.put(
        f"/api/scripts/{script_id}/plan",
        json={
            "total_pages": 2,
            "sections": [
                {
                    "section_no": 1,
                    "page_start": 1,
                    "page_end": 2,
                    "title": "雨夜开场",
                    "description": "车站重逢",
                    "scene_ids": [scene_a_id],
                    "characters": [
                        {
                            "character_id": char_id,
                            "section_role": "主角",
                            "temporary_changes": "",
                        }
                    ],
                    "page_plans": [
                        {
                            "page_no": 1,
                            "planned_scene_id": scene_a_id,
                            "plan_beat": "林默独自站在雨夜月台",
                        },
                        {
                            "page_no": 2,
                            "planned_scene_id": scene_a_id,
                            "plan_beat": "远方列车灯光亮起",
                        },
                    ],
                }
            ],
        },
    )
    assert save_res.status_code == 200, save_res.text
    # temporary_changes 空串不再硬编码为 "无"
    assert save_res.json()["sections"][0]["characters"][0]["temporary_changes"] == ""
    pages = save_res.json()["sections"][0]["pages"]
    page1_id, page2_id = pages[0]["id"], pages[1]["id"]
    sec_char_id = save_res.json()["sections"][0]["characters"][0]["id"]

    assert client.post(f"/api/scripts/{script_id}/plan/confirm").status_code == 200

    # 未写正文页调用 approve-manual 应返回 422
    bad_approve = client.post(f"/api/scripts/pages/{page1_id}/approve-manual")
    assert bad_approve.status_code == 422
    assert bad_approve.json()["detail"]["code"] == "script.trial.structure_invalid"
    assert bad_approve.json()["detail"]["params"]["page_no"] == 1

    # 人工编辑第 1、2 页正文
    for pid, desc in (
        (page1_id, "林默撑着黑伞站在空旷的雨夜月台边缘，风衣衣角被雨水打湿。"),
        (page2_id, "远方铁轨尽头亮起暖白车灯，林默抬起头望向驶来的列车。"),
    ):
        edit_res = client.put(
            f"/api/scripts/pages/{pid}",
            json={
                "expected_updated_at": next(p["updated_at"] for p in client.get(f"/api/scripts/{script_id}/pages").json()["items"] if p["id"] == pid),
                "scene_id": scene_a_id,
                "section_character_ids": [sec_char_id],
                "scene_conditions": {
                    "time_of_day": "night",
                    "weather": "rain",
                    "lighting": "dim platform lamp",
                    "atmosphere": "melancholic",
                },
                "visual_description": desc,
                "composition": "medium wide shot, eye level",
                "temporary_state": "wet coat hem",
                "dialogue": "无",
            },
        )
        assert edit_res.status_code == 200, edit_res.text

    # 1) 单页本地校验通过（无 LLM 配置）
    ok_approve = client.post(f"/api/scripts/pages/{page1_id}/approve-manual")
    assert ok_approve.status_code == 200, ok_approve.text
    approved_body = ok_approve.json()
    assert approved_body["script_review_status"] == PageScriptReviewStatus.PASSED.value
    assert approved_body["script_review_error"] is None
    assert approved_body["status"] == ComicPageStatus.SCRIPT_READY.value
    assert approved_body["script_review_annotations"] == []

    # 2) 全部语义规则关闭时，提交 /review 不依赖 LLM 配置并执行本地 structural 审查通过第 2 页
    rules_res = client.get("/api/settings/script-review-rules")
    assert rules_res.status_code == 200
    disabled_rules = [{**rule, "enabled": False} for rule in rules_res.json()["rules"]]
    put_rules = client.put(
        "/api/settings/script-review-rules", json={"rules": disabled_rules}
    )
    assert put_rules.status_code == 200, put_rules.text

    review_res = client.post(
        f"/api/scripts/{script_id}/review", json={"expected_pages": {2: {"page_id": page2_id, "plan_version": pages[1]["plan_version"]}}}
    )
    assert review_res.status_code == 202, review_res.text
    review_job_id = review_res.json()["job"]["id"]

    # 直接驱动 ScriptReviewHandler 执行（仍无任何 LLM 配置）
    async def _run_review():
        with db_session_factory() as session:
            claimed = JobRepository(session).claim_next(
                JobLane.LLM, owner_id="test-worker", lease_seconds=60
            )
            assert claimed is not None and claimed.id == review_job_id
            run_token = claimed.run_token
        ctx = JobContext(
            session_factory=db_session_factory,
            notifier=InMemoryEventNotifier(),
            store=get_object_store(),
            job_id=review_job_id,
            kind=JobKind.SCRIPT_REVIEW,
            lane=JobLane.LLM,
            project_id=project_id,
            target_type=JobTargetType.COMIC_SCRIPT.value,
            target_id=script_id,
            run_token=run_token,
            params=claimed.params or {},
            cancel_token=asyncio.Event(),
        )
        return await ScriptReviewHandler().run(ctx)

    outcome = asyncio.run(_run_review())
    assert outcome.status == JobStatus.SUCCEEDED, outcome
    with db_session_factory() as session:
        p2 = session.get(ComicPage, page2_id)
        assert p2 is not None
        assert p2.script_review_status == PageScriptReviewStatus.PASSED

    # 3) 不配置 LLM、无前置 ShotPlan，直接手动创建 ImageSpec（POST /api/image-specs/pages/{page_id}）
    with db_session_factory() as session:
        approved_asset_id = _seed_approved_asset(session, project_id, char_id)
        # 未确认参考图应被 422 拦截且携带 asset_id
        draft_asset = VisualSettingsService(
            VisualSettingsRepository(session), store=get_object_store()
        ).upload_asset(
            project_id=project_id,
            entity_type=VisualEntityType.CHARACTER,
            character_id=char_id,
            role=VisualAssetRole.IDENTITY_SIDE,
            content=_png_bytes((100, 20, 20)),
            approve=False,
        )
        draft_asset_id = draft_asset.id

    bad_asset_spec = client.post(
        f"/api/image-specs/pages/{page1_id}",
        json={
            "prompt_type": ImagePromptType.TAG.value,
            "positive_prompt": "1boy, black coat, rainy train station, night",
            "reference_asset_ids": [draft_asset_id],
        },
    )
    assert bad_asset_spec.status_code == 422
    assert bad_asset_spec.json()["detail"]["code"] == "image_spec.asset_invalid"
    assert bad_asset_spec.json()["detail"]["params"]["asset_id"] == draft_asset_id

    create_spec = client.post(
        f"/api/image-specs/pages/{page1_id}",
        json={
            "prompt_type": ImagePromptType.TAG.value,
            "positive_prompt": "1boy, black coat, rainy train station, night",
            "reference_asset_ids": [approved_asset_id],
        },
    )
    assert create_spec.status_code == 201, create_spec.text
    spec_body = create_spec.json()
    assert spec_body["source"] == ImageSpecSource.MANUAL.value
    assert spec_body["prompt_type"] == ImagePromptType.TAG.value
    assert spec_body["spec_stale"] is False
    assert spec_body["plan_beat"] == "林默独自站在雨夜月台"
    assert spec_body["script_scene_name"] == "雨夜车站"
    assert "黑伞" in (spec_body["script_visual_description"] or "")
    assert spec_body["script_composition"] == "medium wide shot, eye level"
    assert spec_body["script_dialogue"] == "无"

    with db_session_factory() as session:
        p1 = session.get(ComicPage, page1_id)
        assert p1 is not None
        assert p1.status == ComicPageStatus.SPEC_READY

    # 出图页列表透出 available_prompt_types（仅未过期格式）
    gen_pages_nl = client.get(
        f"/api/image-generation/scripts/{script_id}/pages",
        params={"prompt_type": ImagePromptType.NATURAL_LANGUAGE.value},
    )
    assert gen_pages_nl.status_code == 200, gen_pages_nl.text
    p1_gen = gen_pages_nl.json()["items"][0]
    assert p1_gen["latest_spec_id"] is None
    assert p1_gen["available_prompt_types"] == [ImagePromptType.TAG.value]

    # 再为第 1 页手动创建 natural_language 规格，available_prompt_types 同时包含两者
    create_nl = client.post(
        f"/api/image-specs/pages/{page1_id}",
        json={
            "prompt_type": ImagePromptType.NATURAL_LANGUAGE.value,
            "positive_prompt": "A young man in a black coat stands on a rainy station platform at night.",
            "reference_asset_ids": [],
        },
    )
    assert create_nl.status_code == 201
    gen_pages_both = client.get(
        f"/api/image-generation/scripts/{script_id}/pages",
        params={"prompt_type": ImagePromptType.NATURAL_LANGUAGE.value},
    )
    assert set(gen_pages_both.json()["items"][0]["available_prompt_types"]) == {
        ImagePromptType.TAG.value,
        ImagePromptType.NATURAL_LANGUAGE.value,
    }


# ---------------------------------------------------------------------------
# 2. Script Plan Draft Relaxation, page_id Preservation & Impact Preview
# ---------------------------------------------------------------------------


def test_plan_draft_relaxation_strict_confirm_page_id_preservation_and_impact_preview(
    db_session_factory: sessionmaker[Session],
) -> None:
    """草稿放宽、严格确认 params、中段插页按 page_id 保页、impact preview 与 impact_summary。"""

    client = _make_client(db_session_factory)
    base = _create_base_project(client)
    script_id = base["script"]["id"]
    char_id = base["character"]["id"]
    scene_a_id = base["scene_a"]["id"]
    scene_b_id = base["scene_b"]["id"]

    # 1) 草稿保存允许空 beat、空 planned_scene_id、空 scene_ids 与不完整页覆盖
    draft_res = client.put(
        f"/api/scripts/{script_id}/plan",
        json={
            "total_pages": 3,
            "sections": [
                {
                    "section_no": 1,
                    "page_start": 1,
                    "page_end": 2,
                    "title": "草稿段",
                    "description": "",
                    "scene_ids": [],
                    "characters": [],
                    "page_plans": [
                        {
                            "page_no": 1,
                            "planned_scene_id": None,
                            "plan_beat": "",
                        }
                    ],
                }
            ],
        },
    )
    assert draft_res.status_code == 200, draft_res.text
    assert draft_res.json()["script"]["plan_status"] == ScriptPlanStatus.DRAFT.value
    assert draft_res.json()["sections"][0]["pages"][0]["planned_scene_id"] is None
    assert draft_res.json()["sections"][0]["pages"][0]["plan_beat"] == ""

    # 校验错误需附带 section_no / page_no params
    bad_dup = client.put(
        f"/api/scripts/{script_id}/plan",
        json={
            "total_pages": 2,
            "sections": [
                {
                    "section_no": 1,
                    "page_start": 1,
                    "page_end": 2,
                    "scene_ids": [scene_a_id],
                    "page_plans": [
                        {"page_no": 1, "planned_scene_id": scene_a_id, "plan_beat": "A"},
                        {"page_no": 1, "planned_scene_id": scene_a_id, "plan_beat": "B"},
                    ],
                }
            ],
        },
    )
    assert bad_dup.status_code == 422
    assert bad_dup.json()["detail"]["params"]["section_no"] == 1
    assert bad_dup.json()["detail"]["params"]["page_no"] == 1

    # 未填完的草稿调用 /confirm 仍被严格拦截并返回 section_no / page_no
    bad_confirm = client.post(f"/api/scripts/{script_id}/plan/confirm")
    assert bad_confirm.status_code == 409
    assert bad_confirm.json()["detail"]["code"] == "script.scene_binding_invalid"
    assert bad_confirm.json()["detail"]["params"]["section_no"] == 1

    # 2) 保存完整 2 页规划并写正文、加图片和 ImageSpec
    full_save = client.put(
        f"/api/scripts/{script_id}/plan",
        json={
            "total_pages": 2,
            "sections": [
                {
                    "section_no": 1,
                    "page_start": 1,
                    "page_end": 2,
                    "title": "第一段",
                    "scene_ids": [scene_a_id, scene_b_id],
                    "characters": [
                        {"character_id": char_id, "section_role": "主角", "current_clothing": "黑风衣"}
                    ],
                    "page_plans": [
                        {"page_no": 1, "planned_scene_id": scene_a_id, "plan_beat": "开场月台"},
                        {"page_no": 2, "planned_scene_id": scene_b_id, "plan_beat": "进入咖啡馆"},
                    ],
                }
            ],
        },
    )
    assert full_save.status_code == 200, full_save.text
    sec1_id = full_save.json()["sections"][0]["id"]
    sec_char_id = full_save.json()["sections"][0]["characters"][0]["id"]
    p1_id = full_save.json()["sections"][0]["pages"][0]["id"]
    p2_id = full_save.json()["sections"][0]["pages"][1]["id"]
    assert client.post(f"/api/scripts/{script_id}/plan/confirm").status_code == 200

    for pid, scene_id, text in (
        (p1_id, scene_a_id, "第一页正文：雨夜车站"),
        (p2_id, scene_b_id, "第二页正文：旧咖啡馆温暖灯光"),
    ):
        assert (
            client.put(
                f"/api/scripts/pages/{pid}",
                json={
                    "expected_updated_at": next(p["updated_at"] for p in client.get(f"/api/scripts/{script_id}/pages").json()["items"] if p["id"] == pid),
                    "scene_id": scene_id,
                    "section_character_ids": [sec_char_id],
                    "scene_conditions": {"time_of_day": "night"},
                    "visual_description": text,
                    "composition": "medium shot",
                    "dialogue": "无",
                },
            ).status_code
            == 200
        )
        assert client.post(f"/api/scripts/pages/{pid}/approve-manual").status_code == 200

    # 为第 2 页添加手动 ImageSpec 和已选候选图，检查插页后完全保留！
    assert (
        client.post(
            f"/api/image-specs/pages/{p2_id}",
            json={
                "prompt_type": ImagePromptType.NATURAL_LANGUAGE.value,
                "positive_prompt": "Warm vintage cafe interior",
                "reference_asset_ids": [],
            },
        ).status_code
        == 201
    )
    with db_session_factory() as session:
        ingested = ImageIngestService(session, get_object_store()).ingest(_png_bytes())
        img = ComicImage(
            page_id=p2_id,
            artifact_index=1,
            object_id=ingested.stored_object.id,
            sha256=ingested.sha256,
            width=ingested.width,
            height=ingested.height,
            is_selected=True,
        )
        session.add(img)
        session.flush()
        p2_obj = session.get(ComicPage, p2_id)
        assert p2_obj is not None
        p2_obj.selected_image_id = img.id
        p2_obj.status = ComicPageStatus.IMAGE_SELECTED
        session.commit()
        img_id = img.id

    # 检查 ComicScriptResponse 新增的统计字段
    script_detail = client.get(f"/api/scripts/{script_id}").json()
    assert script_detail["generated_image_count"] == 1
    assert script_detail["selected_image_count"] == 1

    # 3) 中段插页：在原第 1 页和第 2 页之间插入新第 2 页，原第 2 页(page_id=p2_id)移到第 3 页
    insert_payload = {
        "total_pages": 3,
        "sections": [
            {
                "id": sec1_id,
                "section_no": 1,
                "page_start": 1,
                "page_end": 3,
                "title": "第一段",
                "scene_ids": [scene_a_id, scene_b_id],
                "characters": [
                    {"character_id": char_id, "section_role": "主角", "current_clothing": "黑风衣"}
                ],
                "page_plans": [
                    {"page_id": p1_id, "page_no": 1, "planned_scene_id": scene_a_id, "plan_beat": "开场月台"},
                    {"page_id": None, "page_no": 2, "planned_scene_id": scene_a_id, "plan_beat": "新增过渡页"},
                    {"page_id": p2_id, "page_no": 3, "planned_scene_id": scene_b_id, "plan_beat": "进入咖啡馆"},
                ],
            }
        ],
    }
    insert_res = client.put(f"/api/scripts/{script_id}/plan", json=insert_payload)
    assert insert_res.status_code == 200, insert_res.text
    saved_pages = insert_res.json()["sections"][0]["pages"]
    assert [p["page_no"] for p in saved_pages] == [1, 2, 3]
    assert saved_pages[0]["id"] == p1_id
    assert saved_pages[1]["id"] not in {p1_id, p2_id}
    assert saved_pages[1]["visual_description"] is None
    assert saved_pages[2]["id"] == p2_id
    assert saved_pages[2]["visual_description"] == "第二页正文：旧咖啡馆温暖灯光"
    # 原 p2_id 移动页码后其 ImageSpec 变为 stale
    assert insert_res.json()["impact_summary"]["stale_spec_page_nos"] == [3]
    with db_session_factory() as session:
        p2_after = session.get(ComicPage, p2_id)
        assert p2_after is not None and p2_after.page_no == 3
        assert p2_after.selected_image_id == img_id
        assert [i.id for i in p2_after.images] == [img_id]

    # 4) preview-impact：删除第 3 页（有脚本 + 1 张已选图）、修改第 1 页 beat 并移除角色绑定
    preview_payload = {
        "total_pages": 1,
        "sections": [
            {
                "id": sec1_id,
                "section_no": 1,
                "page_start": 1,
                "page_end": 1,
                "title": "第一段",
                "scene_ids": [scene_a_id],
                "characters": [],
                "page_plans": [
                    {"page_id": p1_id, "page_no": 1, "planned_scene_id": scene_a_id, "plan_beat": "修改后的第1页情节点"},
                ],
            }
        ],
    }
    preview_res = client.post(
        f"/api/scripts/{script_id}/plan/preview-impact", json=preview_payload
    )
    assert preview_res.status_code == 200, preview_res.text
    impact = preview_res.json()
    deleted_by_no = {item["page_no"]: item for item in impact["deleted_pages"]}
    assert set(deleted_by_no.keys()) == {2, 3}
    assert deleted_by_no[3] == {
        "page_id": p2_id,
        "page_no": 3,
        "has_script": True,
        "image_count": 1,
        "has_selected_image": True,
    }
    assert impact["outdated_page_nos"] == [1]
    assert impact["dropped_character_bindings"] == [
        {"page_no": 1, "character_id": char_id, "character_name": "林默"}
    ]
    blocked = client.put(f"/api/scripts/{script_id}/plan", json=preview_payload)
    assert blocked.status_code == 409
    assert blocked.json()["detail"]["code"] == "script.plan_history_protected"
    with db_session_factory() as session:
        assert session.get(ComicPage, p2_id).selected_image_id == img_id
        assert session.get(ComicImage, img_id) is not None
    # preview-impact 不修改数据库
    assert len(client.get(f"/api/scripts/{script_id}/pages").json()["items"]) == 3


# ---------------------------------------------------------------------------
# 3. Upstream Usage, Prop Delete Guard, Project Flag, Outdated-Only Write
# ---------------------------------------------------------------------------


def test_upstream_usage_prop_delete_guard_and_enriched_serializers(
    db_session_factory: sessionmaker[Session],
) -> None:
    """角色/场景/物品 usage、prop_in_use 删除保护、大纲引用列表、项目待审标记与 outdated_only。"""

    client = _make_client(db_session_factory)
    base = _create_base_project(client)
    project_id = base["project"]["id"]
    outline_id = base["outline"]["version_id"]
    char_id = base["character"]["id"]
    scene_a_id = base["scene_a"]["id"]
    script_id = base["script"]["id"]

    # OutlineVersionResponse.referenced_scripts 包含引用它的剧本
    versions = client.get(f"/api/outline/projects/{project_id}/versions").json()
    assert versions[0]["version_id"] == outline_id
    assert versions[0]["referenced_scripts"] == [{"id": script_id, "title": "第一卷"}]

    # ProjectResponse.has_pending_character_extraction
    assert client.get(f"/api/projects/{project_id}").json()["has_pending_character_extraction"] is False
    with db_session_factory() as session:
        proposal = ComicRepository(session).create_character_extraction_proposal(
            project_id=project_id,
            outline_version_id=outline_id,
            job_id=None,
            extracted_characters=[
                {"character_key": "lin_mo", "name": "林默", "appearance": "风衣"}
            ],
        )
        proposal_id = proposal.id
    proj_list = client.get("/api/projects").json()["items"]
    assert proj_list[0]["has_pending_character_extraction"] is True
    assert client.get(f"/api/projects/{project_id}").json()["has_pending_character_extraction"] is True
    assert client.post(f"/api/outline/character-extractions/{proposal_id}/discard").status_code == 200
    assert client.get(f"/api/projects/{project_id}").json()["has_pending_character_extraction"] is False

    # 保存分段规划，使角色与场景产生引用
    save_res = client.put(
        f"/api/scripts/{script_id}/plan",
        json={
            "total_pages": 2,
            "sections": [
                {
                    "section_no": 1,
                    "page_start": 1,
                    "page_end": 2,
                    "title": "开场",
                    "scene_ids": [scene_a_id],
                    "characters": [{"character_id": char_id, "section_role": "主角"}],
                    "page_plans": [
                        {"page_no": 1, "planned_scene_id": scene_a_id, "plan_beat": "beat 1"},
                        {"page_no": 2, "planned_scene_id": scene_a_id, "plan_beat": "beat 2"},
                    ],
                }
            ],
        },
    )
    assert save_res.status_code == 200

    # 角色 usage + 409 character_in_use params
    char_usage = client.get(f"/api/outline/characters/{char_id}/usage")
    assert char_usage.status_code == 200
    assert char_usage.json() == {
        "id": char_id,
        "binding_count": 1,
        "scripts": [{"id": script_id, "title": "第一卷", "section_nos": [1]}],
    }
    del_char = client.delete(f"/api/outline/characters/{char_id}")
    assert del_char.status_code == 409
    assert del_char.json()["detail"]["code"] == "outline.character_in_use"
    assert del_char.json()["detail"]["params"] == {
        "binding_count": 1,
        "script_titles": ["第一卷"],
    }

    # 场景 usage + 409 scene_in_use params（含素材计数）
    with db_session_factory() as session:
        VisualSettingsService(
            VisualSettingsRepository(session), store=get_object_store()
        ).upload_asset(
            project_id=project_id,
            entity_type=VisualEntityType.SCENE,
            scene_id=scene_a_id,
            role=VisualAssetRole.SCENE_MASTER,
            content=_png_bytes(),
            approve=True,
        )
    scene_usage = client.get(f"/api/visual-settings/scenes/{scene_a_id}/usage")
    assert scene_usage.status_code == 200
    assert scene_usage.json()["id"] == scene_a_id
    assert scene_usage.json()["binding_count"] == 3  # 1 section + 2 planned pages
    assert scene_usage.json()["asset_count"] == 1
    assert scene_usage.json()["scripts"] == [
        {"id": script_id, "title": "第一卷", "section_nos": [1]}
    ]
    del_scene = client.delete(f"/api/visual-settings/scenes/{scene_a_id}")
    assert del_scene.status_code == 409
    assert del_scene.json()["detail"]["code"] == "visual.scene_in_use"
    assert del_scene.json()["detail"]["params"] == {"binding_count": 3, "asset_count": 1}

    # 物品 usage + visual.prop_in_use 409 删除保护（素材引用 & 生成任务引用）
    prop_asset_only = client.post(
        f"/api/visual-settings/projects/{project_id}/props",
        json={"prop_key": "brass_key", "name": "黄铜钥匙", "status": "approved"},
    ).json()
    prop_task_only = client.post(
        f"/api/visual-settings/projects/{project_id}/props",
        json={"prop_key": "pocket_watch", "name": "怀表", "status": "approved"},
    ).json()
    prop_unused = client.post(
        f"/api/visual-settings/projects/{project_id}/props",
        json={"prop_key": "old_ticket", "name": "旧车票", "status": "draft"},
    ).json()

    with db_session_factory() as session:
        VisualSettingsService(
            VisualSettingsRepository(session), store=get_object_store()
        ).upload_asset(
            project_id=project_id,
            entity_type=VisualEntityType.PROP,
            prop_id=prop_asset_only["id"],
            role=VisualAssetRole.PROP_REFERENCE,
            content=_png_bytes(),
            approve=True,
        )
        tool = ImageGenerationToolPreset(
            name="Test Tool",
            provider=ImageGenerationProvider.OPENAI_IMAGES_COMPATIBLE,
            prompt_type=ImagePromptType.NATURAL_LANGUAGE,
            api_base_url="https://example.invalid/v1",
            model="gpt-image-1",
        )
        session.add(tool)
        session.flush()
        session.add(
            ReferenceGenerationTask(
                project_id=project_id,
                entity_type=VisualEntityType.PROP,
                prop_id=prop_task_only["id"],
                tool_preset_id=tool.id,
                prompt_type=ImagePromptType.NATURAL_LANGUAGE,
                selected_roles=[VisualAssetRole.PROP_REFERENCE.value],
            )
        )
        session.commit()

    assert client.get(
        f"/api/visual-settings/props/{prop_asset_only['id']}/usage"
    ).json() == {"id": prop_asset_only["id"], "asset_count": 1, "task_count": 0}
    del_prop_1 = client.delete(f"/api/visual-settings/props/{prop_asset_only['id']}")
    assert del_prop_1.status_code == 409
    assert del_prop_1.json()["detail"]["code"] == "visual.prop_in_use"
    assert del_prop_1.json()["detail"]["params"] == {"asset_count": 1, "task_count": 0}
    assert "归档" in translate("visual.prop_in_use", "zh")
    assert "archive" in translate("visual.prop_in_use", "en").lower()

    assert client.get(
        f"/api/visual-settings/props/{prop_task_only['id']}/usage"
    ).json() == {"id": prop_task_only["id"], "asset_count": 0, "task_count": 1}
    del_prop_2 = client.delete(f"/api/visual-settings/props/{prop_task_only['id']}")
    assert del_prop_2.status_code == 409
    assert del_prop_2.json()["detail"]["code"] == "visual.prop_in_use"
    assert del_prop_2.json()["detail"]["params"] == {"asset_count": 0, "task_count": 1}

    assert client.delete(f"/api/visual-settings/props/{prop_unused['id']}").status_code == 204


def test_write_outdated_only_skips_manual_and_records_last_output_language(
    db_session_factory: sessionmaker[Session],
) -> None:
    """outdated_only=True 仅选中 plan_outdated 页、跳过人工页返回 skipped_manual_page_nos，并记录 last_output_language。"""

    client = _make_client(db_session_factory)
    base = _create_base_project(client)
    script_id = base["script"]["id"]
    char_id = base["character"]["id"]
    scene_a_id = base["scene_a"]["id"]

    with db_session_factory() as session:
        ComicRepository(session).create_llm_config(
            name="Mock",
            provider=LLMProvider.OPENAI_COMPATIBLE,
            base_url="https://example.invalid/v1",
            model_names=["mock-model"],
            default_model="mock-model",
            api_key="test-key",
            is_active=True,
        )

    save_res = client.put(
        f"/api/scripts/{script_id}/plan",
        json={
            "total_pages": 2,
            "sections": [
                {
                    "section_no": 1,
                    "page_start": 1,
                    "page_end": 2,
                    "scene_ids": [scene_a_id],
                    "characters": [{"character_id": char_id, "section_role": "主角"}],
                    "page_plans": [
                        {"page_no": 1, "planned_scene_id": scene_a_id, "plan_beat": "旧beat1"},
                        {"page_no": 2, "planned_scene_id": scene_a_id, "plan_beat": "旧beat2"},
                    ],
                }
            ],
        },
    )
    pages = save_res.json()["sections"][0]["pages"]
    p1_id, p2_id = pages[0]["id"], pages[1]["id"]
    sec1_id = save_res.json()["sections"][0]["id"]
    assert client.post(f"/api/scripts/{script_id}/plan/confirm").status_code == 200

    # 第 1 页为 AI 生成且已通过，第 2 页为人工改写且已通过
    with db_session_factory() as session:
        repo = ComicRepository(session)
        repo.save_page_script(
            page_id=p1_id,
            scene_id=scene_a_id,
            visual_description="AI 第一页正文",
            composition="wide",
            dialogue="无",
            script_source=PageScriptSource.GENERATED,
            script_review_status=PageScriptReviewStatus.PASSED,
            sync_plan_version=True,
        )
        repo.save_page_script(
            page_id=p2_id,
            scene_id=scene_a_id,
            visual_description="人工第二页正文",
            composition="close-up",
            dialogue="无",
            script_source=PageScriptSource.MANUAL,
            script_review_status=PageScriptReviewStatus.PASSED,
            sync_plan_version=True,
        )

    # 解锁修改两页 beat，使两页都变成 plan_outdated=True，再确认
    assert client.post(f"/api/scripts/{script_id}/plan/unlock").status_code == 200
    assert (
        client.put(
            f"/api/scripts/{script_id}/plan",
            json={
                "total_pages": 2,
                "sections": [
                    {
                        "id": sec1_id,
                        "section_no": 1,
                        "page_start": 1,
                        "page_end": 2,
                        "scene_ids": [scene_a_id],
                        "characters": [{"character_id": char_id, "section_role": "主角"}],
                        "page_plans": [
                            {"page_id": p1_id, "page_no": 1, "planned_scene_id": scene_a_id, "plan_beat": "新beat1"},
                            {"page_id": p2_id, "page_no": 2, "planned_scene_id": scene_a_id, "plan_beat": "新beat2"},
                        ],
                    }
                ],
            },
        ).status_code
        == 200
    )
    assert client.post(f"/api/scripts/{script_id}/plan/confirm").status_code == 200

    write_res = client.post(
        f"/api/scripts/{script_id}/write",
        json={"outdated_only": True, "output_language": "en"},
    )
    assert write_res.status_code == 202, write_res.text
    body = write_res.json()
    assert body["skipped_manual_page_nos"] == [2]
    assert body["script"]["last_output_language"] == "en"
    with db_session_factory() as session:
        job = JobRepository(session).get_job(body["job"]["id"])
        assert job is not None
        assert job.params["page_nos"] == [1]
        assert job.params["overwrite_passed"] is True


# ---------------------------------------------------------------------------
# 4. Active-Job 409 Lock Params & Preflight Tool/Asset Error Params
# ---------------------------------------------------------------------------


def test_active_job_409_params_across_services_and_preflight_params(
    db_session_factory: sessionmaker[Session],
) -> None:
    """全部长任务 409 占用错误返回 active_job_id/kind/status，出图前置校验返回 tool_preset_id/asset_id。"""

    client = _make_client(db_session_factory)
    base = _create_base_project(client)
    project_id = base["project"]["id"]
    script_id = base["script"]["id"]
    char_id = base["character"]["id"]
    scene_a_id = base["scene_a"]["id"]

    with db_session_factory() as session:
        ComicRepository(session).create_llm_config(
            name="Mock",
            provider=LLMProvider.OPENAI_COMPATIBLE,
            base_url="https://example.invalid/v1",
            model_names=["mock-model"],
            default_model="mock-model",
            api_key="test-key",
            is_active=True,
        )

    save_res = client.put(
        f"/api/scripts/{script_id}/plan",
        json={
            "total_pages": 1,
            "sections": [
                {
                    "section_no": 1,
                    "page_start": 1,
                    "page_end": 1,
                    "scene_ids": [scene_a_id],
                    "characters": [{"character_id": char_id, "section_role": "主角"}],
                    "page_plans": [
                        {"page_no": 1, "planned_scene_id": scene_a_id, "plan_beat": "开场"}
                    ],
                }
            ],
        },
    )
    page1_id = save_res.json()["sections"][0]["pages"][0]["id"]
    assert client.post(f"/api/scripts/{script_id}/plan/confirm").status_code == 200
    assert (
        client.put(
            f"/api/scripts/pages/{page1_id}",
            json={
                "expected_updated_at": next(p["updated_at"] for p in client.get(f"/api/scripts/{script_id}/pages").json()["items"] if p["id"] == page1_id),
                "scene_id": scene_a_id,
                "scene_conditions": {"time_of_day": "night"},
                "visual_description": "正文",
                "composition": "wide",
                "dialogue": "无",
            },
        ).status_code
        == 200
    )
    assert client.post(f"/api/scripts/pages/{page1_id}/approve-manual").status_code == 200

    # 1) script_plan_service & script_writing_service: 409 script.edit_running 带 active_job_*
    with db_session_factory() as session:
        script_job = JobRepository(session).create_job(
            kind=JobKind.SCRIPT_WRITING,
            lane=JobLane.LLM,
            project_id=project_id,
            target_type=JobTargetType.COMIC_SCRIPT.value,
            target_id=script_id,
        )
        script_job_id = script_job.id

    for resp in (
        client.post(f"/api/scripts/{script_id}/plan/unlock"),
        client.post(f"/api/scripts/pages/{page1_id}/approve-manual"),
    ):
        assert resp.status_code == 409
        assert resp.json()["detail"]["code"] == "script.edit_running"
        assert resp.json()["detail"]["params"] == {
            "active_job_id": script_job_id,
            "active_job_kind": JobKind.SCRIPT_WRITING.value,
            "active_job_status": JobStatus.QUEUED.value,
        }

    # 2) outline_service: 409 job.already_active 带 active_job_*
    with db_session_factory() as session:
        ext_job = JobRepository(session).create_job(
            kind=JobKind.CHARACTER_EXTRACTION,
            lane=JobLane.LLM,
            project_id=project_id,
            target_type=JobTargetType.COMIC_PROJECT.value,
            target_id=project_id,
            active_key=make_character_extraction_active_key(project_id),
        )
        ext_job_id = ext_job.id

    dup_ext = client.post(
        f"/api/outline/projects/{project_id}/characters/extract", json={}
    )
    assert dup_ext.status_code == 409
    assert dup_ext.json()["detail"]["code"] == "job.already_active"
    assert dup_ext.json()["detail"]["params"] == {
        "active_job_id": ext_job_id,
        "active_job_kind": JobKind.CHARACTER_EXTRACTION.value,
        "active_job_status": JobStatus.QUEUED.value,
    }

    # 3) image_spec_service: 409 job.already_active 带 active_job_*
    with db_session_factory() as session:
        spec_job = JobRepository(session).create_job(
            kind=JobKind.IMAGE_SPEC_COMPILE,
            lane=JobLane.LLM,
            project_id=project_id,
            target_type=JobTargetType.IMAGE_SPEC_COMPILATION.value,
            target_id=999,
            active_key=make_image_spec_compile_active_key(script_id),
        )
        spec_job_id = spec_job.id

    dup_compile = client.post(
        f"/api/image-specs/scripts/{script_id}/compile",
        json={"prompt_type": ImagePromptType.NATURAL_LANGUAGE.value, "page_ids": [page1_id]},
    )
    assert dup_compile.status_code == 409
    assert dup_compile.json()["detail"]["code"] == "job.already_active"
    assert dup_compile.json()["detail"]["params"] == {
        "active_job_id": spec_job_id,
        "active_job_kind": JobKind.IMAGE_SPEC_COMPILE.value,
        "active_job_status": JobStatus.QUEUED.value,
    }

    # 4) image_generation_service & references/generation_service: 409 job.already_active 带 active_job_*
    with db_session_factory() as session:
        tool = ImageGenerationToolPreset(
            name="Render Tool",
            provider=ImageGenerationProvider.OPENAI_IMAGES_COMPATIBLE,
            prompt_type=ImagePromptType.NATURAL_LANGUAGE,
            api_base_url="https://example.invalid/v1",
            model="gpt-image-1",
        )
        session.add(tool)
        session.flush()
        gen_batch = GenerationTask(
            project_id=project_id,
            script_id=script_id,
            tool_preset_id=tool.id,
            task_kind=GenerationTaskKind.BATCH,
            seed_strategy=SeedStrategy.PER_PAGE,
            candidate_count=1,
            status=GenerationTaskStatus.FAILED,
            input_snapshot={"pages": {}},
        )
        ref_task = ReferenceGenerationTask(
            project_id=project_id,
            entity_type=VisualEntityType.CHARACTER,
            character_id=char_id,
            tool_preset_id=tool.id,
            prompt_type=ImagePromptType.NATURAL_LANGUAGE,
            status=GenerationTaskStatus.FAILED,
            selected_roles=[VisualAssetRole.IDENTITY_FACE.value],
        )
        session.add_all([gen_batch, ref_task])
        session.flush()
        gen_job = JobRepository(session).create_job(
            kind=JobKind.IMAGE_GENERATION,
            lane=JobLane.RENDER,
            project_id=project_id,
            target_type=JobTargetType.GENERATION_TASK.value,
            target_id=gen_batch.id,
            commit=False,
        )
        ref_job = JobRepository(session).create_job(
            kind=JobKind.REFERENCE_GENERATION,
            lane=JobLane.RENDER,
            project_id=project_id,
            target_type=JobTargetType.REFERENCE_GENERATION_TASK.value,
            target_id=ref_task.id,
            commit=False,
        )
        session.commit()
        tool_id = tool.id
        gen_batch_id, gen_job_id = gen_batch.id, gen_job.id
        ref_task_id, ref_job_id = ref_task.id, ref_job.id

    dup_gen = client.post(
        f"/api/image-generation/batches/{gen_batch_id}/continue",
        json={"tool_preset_id": tool_id, "candidates_per_page": 1, "seed_strategy": "per_page"},
    )
    assert dup_gen.status_code == 409
    assert dup_gen.json()["detail"]["code"] == "job.already_active"
    assert dup_gen.json()["detail"]["params"] == {
        "active_job_id": gen_job_id,
        "active_job_kind": JobKind.IMAGE_GENERATION.value,
        "active_job_status": JobStatus.QUEUED.value,
    }

    dup_ref = client.post(f"/api/references/generation-tasks/{ref_task_id}/continue")
    assert dup_ref.status_code == 409
    assert dup_ref.json()["detail"]["code"] == "job.already_active"
    assert dup_ref.json()["detail"]["params"] == {
        "active_job_id": ref_job_id,
        "active_job_kind": JobKind.REFERENCE_GENERATION.value,
        "active_job_status": JobStatus.QUEUED.value,
    }

    # 5) 出图前置校验错误返回 tool_preset_id / asset_id
    missing_tool = client.post(
        f"/api/image-generation/pages/{page1_id}/generate",
        json={"tool_preset_id": 999999, "expected_scope": {page1_id: "unknown"}},
    )
    assert missing_tool.status_code == 404
    assert missing_tool.json()["detail"]["params"]["tool_preset_id"] == 999999

    # 创建带损坏参考图的 manual ImageSpec -> 出图前预检应报 reference.input.file_unavailable 并附带 asset_id
    with db_session_factory() as session:
        broken_asset_id = _seed_approved_asset(session, project_id, char_id)
        asset_row = VisualSettingsRepository(session).get_asset(broken_asset_id)
        assert asset_row is not None and asset_row.stored_object is not None
        broken_key = asset_row.stored_object.key

    assert (
        client.post(
            f"/api/image-specs/pages/{page1_id}",
            json={
                "prompt_type": ImagePromptType.NATURAL_LANGUAGE.value,
                "positive_prompt": "Rainy station platform at night",
                "reference_asset_ids": [broken_asset_id],
            },
        ).status_code
        == 201
    )
    # 配置工具支持参考图并移除底层对象文件
    with db_session_factory() as session:
        t = session.get(ImageGenerationToolPreset, tool_id)
        assert t is not None
        t.capabilities = {
            "features": ["txt2img", "reference_image"],
            "limits": {},
            "reference_images": {
                "max_images": 4,
                "transport": "multipart",
                "edit_endpoint_path": "/images/edits",
                "image_field_name": "image[]",
            },
        }
        session.commit()
    get_object_store().delete(broken_key)

    from backend.tests.job_test_helpers import generation_input
    broken_gen = client.post(
        f"/api/image-generation/pages/{page1_id}/generate",
        json=generation_input(client, script_id, tool_id, page1_id),
    )
    assert broken_gen.status_code == 400
    assert broken_gen.json()["detail"]["code"] == "reference.input.file_unavailable"
    assert broken_gen.json()["detail"]["params"]["asset_id"] == broken_asset_id
