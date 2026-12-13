"""ImageSpec 编译、过期原因、人工编辑锁定与重置恢复测试。"""

from __future__ import annotations

from io import BytesIO

from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.db.base import Base
from backend.i18n.errors import AppError
from backend.models.comic import (
    ComicImage,
    ComicPage,
    ComicProject,
    ComicScript,
    ConversationSession,
    ImageSpec,
    OutfitVariant,
    OutlineVersion,
    ProjectCharacter,
    ProjectProp,
    ProjectScene,
    ScriptSection,
    ScriptSectionCharacter,
    StoredObject,
    VisualAsset,
)
from backend.models.enums import (
    ApprovalStatus,
    ComicPageStatus,
    ImagePromptType,
    ImageSpecSource,
    ImageSpecStaleReason,
    JobStatus,
    OutlineVersionStatus,
    PageScriptReviewStatus,
    ScriptPlanStatus,
    ScriptSectionWritingStatus,
    SessionPurpose,
    VisualAssetRole,
    VisualAssetSource,
    VisualEntityType,
)
from backend.repositories.comic_repository import ComicRepository
from backend.repositories.image_spec_repository import ImageSpecRepository
from backend.services.image_spec_service import ImageSpecService
from backend.services.script_writing_service import ScriptWritingService
from backend.storage import get_object_store
from backend.storage.ingest import ImageIngestService
from backend.tests.job_test_helpers import compile_specs_via_job


def _tiny_png(color: tuple[int, int, int] = (40, 70, 100)) -> bytes:
    buf = BytesIO()
    Image.new("RGB", (16, 16), color).save(buf, format="PNG")
    return buf.getvalue()


class FakeShotPlannerAgent:
    VERSION = "test"

    def __init__(self, **_kwargs):
        pass

    async def translate_prompt_components(self, components, _language):
        return dict(components)

    async def plan(self, *, snapshot, **_kwargs):
        return {
            "camera": {
                "shot_type": "medium shot",
                "angle": "eye level",
                "lens_mm": 50,
            },
            "subjects": [
                {
                    "character_key": character["character_key"],
                    "action": "checks the generator",
                    "pose": "leaning forward",
                    "expression": "focused",
                    "gaze": "generator",
                    "orientation": "three-quarter view",
                    "region": {
                        "x": 0.1,
                        "y": 0.1,
                        "width": 0.5,
                        "height": 0.8,
                    },
                    "depth_order": 1,
                    "control_requirements": [],
                }
                for character in snapshot["characters"]
            ],
            "scene": {
                "framing_notes": "generator remains behind Alice",
                "focal_point": "Alice and the generator",
                "negative_space": "upper right",
                "control_requirements": [],
            },
            "render_text": False,
        }


def _session():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine, future=True)()


