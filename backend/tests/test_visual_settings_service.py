"""画面设定服务层与项目级资产真值（场景、物品、服装造型、强类型参考原图）测试。"""

from __future__ import annotations

from io import BytesIO

import pytest
from PIL import Image
from sqlalchemy import create_engine, select
from sqlalchemy.exc import IntegrityError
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
    OutfitVariant,
    OutlineVersion,
    ProjectCharacter,
    ProjectProp,
    ProjectScene,
    ScriptSection,
    ScriptSectionCharacter,
    VisualAsset,
)
from backend.models.enums import (
    ApprovalStatus,
    CharacterVisualType,
    ComicPageStatus,
    OutlineVersionStatus,
    ScriptPlanStatus,
    SessionPurpose,
    VisualAssetRole,
    VisualAssetSource,
    VisualEntityType,
)
from backend.repositories.visual_settings_repository import VisualSettingsRepository
from backend.services.visual_settings_service import VisualSettingsService
from backend.storage import get_object_store
from backend.storage.ingest import ImageIngestService


def _png_bytes(color: tuple[int, int, int] = (40, 80, 120)) -> bytes:
    buf = BytesIO()
    Image.new("RGB", (16, 16), color).save(buf, format="PNG")
    return buf.getvalue()


def _session():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine, future=True)()


def _seed_script_context(session):
    project = ComicProject(title="Visual draft integration")
    conversation = ConversationSession(
        project=project,
        thread_id="visual-draft-thread",
        purpose=SessionPurpose.OUTLINE,
    )
    outline = OutlineVersion(
        project=project,
        session=conversation,
        version_no=1,
        content="林在雨夜进入旧车站。",
        status=OutlineVersionStatus.ACTIVE,
    )
    character = ProjectCharacter(
        project=project,
        character_key="lin",
        name="林",
        appearance="黑色短发，琥珀色眼睛",
        negative_constraints="不要改变眼睛颜色",
        default_hairstyle="黑色短发",
        default_clothing="深蓝风衣",
        default_accessories="银色怀表",
        default_color_palette="深蓝、银灰",
    )
    scene = ProjectScene(
        project=project,
        scene_key="old_station",
        name="旧车站",
        location_type="室内站台",
        environment_details="潮湿站台、旧木长椅和锈蚀站牌",
        color_palette="蓝灰、暗红",
        negative_constraints="不要增加现代电子屏",
        status=ApprovalStatus.DRAFT,
    )
    script = ComicScript(
        project=project,
        outline_version=outline,
        title="第一话",
        total_pages=4,
        plan_status=ScriptPlanStatus.CONFIRMED,
    )
    section = ScriptSection(
        script=script,
        section_no=1,
        page_start=1,
        page_end=2,
        title="抵达",
        description="林抵达旧车站。",
    )
    section.scenes.append(scene)
    section_character = ScriptSectionCharacter(
        section=section,
        character=character,
        section_role="调查者",
        current_hairstyle="黑色短发",
        current_clothing="深蓝风衣",
        current_accessories="银色怀表",
        current_state="轻微疲惫",
        emotion="警觉",
        temporary_changes="衣角被雨水打湿",
        negative_constraints="不要改变眼睛颜色",
    )
    session.add_all([project, character, scene, script, section, section_character])
    session.commit()
    return project, outline, character, scene, script, section, section_character


def test_asset_roles_and_owner_fks_are_validated_strictly() -> None:
    session = _session()
    project, _, character, scene, _, _, _ = _seed_script_context(session)
    service = VisualSettingsService(VisualSettingsRepository(session))

    with pytest.raises(AppError) as role_error:
        service.upload_asset(
            project_id=project.id,
            entity_type=VisualEntityType.CHARACTER,
            character_id=character.id,
            role=VisualAssetRole.SCENE_MASTER,
            content=_png_bytes(),
        )
    assert role_error.value.code == "reference.roles_invalid"

    with pytest.raises(AppError) as owner_error:
        service.upload_asset(
            project_id=project.id,
            entity_type=VisualEntityType.CHARACTER,
            character_id=character.id,
            scene_id=scene.id,
            role=VisualAssetRole.IDENTITY_FACE,
            content=_png_bytes(),
        )
    assert owner_error.value.code == "reference.owner_invalid"

    with pytest.raises(AppError) as missing_owner:
        service.upload_asset(
            project_id=project.id,
            entity_type=VisualEntityType.SCENE,
            role=VisualAssetRole.SCENE_MASTER,
            content=_png_bytes(),
        )
    assert missing_owner.value.code == "reference.owner_invalid"


