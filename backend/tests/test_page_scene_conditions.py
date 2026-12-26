"""固定地点、逐页条件与人工关联的离线回归，沿用真实 ORM 和模型替身。"""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError
import pytest
from sqlalchemy.orm import sessionmaker

from backend.tests.job_test_helpers import review_preview
from backend.api.schemas.script import UpdatePageScriptRequest
from backend.api.serializers.scripts import page_to_response
from backend.i18n.errors import AppError
from backend.models.comic import (
    ComicImage,
    ComicProject,
    ProjectCharacter,
    ProjectScene,
    ScriptSection,
    ScriptSectionCharacter,
    StoredObject,
)
from backend.models.enums import (
    ApprovalStatus,
    JobStatus,
    PageScriptReviewStatus,
    ScriptSectionWritingStatus,
)
from backend.models.scene_conditions import page_scene_conditions
from backend.repositories.comic_repository import ComicRepository
from backend.services.script_plan_service import ScriptPlanService
from backend.services.script_writing_service import ScriptWritingService
from backend.tests.test_page_visual_context import _compile, _context, context_service


DAY = {
    "time_of_day": "day",
    "weather": "clear",
    "lighting": "diffuse daylight",
    "atmosphere": "quiet",
}
NIGHT = {
    "time_of_day": "night",
    "weather": "rain",
    "lighting": "warm desk lamp",
    "atmosphere": "tense",
}


def text_payload(page):
    return {
        name: getattr(page, name)
        for name in (
            "visual_description",
            "composition",
            "temporary_state",
            "dialogue",
        )
    }


def assign_page_conditions(service, pages):
    """为两页写入差异化的逐页环境条件，复用同一固定 ProjectScene。"""
    for page, conditions in zip(pages, (DAY, NIGHT)):
        page.scene_conditions = conditions
    service.repository.session.commit()
    return pages[0].bound_scene


@pytest.mark.asyncio
async def test_same_fixed_location_shares_reference_but_has_different_conditions(
    context_service,
):
    service, script, pages = context_service
    scene = assign_page_conditions(service, pages)
    assert "warm desk lamp" not in scene.environment_details
    assert "rain" not in scene.environment_details
    contexts = service._build_page_contexts(_context(service, script))
    assert contexts[0]["scene_conditions"] == DAY
    assert contexts[1]["scene_conditions"] == NIGHT
    assert contexts[0]["scene"]["scene_id"] == contexts[1]["scene"]["scene_id"] == scene.id
    assert contexts[0]["scene"]["light_states"] == {}
    assert contexts[0]["scene"]["object_states"] == {}
    assert (
        contexts[0]["scene"]["time"]
        == contexts[0]["scene"]["weather"]
        == contexts[0]["scene"]["lighting"]
        == ""
    )
    _comp, final_job, _events = await _compile(service, script)
    assert final_job.status == JobStatus.SUCCEEDED
    refs = []
    for page, conditions in zip(pages, (DAY, NIGHT)):
        specs = [
            spec
            for spec in service.repository.list_latest_specs(script_id=script.id)
            if spec.page_id == page.id
        ]
        assert len(specs) == 1
        for spec in specs:
            assert all(value in spec.positive_prompt for value in conditions.values())
            refs.append(
                [
                    item["asset_id"]
                    for item in spec.spec["reference_plan"]["items"]
                    if item["owner"]["category"] == "scene"
                ]
            )
    assert all(value == refs[0] and value for value in refs)


@pytest.mark.asyncio
async def test_numeric_time_and_color_temperature_survive_all_prompt_forms(
    context_service,
):
    service, script, pages = context_service
    assign_page_conditions(service, pages)
    conditions = {**DAY, "time_of_day": "18:30", "lighting": "2700 K desk light"}
    pages[0].scene_conditions = conditions
    service.repository.session.commit()
    _comp, final_job, _events = await _compile(service, script)
    assert final_job.status == JobStatus.SUCCEEDED
    specs = [
        spec
        for spec in service.repository.list_latest_specs(script_id=script.id)
        if spec.page_id == pages[0].id
    ]
    assert len(specs) == 1
    for spec in specs:
        assert "18:30" in spec.positive_prompt and "2700 K desk light" in spec.positive_prompt