def _seed_project(session):
    project = ComicProject(title="Consistency")
    conversation = ConversationSession(
        project=project,
        thread_id="thread-1",
        purpose=SessionPurpose.OUTLINE,
    )
    outline = OutlineVersion(
        project=project,
        session=conversation,
        version_no=1,
        content="Alice repairs an old generator.",
        status=OutlineVersionStatus.ACTIVE,
    )
    project_character = ProjectCharacter(
        project=project,
        character_key="alice",
        name="Alice",
        role="mechanic",
        appearance="amber eyes and a small left-eyebrow scar",
        negative_constraints="never change eye color",
        default_hairstyle="short black bob",
        default_clothing="work shirt",
    )
    scene = ProjectScene(
        project=project,
        scene_key="workshop",
        name="Old workshop",
        location_type="interior",
        environment_details="dense shelves and a rusted generator",
        color_palette="navy, amber",
        landmarks=["arched east window"],
        spatial_relations={"generator": "below_window"},
        camera_presets=[],
        negative_constraints="no extra windows",
        status=ApprovalStatus.APPROVED,
    )
    prop = ProjectProp(
        project=project,
        prop_key="brass_key",
        name="Brass key",
        description="small brass key",
        negative_constraints="",
        status=ApprovalStatus.APPROVED,
    )
    script = ComicScript(
        project=project,
        outline_version=outline,
        title="Episode 1",
        total_pages=2,
        plan_status=ScriptPlanStatus.CONFIRMED,
    )
    section = ScriptSection(
        script=script,
        section_no=1,
        page_start=1,
        page_end=2,
        title="Repair",
        description="Repair the generator",
        writing_status=ScriptSectionWritingStatus.COMPLETED,
    )
    section.scenes.append(scene)
    session.add_all([project, project_character, scene, prop, script, section])
    session.flush()

    outfit = OutfitVariant(
        project_id=project.id,
        character_id=project_character.id,
        key="repair_coat",
        version=1,
        name="Repair coat",
        garment_components=["navy repair coat"],
        layer_order=["shirt", "coat"],
        colors=["navy", "brass"],
        materials=["canvas"],
        patterns=[],
        accessories=["red tool belt"],
        trigger_tokens=["repair_coat_v1"],
        negative_constraints="no red coat",
        status=ApprovalStatus.APPROVED,
    )
    session.add(outfit)
    session.flush()
    section_character = ScriptSectionCharacter(
        section=section,
        character=project_character,
        outfit_variant=outfit,
        section_role="mechanic",
        current_hairstyle="short black bob",
        current_clothing="free text that must not override the outfit",
        current_accessories="red tool belt",
        current_state="alert",
        negative_constraints="keep the eyebrow scar",
    )
    pages = [
        ComicPage(
            project=project,
            script=script,
            section=section,
            planned_scene=scene,
            bound_scene=scene,
            plan_beat=f"Repair step {page_no}",
            page_no=page_no,
            summary=f"Repair step {page_no}",
            characters="Alice",
            clothing="repair coat",
            scene="workshop",
            composition="medium shot",
            character_action="checks the generator",
            dialogue="No text",
            scene_conditions={
                "time_of_day": "night",
                "weather": "rain",
                "lighting": "warm desk lamp",
                "atmosphere": "",
            },
            status=ComicPageStatus.SCRIPT_READY,
            script_review_status=PageScriptReviewStatus.PASSED,
        )
        for page_no in (1, 2)
    ]
    for page in pages:
        page.visual_characters.append(section_character)
    session.add_all([section_character, *pages])
    session.flush()

    ingest = ImageIngestService(session, get_object_store())

    def add_asset(
        entity_type: VisualEntityType,
        role: VisualAssetRole,
        color: tuple[int, int, int],
        *,
        character_id: int | None = None,
        scene_id: int | None = None,
        prop_id: int | None = None,
        outfit_variant_id: int | None = None,
    ) -> None:
        ingested = ingest.ingest(_tiny_png(color))
        session.add(
            VisualAsset(
                project_id=project.id,
                entity_type=entity_type,
                character_id=character_id,
                scene_id=scene_id,
                prop_id=prop_id,
                outfit_variant_id=outfit_variant_id,
                role=role,
                object_id=ingested.stored_object.id,
                mime_type=ingested.content_type,
                sha256=ingested.sha256,
                width=ingested.width,
                height=ingested.height,
                version=1,
                status=ApprovalStatus.APPROVED,
                source=VisualAssetSource.UPLOAD,
            )
        )

    add_asset(
        VisualEntityType.CHARACTER,
        VisualAssetRole.IDENTITY_FACE,
        (20, 40, 80),
        character_id=project_character.id,
    )
    add_asset(
        VisualEntityType.CHARACTER,
        VisualAssetRole.IDENTITY_FULL_BODY,
        (30, 60, 90),
        character_id=project_character.id,
        outfit_variant_id=outfit.id,
    )
    add_asset(
        VisualEntityType.SCENE,
        VisualAssetRole.SCENE_MASTER,
        (40, 80, 100),
        scene_id=scene.id,
    )
    add_asset(
        VisualEntityType.PROP,
        VisualAssetRole.PROP_REFERENCE,
        (50, 100, 110),
        prop_id=prop.id,
    )
    session.commit()
    return script, pages


def test_manual_page_edit_preserves_scene_and_character_bindings() -> None:
    session = _session()
    _script, pages = _seed_project(session)
    original = pages[0]
    original_scene_id = original.scene_id
    original_character_ids = [item.id for item in original.visual_characters]

    updated = ScriptWritingService(ComicRepository(session)).update_manual_page_script(
        page_id=original.id,
        summary="Updated repair step",
        characters=original.characters,
        clothing=original.clothing,
        scene=original.scene,
        composition=original.composition,
        character_action=original.character_action,
        dialogue=original.dialogue,
    )

    assert updated.scene_id == original_scene_id
    assert [item.id for item in updated.visual_characters] == original_character_ids
    assert updated.script_review_status == PageScriptReviewStatus.UNREVIEWED