def test_visual_asset_check_constraint_enforces_strong_owner_fk() -> None:
    session = _session()
    project, _, character, scene, _, _, _ = _seed_script_context(session)
    prop = ProjectProp(project=project, prop_key="watch", name="银色怀表")
    session.add(prop)
    session.commit()

    ingested = ImageIngestService(session, get_object_store()).ingest(_png_bytes())

    # character 类型缺少 character_id
    session.add(
        VisualAsset(
            project_id=project.id,
            entity_type=VisualEntityType.CHARACTER,
            role=VisualAssetRole.IDENTITY_FACE,
            object_id=ingested.stored_object.id,
            sha256=ingested.sha256,
            source=VisualAssetSource.UPLOAD,
        )
    )
    with pytest.raises(IntegrityError):
        session.commit()
    session.rollback()

    # scene 类型同时携带 character_id
    session.add(
        VisualAsset(
            project_id=project.id,
            entity_type=VisualEntityType.SCENE,
            character_id=character.id,
            scene_id=scene.id,
            role=VisualAssetRole.SCENE_MASTER,
            object_id=ingested.stored_object.id,
            sha256=ingested.sha256,
            source=VisualAssetSource.UPLOAD,
        )
    )
    with pytest.raises(IntegrityError):
        session.commit()
    session.rollback()

    # prop 类型携带正确的 prop_id 可以通过约束
    valid_prop_asset = VisualAsset(
        project_id=project.id,
        entity_type=VisualEntityType.PROP,
        prop_id=prop.id,
        role=VisualAssetRole.PROP_REFERENCE,
        object_id=ingested.stored_object.id,
        sha256=ingested.sha256,
        source=VisualAssetSource.UPLOAD,
    )
    session.add(valid_prop_asset)
    session.commit()
    assert valid_prop_asset.prop_id == prop.id


def test_derive_script_outfit_drafts_creates_reuses_and_preserves() -> None:
    session = _session()
    project, _, character, _, script, _, section_character = _seed_script_context(
        session
    )
    service = VisualSettingsService(VisualSettingsRepository(session))

    first = service.derive_script_outfit_drafts(
        project_id=project.id,
        section_characters=[section_character],
    )
    assert first.created_outfits == 1
    assert first.outfit_count == 1
    outfit = session.scalars(select(OutfitVariant)).one()
    session.refresh(section_character)
    assert outfit.status == ApprovalStatus.DRAFT
    assert outfit.character_id == character.id
    assert section_character.outfit_variant_id == outfit.id
    assert outfit.garment_components == ["深蓝风衣"]
    assert outfit.accessories == ["银色怀表"]
    assert outfit.colors == ["深蓝、银灰"]
    assert outfit.negative_constraints == "不要改变眼睛颜色"

    retry = service.derive_script_outfit_drafts(
        project_id=project.id,
        section_characters=[section_character],
    )
    assert retry.preserved_outfits == 1
    assert len(session.scalars(select(OutfitVariant)).all()) == 1

    # 仅存在湿污/握持位置等后缀修饰时，复用同一服装草稿
    second_section = ScriptSection(
        script=script,
        section_no=2,
        page_start=3,
        page_end=4,
        title="追踪",
        description="林继续在车站追踪线索。",
    )
    second_section_char = ScriptSectionCharacter(
        section=second_section,
        character=character,
        section_role="追踪者",
        current_clothing="深蓝风衣，衣角被雨水打湿并沾有灰尘",
        current_accessories="银色怀表（此时握在手中）",
        negative_constraints="不要显示追踪者正脸",
    )
    session.add_all([second_section, second_section_char])
    session.commit()

    second = service.derive_script_outfit_drafts(
        project_id=project.id,
        section_characters=[second_section_char],
    )
    assert second.reused_outfits == 1
    session.refresh(second_section_char)
    assert second_section_char.outfit_variant_id == outfit.id
    assert len(session.scalars(select(OutfitVariant)).all()) == 1