def test_manual_edit_updates_one_page_and_preserves_omitted_bindings(context_service):
    service, script, pages = context_service
    assign_page_conditions(service, pages)
    before = service.current_page_context_hashes(script.id)
    writer = ScriptWritingService(ComicRepository(service.repository.session))
    original_character_ids = [item.id for item in pages[0].visual_characters]
    stored_objects = [
        StoredObject(
            key=f"images/cc/candidate-{page.id}.png",
            sha256=f"{page.id:064d}",
            size=10,
            content_type="image/png",
        )
        for page in pages
    ]
    service.repository.session.add_all(stored_objects)
    service.repository.session.flush()
    candidates = [
        ComicImage(page=page, is_selected=True, object_id=stored.id)
        for page, stored in zip(pages, stored_objects)
    ]
    service.repository.session.add_all(candidates)
    service.repository.session.flush()
    for page, candidate in zip(pages, candidates):
        page.selected_image_id = candidate.id
    service.repository.session.commit()

    saved = writer.update_manual_page_script(
        page_id=pages[0].id,
        scene_conditions=NIGHT,
        **text_payload(pages[0]),
    )
    assert saved.script_review_status == PageScriptReviewStatus.UNREVIEWED
    assert saved.selected_image_id == candidates[0].id and candidates[0].is_selected
    assert saved.status.value == "script_ready"
    assert pages[1].selected_image_id == candidates[1].id and candidates[1].is_selected
    assert len(saved.images) == 1
    assert [item.id for item in saved.visual_characters] == original_character_ids
    assert page_scene_conditions(pages[1]) == NIGHT
    after = service.current_page_context_hashes(script.id)
    assert before[pages[0].id] != after[pages[0].id]
    assert before[pages[1].id] == after[pages[1].id]
    response = page_to_response(saved)
    assert response.character_bindings[0].name == "Alice"
    assert response.scene_name == saved.bound_scene.name


def test_explicit_empty_conditions_clear_page_conditions(context_service):
    service, script, pages = context_service
    assert page_scene_conditions(pages[0]) == {**NIGHT, "atmosphere": ""}
    writer = ScriptWritingService(ComicRepository(service.repository.session))
    page = writer.update_manual_page_script(
        page_id=pages[0].id,
        scene_conditions={},
        **text_payload(pages[0]),
    )
    assert set(page_scene_conditions(page).values()) == {""}
    page.script_review_status = PageScriptReviewStatus.PASSED
    service.repository.session.commit()
    context = service._build_page_contexts(_context(service, script))[0]
    assert context["scene"]["lighting"] == ""
    assert context["scene"]["light_states"] == {}
    assert page_scene_conditions(pages[1])["lighting"] == "warm desk lamp"


def test_manual_binding_validation_and_empty_cast(context_service):
    service, script, pages = context_service
    session = service.repository.session
    writer = ScriptWritingService(ComicRepository(session))
    other_char = ProjectCharacter(
        project_id=script.project_id,
        character_key="other",
        name="Other",
        appearance="tall",
    )
    other_section = ScriptSection(
        script=script,
        section_no=2,
        page_start=3,
        page_end=3,
        writing_status=ScriptSectionWritingStatus.COMPLETED,
    )
    other_section_char = ScriptSectionCharacter(
        section=other_section, character=other_char
    )
    session.add_all([other_char, other_section, other_section_char])
    session.commit()
    original = [item.id for item in pages[0].visual_characters]

    for change, code in (
        ({"scene_id": 999999}, "script.scene_binding_invalid"),
        ({"scene_id": None}, "script.scene_binding_invalid"),
        (
            {"section_character_ids": [other_section_char.id]},
            "script.character_binding_invalid",
        ),
    ):
        with pytest.raises(AppError) as error:
            writer.update_manual_page_script(
                page_id=pages[0].id,
                **change,
                **text_payload(pages[0]),
            )
        assert error.value.code == code
        session.expire_all()
        assert [item.id for item in pages[0].visual_characters] == original

    saved = writer.update_manual_page_script(
        page_id=pages[0].id,
        section_character_ids=[],
        **{**text_payload(pages[0]), "visual_description": "空房间静物特写，无人物出场"},
    )
    assert saved.visual_characters == []