def test_manual_page_edit_clears_stale_selection_but_preserves_candidate() -> None:
    session = _session()
    _script, pages = _seed_project(session)
    original = pages[0]
    stored = StoredObject(
        key="images/00/selected.png",
        sha256="0" * 64,
        size=10,
        content_type="image/png",
    )
    session.add(stored)
    session.flush()
    candidate = ComicImage(
        page=original,
        object_id=stored.id,
        seed=123,
        is_selected=True,
    )
    session.add(candidate)
    session.flush()
    original.selected_image_id = candidate.id
    session.commit()

    updated = ScriptWritingService(ComicRepository(session)).update_manual_page_script(
        page_id=original.id,
        summary="A revised repair step",
        characters=original.characters,
        clothing=original.clothing,
        scene=original.scene,
        composition=original.composition,
        character_action=original.character_action,
        dialogue=original.dialogue,
    )

    assert updated.selected_image_id is None
    assert session.get(ComicImage, candidate.id) is candidate
    assert candidate.is_selected is False


def test_image_spec_compile_rejects_manually_edited_unreviewed_page() -> None:
    session = _session()
    script, pages = _seed_project(session)
    original = pages[0]
    ScriptWritingService(ComicRepository(session)).update_manual_page_script(
        page_id=original.id,
        summary="A revised repair step",
        characters=original.characters,
        clothing=original.clothing,
        scene=original.scene,
        composition=original.composition,
        character_action=original.character_action,
        dialogue=original.dialogue,
    )

    with pytest.raises(AppError) as exc_info:
        ImageSpecService(ImageSpecRepository(session))._prepare_context(
            script_id=script.id,
            shot_planner_preset_id=None,
            negative_prompt_preset_id=None,
        )

    assert exc_info.value.code == "script.pages_not_reviewed"
    assert exc_info.value.status_code == 409
    assert exc_info.value.params == {"pages": "1"}


@pytest.mark.asyncio
async def test_full_compile_generates_three_prompt_specs_from_shared_visual_truth(
    monkeypatch,
) -> None:
    monkeypatch.setattr(
        "backend.services.image_spec_service.ShotPlannerAgent",
        FakeShotPlannerAgent,
    )
    session = _session()
    script, pages = _seed_project(session)
    service = ImageSpecService(ImageSpecRepository(session))

    compilation, final_job, events = await compile_specs_via_job(
        service,
        script_id=script.id,
        shot_planner_preset_id=None,
        negative_prompt_preset_id=None,
        concurrency=2,
    )

    assert final_job.status == JobStatus.SUCCEEDED
    assert compilation.total_specs == 6
    assert compilation.completed_specs == 6
    specs = service.list_script_specs(script_id=script.id)
    assert len(specs) == 6
    assert all(item["source"] == ImageSpecSource.COMPILED.value for item in specs)
    page_two_specs = [item for item in specs if item["page_no"] == 2]
    tag_spec = next(item for item in page_two_specs if item["prompt_type"] == "tag")
    natural_spec = next(
        item for item in page_two_specs if item["prompt_type"] == "natural_language"
    )
    hybrid_spec = next(item for item in page_two_specs if item["prompt_type"] == "hybrid")

    assert "free text that must not override" not in tag_spec["positive_prompt"]
    assert "navy repair coat" in tag_spec["positive_prompt"]
    assert "holding brass_key" not in tag_spec["positive_prompt"]
    assert "warm desk lamp" in tag_spec["positive_prompt"]
    assert "never change eye color" in tag_spec["negative_prompt"]
    assert "no red coat" in tag_spec["negative_prompt"]
    assert "no extra windows" in tag_spec["negative_prompt"]
    assert "lora" not in tag_spec["required_capabilities"]
    assert tag_spec["spec"]["subjects"][0]["props"] == []
    assert hybrid_spec["positive_prompt"] == (
        f"{natural_spec['positive_prompt']}\n{tag_spec['positive_prompt']}"
    )
    assert len({item["shot_plan_id"] for item in page_two_specs}) == 1
    assert (
        tag_spec["spec"]["reference_plan"]
        == natural_spec["spec"]["reference_plan"]
        == hybrid_spec["spec"]["reference_plan"]
    )
    assert "style" not in tag_spec["spec"]
    session.refresh(pages[0])
    assert pages[0].status == ComicPageStatus.SPEC_READY

    shot_plans = {
        plan.page.page_no: plan.context
        for plan in [session.get(ImageSpec, item["id"]).shot_plan for item in specs]
    }
    assert shot_plans[1]["page_script"]["summary"] == pages[0].summary
    assert shot_plans[1]["characters"][0]["identity"] == shot_plans[2]["characters"][0]["identity"]
    assert shot_plans[2]["characters"][0]["held_props"] == []
    assert not {"continuity", "continuity_progress"} & {
        ev.data.get("kind") for ev in events
    }
    assert all(
        "amber eyes and a small left-eyebrow scar" in item["positive_prompt"]
        for item in specs
    )