def test_derive_outfit_drafts_preserves_manual_binding_and_skips_empty_character() -> None:
    session = _session()
    project, _, character, _, script, section, section_character = _seed_script_context(
        session
    )
    manual_outfit = OutfitVariant(
        project_id=project.id,
        character_id=character.id,
        key="manual",
        version=1,
        name="人工确认造型",
        status=ApprovalStatus.APPROVED,
    )
    empty_character = ProjectCharacter(
        project=project,
        character_key="passerby",
        name="路人",
        appearance="普通中年人",
    )
    session.add_all([manual_outfit, empty_character])
    session.flush()
    section_character.outfit_variant_id = manual_outfit.id
    empty_section_char = ScriptSectionCharacter(
        section=section,
        character=empty_character,
        section_role="背景人物",
    )
    session.add(empty_section_char)
    session.commit()

    service = VisualSettingsService(VisualSettingsRepository(session))
    summary = service.derive_script_outfit_drafts(
        project_id=project.id,
        section_characters=[section_character, empty_section_char],
    )
    session.refresh(section_character)
    session.refresh(empty_section_char)
    assert summary.preserved_outfits == 1
    assert summary.skipped_characters == 1
    assert section_character.outfit_variant_id == manual_outfit.id
    assert empty_section_char.outfit_variant_id is None
    assert len(session.scalars(select(OutfitVariant)).all()) == 1


def test_project_scene_crud_approval_archive_and_in_use_protection() -> None:
    session = _session()
    project, _, _, linked_scene, script, section, _ = _seed_script_context(session)
    service = VisualSettingsService(VisualSettingsRepository(session))

    created = service.create_scene(
        project_id=project.id,
        scene_key="clock_tower",
        name="钟楼",
        location_type="室内塔楼",
        environment_details="木质齿轮与石墙",
        color_palette="暖铜、暗木",
        landmarks=["大型铜钟"],
        spatial_relations={"clock": "north wall"},
        camera_presets=["wide establishing"],
        negative_constraints="不要现代电灯",
    )
    assert created.status == ApprovalStatus.DRAFT
    assert created.approved_at is None

    with pytest.raises(AppError) as dup_error:
        service.create_scene(
            project_id=project.id,
            scene_key="clock_tower",
            name="重复钟楼",
        )
    assert dup_error.value.code == "visual.scene_key_exists"
    assert dup_error.value.status_code == 409

    updated = service.update_scene(
        scene_id=created.id,
        name="旧钟楼",
        landmarks=["大型铜钟", "螺旋木梯"],
    )
    assert updated.name == "旧钟楼"
    assert updated.landmarks == ["大型铜钟", "螺旋木梯"]

    approved = service.set_scene_status(
        scene_id=created.id, status=ApprovalStatus.APPROVED
    )
    assert approved.status == ApprovalStatus.APPROVED
    assert approved.approved_at is not None

    archived = service.set_scene_status(
        scene_id=created.id, status=ApprovalStatus.ARCHIVED
    )
    assert archived.status == ApprovalStatus.ARCHIVED
    assert [s.scene_key for s in service.list_scenes(project_id=project.id)] == [
        "old_station"
    ]
    assert {
        s.scene_key
        for s in service.list_scenes(project_id=project.id, include_archived=True)
    } == {"old_station", "clock_tower"}

    # 被 ScriptSection 关联的场景禁止删除
    with pytest.raises(AppError) as in_use_section:
        service.delete_scene(scene_id=linked_scene.id)
    assert in_use_section.value.code == "visual.scene_in_use"
    assert in_use_section.value.status_code == 409

    # 被 ComicPage.planned_scene_id 引用的场景也禁止删除
    page = ComicPage(
        project=project,
        script=script,
        section=section,
        page_no=1,
        planned_scene_id=created.id,
        plan_beat="钟楼响起钟声",
        status=ComicPageStatus.PLANNED,
    )
    session.add(page)
    session.commit()
    with pytest.raises(AppError) as in_use_page:
        service.delete_scene(scene_id=created.id)
    assert in_use_page.value.code == "visual.scene_in_use"

    # 解除页面引用后可以删除
    page.planned_scene_id = None
    session.commit()
    service.delete_scene(scene_id=created.id)
    assert (
        service.list_scenes(project_id=project.id, include_archived=True)
        == [linked_scene]
    )