def test_manual_rebind_uses_other_project_scene_and_rejects_foreign_scene(
    context_service,
):
    service, script, pages = context_service
    session = service.repository.session
    room = ProjectScene(
        project_id=script.project_id,
        scene_key="library",
        name="Library",
        environment_details="fixed bookshelves",
        status=ApprovalStatus.APPROVED,
    )
    other_project = ComicProject(title="other")
    session.add_all([room, other_project])
    session.flush()
    foreign_scene = ProjectScene(
        project_id=other_project.id, scene_key="foreign", name="Foreign"
    )
    session.add(foreign_scene)
    session.commit()

    writer = ScriptWritingService(ComicRepository(session))
    with pytest.raises(AppError) as rejected:
        writer.update_manual_page_script(
            page_id=pages[0].id,
            scene_id=foreign_scene.id,
            **text_payload(pages[0]),
        )
    assert rejected.value.code == "script.scene_binding_invalid"

    saved = writer.update_manual_page_script(
        page_id=pages[0].id,
        scene_id=room.id,
        **text_payload(pages[0]),
    )
    assert saved.scene_id == room.id
    assert page_scene_conditions(saved)["lighting"] == "warm desk lamp"
    assert pages[1].scene_id != room.id


def test_api_forbids_explicit_null_but_accepts_empty_cast():
    payload = {
        name: "text"
        for name in (
            "visual_description",
            "composition",
            "temporary_state",
            "dialogue",
        )
    }
    for name in ("scene_id", "section_character_ids", "scene_conditions"):
        with pytest.raises(ValidationError):
            UpdatePageScriptRequest(expected_updated_at="2026-01-01T00:00:00Z", **payload, **{name: None})
    assert (
        UpdatePageScriptRequest(expected_updated_at="2026-01-01T00:00:00Z", **payload, section_character_ids=[]).section_character_ids
        == []
    )


@pytest.mark.asyncio
async def test_reviewer_reads_actual_rebinding_and_job_events(
    context_service, monkeypatch
):
    service, script, pages = context_service
    assign_page_conditions(service, pages)
    writer = ScriptWritingService(ComicRepository(service.repository.session))
    room = ProjectScene(
        project_id=script.project_id,
        scene_key="library",
        name="Library",
        environment_details="fixed shelves",
        status=ApprovalStatus.APPROVED,
    )
    service.repository.session.add(room)
    service.repository.session.commit()
    saved = writer.update_manual_page_script(
        page_id=pages[0].id,
        scene_id=room.id,
        scene_conditions=NIGHT,
        **text_payload(pages[0]),
    )

    class Reviewer:
        async def review_section_pages(self, **kwargs):
            assert room.scene_key in {
                scene["scene_key"] for scene in kwargs["section_scenes"]
            }
            assert kwargs["pages"][0]["scene_key"] == room.scene_key
            assert kwargs["pages"][0]["scene_conditions"] == NIGHT
            return {
                "passed": True,
                "reviews": [{"page_no": 1, "passed": True, "summary": "ok"}],
            }

    monkeypatch.setattr(
        "backend.services.script_writing_service.ScriptSupervisorAgent",
        lambda **kwargs: Reviewer(),
    )
    from backend.tests.job_test_helpers import run_script_review_job

    _script, job = writer.submit_review_job(expected_pages=review_preview(writer, script.id, [1]), script_id=script.id)
    final_job, events = await run_script_review_job(service.repository.session, job.id)
    assert final_job.status == JobStatus.SUCCEEDED
    updated = [
        event.data["page"]
        for event in events
        if event.type == "progress" and event.data.get("kind") == "page"
    ][-1]
    assert updated["scene_name"] == "Library" and updated["scene_conditions"] == NIGHT
    assert updated["character_bindings"][0]["name"] == "Alice"
    assert updated["script_source"] == "manual"
    refreshed = writer.repository.get_page(saved.id)
    assert refreshed is not None and refreshed.script_review_status == PageScriptReviewStatus.PASSED