@pytest.mark.asyncio
async def test_spec_list_reports_current_pages_and_stale_reasons(monkeypatch) -> None:
    """就绪度读取实时来源，页面修改只使本页失效，历史提示词保持不变。"""

    monkeypatch.setattr(
        "backend.services.image_spec_service.ShotPlannerAgent", FakeShotPlannerAgent
    )
    session = _session()
    script, pages = _seed_project(session)
    service = ImageSpecService(ImageSpecRepository(session))
    _compilation, final_job, _events = await compile_specs_via_job(
        service,
        script_id=script.id,
        shot_planner_preset_id=None,
        negative_prompt_preset_id=None,
    )
    assert final_job.status == JobStatus.SUCCEEDED
    original = service.list_script_specs(script_id=script.id)
    assert len(original) == 6
    assert all(not item["spec_stale"] and not item["stale_reasons"] for item in original)
    pages[0].summary += " revised"
    session.commit()
    updated = service.list_script_specs(script_id=script.id)
    assert all(item["spec_stale"] for item in updated if item["page_id"] == pages[0].id)
    assert all(not item["spec_stale"] for item in updated if item["page_id"] == pages[1].id)
    assert all(
        ImageSpecStaleReason.PAGE_SCRIPT_CHANGED in item["stale_reasons"]
        for item in updated
        if item["page_id"] == pages[0].id
    )
    asset = session.scalar(
        select(VisualAsset).where(VisualAsset.role == VisualAssetRole.IDENTITY_FACE)
    )
    asset.version += 1
    session.commit()
    updated = service.list_script_specs(script_id=script.id)
    assert all(
        ImageSpecStaleReason.CHARACTER_INPUTS_CHANGED in item["stale_reasons"]
        for item in updated
    )
    pages[0].bound_scene.status = ApprovalStatus.DRAFT
    session.commit()
    updated = service.list_script_specs(script_id=script.id)
    assert all(
        ImageSpecStaleReason.SCENE_INPUTS_CHANGED in item["stale_reasons"]
        for item in updated
    )
    for item in updated:
        spec = session.get(ImageSpec, item["id"])
        spec.source_hash = "old-rules"
    session.commit()
    updated = service.list_script_specs(script_id=script.id)
    assert all(
        ImageSpecStaleReason.PROMPT_RULES_CHANGED in item["stale_reasons"]
        for item in updated
    )
    assert [
        (item["id"], item["positive_prompt"], item["shot_plan_id"]) for item in updated
    ] == [
        (item["id"], item["positive_prompt"], item["shot_plan_id"]) for item in original
    ]