def test_project_prop_crud_approval_archive_and_delete() -> None:
    session = _session()
    project, _, _, _, _, _, _ = _seed_script_context(session)
    service = VisualSettingsService(VisualSettingsRepository(session))

    prop = service.create_prop(
        project_id=project.id,
        prop_key="brass_key",
        name="黄铜钥匙",
        description="刻有车站徽记的旧黄铜钥匙",
        negative_constraints="不要改成银色",
    )
    assert prop.status == ApprovalStatus.DRAFT
    assert prop.approved_at is None

    with pytest.raises(AppError) as dup_error:
        service.create_prop(
            project_id=project.id, prop_key="brass_key", name="另一把钥匙"
        )
    assert dup_error.value.code == "visual.prop_key_exists"
    assert dup_error.value.status_code == 409

    updated = service.update_prop(
        prop_id=prop.id,
        name="旧黄铜钥匙",
        description="带缺口的旧黄铜钥匙",
    )
    assert updated.name == "旧黄铜钥匙"
    assert updated.description == "带缺口的旧黄铜钥匙"

    approved = service.set_prop_status(
        prop_id=prop.id, status=ApprovalStatus.APPROVED
    )
    assert approved.status == ApprovalStatus.APPROVED
    assert approved.approved_at is not None

    archived = service.set_prop_status(
        prop_id=prop.id, status=ApprovalStatus.ARCHIVED
    )
    assert archived.status == ApprovalStatus.ARCHIVED
    assert service.list_props(project_id=project.id) == []
    assert [
        p.prop_key
        for p in service.list_props(project_id=project.id, include_archived=True)
    ] == ["brass_key"]

    service.delete_prop(prop_id=prop.id)
    assert service.list_props(project_id=project.id, include_archived=True) == []


def test_promote_comic_image_and_update_character_visual_type() -> None:
    session = _session()
    project, _, character, scene, script, section, _ = _seed_script_context(session)
    service = VisualSettingsService(VisualSettingsRepository(session))

    updated_char = service.update_character_visual_type(
        character_id=character.id,
        visual_type=CharacterVisualType.REALISTIC_HUMAN,
    )
    assert updated_char.visual_type == CharacterVisualType.REALISTIC_HUMAN

    page = ComicPage(
        project=project,
        script=script,
        section=section,
        page_no=1,
        scene_id=scene.id,
        status=ComicPageStatus.IMAGE_READY,
    )
    session.add(page)
    session.flush()
    ingested = ImageIngestService(session, get_object_store()).ingest(_png_bytes())
    image = ComicImage(
        page_id=page.id,
        object_id=ingested.stored_object.id,
        sha256=ingested.sha256,
        width=ingested.width,
        height=ingested.height,
    )
    session.add(image)
    session.commit()

    promoted = service.promote_image(
        image_id=image.id,
        entity_type=VisualEntityType.SCENE,
        scene_id=scene.id,
        role=VisualAssetRole.SCENE_MASTER,
        approve=True,
    )
    assert promoted.entity_type == VisualEntityType.SCENE
    assert promoted.scene_id == scene.id
    assert promoted.character_id is None
    assert promoted.prop_id is None
    assert promoted.source == VisualAssetSource.GENERATED_IMAGE
    assert promoted.source_image_id == image.id
    assert promoted.status == ApprovalStatus.APPROVED