def test_planning_reuses_explicit_scene_key_and_rejects_changed_identity(
    context_service,
):
    service, script, pages = context_service
    existing_scene = pages[0].bound_scene
    planner = ScriptPlanService(ComicRepository(service.repository.session))
    scene_catalog = [
        {
            "key": existing_scene.scene_key,
            "name": existing_scene.name,
            "description": existing_scene.environment_details,
        }
    ]
    project_characters = [
        {
            "character_key": "alice",
            "name": "Alice",
        }
    ]
    reused_scene = {
        "scene_key": existing_scene.scene_key,
        "name": existing_scene.name,
        "location_type": "interior",
        "environment_details": existing_scene.environment_details,
        "color_palette": "navy",
        "reference_subject_key": existing_scene.scene_key,
    }
    raw_sections = [
        {
            "section_no": index,
            "page_start": index,
            "page_end": index,
            "title": f"Section {index}",
            "description": "Repair",
            "page_plan": [
                {
                    "page_no": index,
                    "scene_key": existing_scene.scene_key,
                    "beat": f"Beat {index}",
                }
            ],
            "scenes": [dict(reused_scene)],
            "characters": [
                {
                    "character_key": "alice",
                    "name": "Alice",
                    "section_role": "mechanic",
                }
            ],
        }
        for index in (1, 2)
    ]
    normalized = planner.normalize_and_validate_ai_plan(
        raw_sections=raw_sections,
        total_pages=2,
        project_characters=project_characters,
        scene_catalog=scene_catalog,
    )
    _, persisted_sections = planner.persist_ai_section_plan(
        script_id=script.id, normalized_sections=normalized
    )
    assert persisted_sections[0].scenes[0].id == existing_scene.id

    # 引用未知 catalog key 失败
    bad_ref = [
        raw_sections[0],
        {
            **raw_sections[1],
            "scenes": [{**reused_scene, "reference_subject_key": "unknown"}],
        },
    ]
    with pytest.raises(ValueError):
        planner.normalize_and_validate_ai_plan(
            raw_sections=bad_ref,
            total_pages=2,
            project_characters=project_characters,
            scene_catalog=scene_catalog,
        )

    # 同 key 跨分段修改地点定义失败
    new_place = {
        **reused_scene,
        "scene_key": "fixed_room",
        "reference_subject_key": None,
    }
    changed = [
        {
            **raw_sections[0],
            "page_plan": [{"page_no": 1, "scene_key": "fixed_room", "beat": "Beat 1"}],
            "scenes": [new_place],
        },
        {
            **raw_sections[1],
            "page_plan": [{"page_no": 2, "scene_key": "fixed_room", "beat": "Beat 2"}],
            "scenes": [{**new_place, "environment_details": "changed layout"}],
        },
    ]
    with pytest.raises(ValueError, match="definition changed"):
        planner.normalize_and_validate_ai_plan(
            raw_sections=changed,
            total_pages=2,
            project_characters=project_characters,
            scene_catalog=scene_catalog,
        )


def test_http_queries_and_edits_share_names_and_preserve_omitted_fields(
    context_service,
):
    import backend.api.image_generation as generation_api
    import backend.api.scripts as scripts_api
    from backend.db.session import get_session

    service, script, pages = context_service
    assign_page_conditions(service, pages)
    factory = sessionmaker(bind=service.repository.session.bind)

    def override_session():
        with factory() as session:
            yield session

    app = FastAPI()
    from backend.tests.job_test_helpers import isolated_resource_router
    isolated_resource_router(app)
    app.include_router(scripts_api.router)
    app.include_router(generation_api.router)
    app.dependency_overrides[get_session] = override_session
    with TestClient(app) as client:
        url = f"/api/scripts/pages/{pages[0].id}"
        result = client.put(
            url, json={"expected_updated_at": pages[0].updated_at.isoformat(), **text_payload(pages[0]), "scene_conditions": NIGHT}
        )
        assert result.status_code == 200
        page = result.json()
        assert page["scene_conditions"] == NIGHT
        assert page["script_review_status"] == "unreviewed"
        assert page["character_bindings"][0]["name"] == "Alice"
        assert page["scene_name"] == "Old workshop"

        stale = client.put(url, json={"expected_updated_at": pages[0].updated_at.isoformat(), **text_payload(pages[0])})
        assert stale.status_code == 409
        saved = client.put(url, json={"expected_updated_at": page["updated_at"], **text_payload(pages[0])})
        assert saved.status_code == 200 and saved.json()["scene_conditions"] == NIGHT
        assert saved.json()["character_bindings"] == page["character_bindings"]

        rejected = client.put(
            url, json={"expected_updated_at": saved.json()["updated_at"], **text_payload(pages[0]), "scene_id": 999999}
        )
        assert (
            rejected.status_code == 422
            and rejected.json()["detail"]["code"] == "script.scene_binding_invalid"
        )

        listed = client.get(f"/api/scripts/{script.id}/pages").json()["items"]
        assert (
            listed[0]["scene_name"] == page["scene_name"]
            and listed[0]["scene_conditions"] == NIGHT
        )

        generation = client.get(f"/api/image-generation/scripts/{script.id}/pages")
        assert generation.status_code == 200 and len(generation.json()["items"]) == 2