def test_reference_changes_stale_source_hash() -> None:
    session = _session()
    script, pages = _seed_project(session)
    service = ImageSpecService(ImageSpecRepository(session))
    initial = service.current_page_context_source_hash(script.id)

    character_asset = session.scalar(
        select(VisualAsset).where(VisualAsset.role == VisualAssetRole.IDENTITY_FACE)
    )
    character_asset.version += 1
    session.commit()
    revised = service.current_page_context_source_hash(script.id)
    assert revised != initial
    character_asset.status = ApprovalStatus.DRAFT
    session.commit()
    revoked = service.current_page_context_source_hash(script.id)
    assert revoked != revised
    character_asset.status = ApprovalStatus.APPROVED
    session.commit()
    assert service.current_page_context_source_hash(script.id) == revised

    other_scene = ProjectScene(
        project_id=script.project_id,
        scene_key="catalog_room",
        name="Catalog room",
        environment_details="round skylight",
        status=ApprovalStatus.APPROVED,
    )
    session.add(other_scene)
    session.flush()
    pages[0].bound_scene = other_scene
    session.commit()
    bound = service.current_page_context_source_hash(script.id)
    assert bound != revised
    other_scene.environment_details = "square skylight"
    session.commit()
    assert service.current_page_context_source_hash(script.id) != bound


def test_asset_metadata_clothing_and_subject_association_are_part_of_source_hash() -> None:
    session = _session()
    script, pages = _seed_project(session)
    service = ImageSpecService(ImageSpecRepository(session))
    asset = session.scalar(
        select(VisualAsset).where(VisualAsset.role == VisualAssetRole.IDENTITY_FACE)
    )
    stored = StoredObject(
        key="images/11/independent-original.webp",
        sha256="1" * 64,
        size=128,
        content_type="image/webp",
    )
    session.add(stored)
    session.commit()
    previous = service.current_page_context_source_hash(script.id)
    for field, value in [
        ("outfit_variant_id", pages[0].visual_characters[0].outfit_variant_id),
        ("mime_type", "image/webp"),
        ("width", 240),
        ("height", 360),
        ("object_id", stored.id),
    ]:
        setattr(asset, field, value)
        session.commit()
        current = service.current_page_context_source_hash(script.id)
        assert current != previous
        previous = current


@pytest.mark.asyncio
async def test_partial_shot_plans_are_persisted_and_next_compile_resumes(
    monkeypatch,
) -> None:
    class PartialShotPlanner(FakeShotPlannerAgent):
        async def plan(self, *, page, **kwargs):
            if page["page_no"] == 2:
                raise ValueError("simulated page two planning failure")
            return await super().plan(**kwargs)

    class CountingShotPlanner(FakeShotPlannerAgent):
        calls: list[int] = []

        async def plan(self, *, page, **kwargs):
            type(self).calls.append(page["page_no"])
            return await super().plan(**kwargs)

    monkeypatch.setattr(
        "backend.services.image_spec_service.ShotPlannerAgent",
        PartialShotPlanner,
    )
    session = _session()
    script, _pages = _seed_project(session)
    service = ImageSpecService(ImageSpecRepository(session))

    _first_comp, first_job, first_events = await compile_specs_via_job(
        service,
        script_id=script.id,
        shot_planner_preset_id=None,
        negative_prompt_preset_id=None,
        concurrency=2,
    )
    assert first_job.status == JobStatus.FAILED
    assert first_job.error_code == "image_spec.shot_plan_invalid"
    assert len(service.list_script_specs(script_id=script.id)) == 3
    first_attempt = service.list_image_spec_compilations(script.id)[0]
    assert first_attempt["status"] == "failed"
    assert first_attempt["error_message"] is None
    assert first_attempt["completed_pages"] == 1
    assert [item["page_no"] for item in first_attempt["failed_pages"]] == [2]
    assert any(
        ev.type == "progress" and ev.data.get("kind") == "page_error"
        for ev in first_events
    )

    monkeypatch.setattr(
        "backend.services.image_spec_service.ShotPlannerAgent",
        CountingShotPlanner,
    )
    _second_comp, second_job, second_events = await compile_specs_via_job(
        service,
        script_id=script.id,
        shot_planner_preset_id=None,
        negative_prompt_preset_id=None,
        concurrency=2,
    )

    assert second_job.status == JobStatus.SUCCEEDED
    assert CountingShotPlanner.calls == [2]
    assert any(
        ev.type == "progress"
        and ev.data.get("kind") == "resume"
        and ev.data.get("reused_page_nos") == [1]
        for ev in second_events
    )
    assert len(service.list_script_specs(script_id=script.id)) == 6
    assert service.list_image_spec_compilations(script.id)[0]["status"] == "succeeded"


@pytest.mark.asyncio
async def test_unchanged_inputs_reuse_prepared_prompts_without_replanning(
    monkeypatch,
) -> None:
    class CountingShotPlanner(FakeShotPlannerAgent):
        calls: list[int] = []

        async def plan(self, *, page, **kwargs):
            type(self).calls.append(page["page_no"])
            return await super().plan(**kwargs)

    monkeypatch.setattr(
        "backend.services.image_spec_service.ShotPlannerAgent",
        CountingShotPlanner,
    )
    session = _session()
    script, _pages = _seed_project(session)
    service = ImageSpecService(ImageSpecRepository(session))

    _c1, j1, _e1 = await compile_specs_via_job(
        service,
        script_id=script.id,
        shot_planner_preset_id=None,
        negative_prompt_preset_id=None,
    )
    assert j1.status == JobStatus.SUCCEEDED
    assert sorted(CountingShotPlanner.calls) == [1, 2]
    CountingShotPlanner.calls.clear()

    _c2, j2, second_events = await compile_specs_via_job(
        service,
        script_id=script.id,
        shot_planner_preset_id=None,
        negative_prompt_preset_id=None,
    )

    assert j2.status == JobStatus.SUCCEEDED
    assert CountingShotPlanner.calls == []
    page_done_events = [
        ev.data
        for ev in second_events
        if ev.type == "progress" and ev.data.get("kind") == "page_done"
    ]
    assert page_done_events == []
    resume = next(
        ev.data
        for ev in second_events
        if ev.type == "progress" and ev.data.get("kind") == "resume"
    )
    assert resume["completed_specs"] == 6


@pytest.mark.parametrize("kind", ["outfit", "scene"])
def test_retiring_selected_settings_invalidates_source_hash_without_removing_images(
    kind,
):
    from backend.repositories.visual_settings_repository import VisualSettingsRepository
    from backend.services.visual_settings_service import VisualSettingsService

    session = _session()
    script, pages = _seed_project(session)
    spec_service = ImageSpecService(ImageSpecRepository(session))
    previous = spec_service.current_page_context_source_hash(script.id)
    asset_ids = list(session.scalars(select(VisualAsset.id)))
    visual_service = VisualSettingsService(VisualSettingsRepository(session))
    if kind == "outfit":
        outfit = session.scalar(select(OutfitVariant))
        visual_service.set_outfit_status(
            outfit_id=outfit.id, status=ApprovalStatus.ARCHIVED
        )
    else:
        scene = session.scalar(select(ProjectScene))
        visual_service.set_scene_status(
            scene_id=scene.id, status=ApprovalStatus.ARCHIVED
        )
    assert spec_service.current_page_context_source_hash(script.id) != previous
    assert list(session.scalars(select(VisualAsset.id))) == asset_ids
    assert all(page.bound_scene is not None and page.visual_characters for page in pages)
    session.close()


@pytest.mark.asyncio
async def test_manual_image_spec_edit_saves_manual_source_and_validates_references(
    monkeypatch,
) -> None:
    monkeypatch.setattr(
        "backend.services.image_spec_service.ShotPlannerAgent", FakeShotPlannerAgent
    )
    session = _session()
    script, pages = _seed_project(session)
    service = ImageSpecService(ImageSpecRepository(session))
    _comp, job, _events = await compile_specs_via_job(
        service,
        script_id=script.id,
        shot_planner_preset_id=None,
        negative_prompt_preset_id=None,
    )
    assert job.status == JobStatus.SUCCEEDED

    nl_spec = next(
        item
        for item in service.list_script_specs(
            script_id=script.id, prompt_type=ImagePromptType.NATURAL_LANGUAGE
        )
        if item["page_id"] == pages[0].id
    )
    face_asset = session.scalar(
        select(VisualAsset).where(VisualAsset.role == VisualAssetRole.IDENTITY_FACE)
    )
    scene_asset = session.scalar(
        select(VisualAsset).where(VisualAsset.role == VisualAssetRole.SCENE_MASTER)
    )

    edited = service.update_image_spec(
        spec_id=nl_spec["id"],
        positive_prompt="Hand-crafted lighting and focus on Alice.",
        negative_prompt="Avoid lens flare.",
        reference_asset_ids=[scene_asset.id, face_asset.id],
    )
    assert edited["id"] != nl_spec["id"]
    assert edited["source"] == ImageSpecSource.MANUAL.value
    assert edited["positive_prompt"] == "Hand-crafted lighting and focus on Alice."
    assert edited["negative_prompt"] == "Avoid lens flare."
    assert edited["spec"]["reference_plan"]["selector_version"] == "manual"
    assert [
        item["asset_id"] for item in edited["spec"]["reference_plan"]["items"]
    ] == [scene_asset.id, face_asset.id]
    assert "reference_image" in edited["required_capabilities"]
    assert edited["spec_stale"] is False

    cleared = service.update_image_spec(
        spec_id=edited["id"],
        positive_prompt="Text only override.",
        negative_prompt="",
        reference_asset_ids=[],
    )
    assert cleared["spec"]["reference_plan"]["items"] == []
    assert "reference_image" not in cleared["required_capabilities"]

    with pytest.raises(AppError) as empty_err:
        service.update_image_spec(spec_id=cleared["id"], positive_prompt="   ")
    assert empty_err.value.code == "image_spec.prompt_invalid"
    assert empty_err.value.status_code == 422

    # 未审批或跨项目参考图被拒绝
    face_asset.status = ApprovalStatus.DRAFT
    session.commit()
    with pytest.raises(AppError) as asset_err:
        service.update_image_spec(
            spec_id=cleared["id"],
            positive_prompt="Valid prompt",
            reference_asset_ids=[face_asset.id],
        )
    assert asset_err.value.code == "image_spec.asset_invalid"
    assert asset_err.value.status_code == 422


@pytest.mark.asyncio
async def test_recompile_protects_manual_specs_unless_overwrite_manual_is_true(
    monkeypatch,
) -> None:
    planned_pages: list[int] = []

    class TrackingPlanner(FakeShotPlannerAgent):
        async def plan(self, *, page, **kwargs):
            planned_pages.append(page["page_no"])
            return await super().plan(**kwargs)

    monkeypatch.setattr(
        "backend.services.image_spec_service.ShotPlannerAgent", TrackingPlanner
    )
    session = _session()
    script, pages = _seed_project(session)
    service = ImageSpecService(ImageSpecRepository(session))

    _comp1, job1, _ = await compile_specs_via_job(
        service,
        script_id=script.id,
        shot_planner_preset_id=None,
        negative_prompt_preset_id=None,
    )
    assert job1.status == JobStatus.SUCCEEDED

    # 第 1 页只手工修改 natural_language；第 2 页三类全部手工锁定
    all_specs = service.list_script_specs(script_id=script.id)
    p1_nl = next(
        s
        for s in all_specs
        if s["page_no"] == 1 and s["prompt_type"] == ImagePromptType.NATURAL_LANGUAGE.value
    )
    p1_manual = service.update_image_spec(
        spec_id=p1_nl["id"],
        positive_prompt="Manual page 1 NL",
        negative_prompt="Manual neg 1",
    )
    p2_manual_ids: dict[str, int] = {}
    for spec in [s for s in all_specs if s["page_no"] == 2]:
        saved = service.update_image_spec(
            spec_id=spec["id"],
            positive_prompt=f"Manual page 2 {spec['prompt_type']}",
        )
        p2_manual_ids[spec["prompt_type"]] = saved["id"]

    # 两页脚本都变更，触发自动编译过期
    pages[0].summary = "Updated page 1 summary"
    pages[1].summary = "Updated page 2 summary"
    session.commit()
    planned_pages.clear()

    # 默认 overwrite_manual=False：第 2 页整页跳过，第 1 页仅重编未手工编辑的 tag/hybrid
    _comp2, job2, _ = await compile_specs_via_job(
        service,
        script_id=script.id,
        shot_planner_preset_id=None,
        negative_prompt_preset_id=None,
        overwrite_manual=False,
    )
    assert job2.status == JobStatus.SUCCEEDED
    assert planned_pages == [1]

    after_protected = service.list_script_specs(script_id=script.id)
    by_key = {(s["page_no"], s["prompt_type"]): s for s in after_protected}
    assert by_key[(1, "natural_language")]["id"] == p1_manual["id"]
    assert by_key[(1, "natural_language")]["source"] == ImageSpecSource.MANUAL.value
    assert by_key[(1, "tag")]["source"] == ImageSpecSource.COMPILED.value
    assert by_key[(1, "hybrid")]["source"] == ImageSpecSource.COMPILED.value
    for ptype, expected_id in p2_manual_ids.items():
        assert by_key[(2, ptype)]["id"] == expected_id
        assert by_key[(2, ptype)]["source"] == ImageSpecSource.MANUAL.value

    # 显式 overwrite_manual=True：强制覆盖全部手工规格为 compiled；
    # 第 1 页已在上一轮更新过 ShotPlan 因此直接复用镜头计划，第 2 页重新规划并覆盖。
    planned_pages.clear()
    _comp3, job3, _ = await compile_specs_via_job(
        service,
        script_id=script.id,
        shot_planner_preset_id=None,
        negative_prompt_preset_id=None,
        overwrite_manual=True,
    )
    assert job3.status == JobStatus.SUCCEEDED
    assert planned_pages == [2]
    after_overwrite = service.list_script_specs(script_id=script.id)
    assert all(
        item["source"] == ImageSpecSource.COMPILED.value for item in after_overwrite
    )

    # 页面脚本未变但人工改过某页规格时，overwrite_manual=True 仍必须覆盖该手工规格（不能被 resume_existing 跳过）
    p1_fresh = next(
        s
        for s in after_overwrite
        if s["page_no"] == 1
        and s["prompt_type"] == ImagePromptType.NATURAL_LANGUAGE.value
    )
    service.update_image_spec(
        spec_id=p1_fresh["id"],
        positive_prompt="Manual edit on unchanged page",
    )
    _comp4, job4, _ = await compile_specs_via_job(
        service,
        script_id=script.id,
        shot_planner_preset_id=None,
        negative_prompt_preset_id=None,
        resume_existing=True,
        overwrite_manual=True,
    )
    assert job4.status == JobStatus.SUCCEEDED
    after_unchanged_overwrite = service.list_script_specs(script_id=script.id)
    assert all(
        item["source"] == ImageSpecSource.COMPILED.value
        for item in after_unchanged_overwrite
    )


@pytest.mark.asyncio
async def test_reset_image_spec_restores_latest_compiled_version_via_api(
    monkeypatch,
) -> None:
    import backend.api.image_specs as image_specs_api
    from backend.db.session import get_session

    monkeypatch.setattr(
        "backend.services.image_spec_service.ShotPlannerAgent", FakeShotPlannerAgent
    )
    session = _session()
    script, pages = _seed_project(session)
    service = ImageSpecService(ImageSpecRepository(session))
    _comp, job, _ = await compile_specs_via_job(
        service,
        script_id=script.id,
        shot_planner_preset_id=None,
        negative_prompt_preset_id=None,
    )
    assert job.status == JobStatus.SUCCEEDED

    def override_session():
        yield session

    app = FastAPI()
    app.include_router(image_specs_api.router)
    app.dependency_overrides[get_session] = override_session

    with TestClient(app) as client:
        listed = client.get(f"/api/image-specs/scripts/{script.id}")
        assert listed.status_code == 200
        original = next(
            item
            for item in listed.json()
            if item["page_id"] == pages[0].id
            and item["prompt_type"] == ImagePromptType.NATURAL_LANGUAGE.value
        )
        assert original["source"] == "compiled"

        edited = client.put(
            f"/api/image-specs/{original['id']}",
            json={
                "positive_prompt": "Custom manual prompt",
                "negative_prompt": "Custom negative",
            },
        )
        assert edited.status_code == 200
        edited_body = edited.json()
        assert edited_body["source"] == "manual"
        assert edited_body["positive_prompt"] == "Custom manual prompt"

        restored = client.post(f"/api/image-specs/{edited_body['id']}/reset")
        assert restored.status_code == 200
        restored_body = restored.json()
        assert restored_body["source"] == "compiled"
        assert restored_body["positive_prompt"] == original["positive_prompt"]
        assert restored_body["negative_prompt"] == original["negative_prompt"]
        assert restored_body["id"] != edited_body["id"]

        # 对已恢复的 compiled 规格再次 reset 保持幂等
        idempotent = client.post(f"/api/image-specs/{restored_body['id']}/reset")
        assert idempotent.status_code == 200
        assert idempotent.json()["id"] == restored_body["id"]
