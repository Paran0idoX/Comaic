"""验证服装造型与项目级场景/物品的删除、归档、原图保留、派生去重与 API 边界。"""

from __future__ import annotations

from io import BytesIO

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import select

from backend.i18n.errors import AppError
from backend.models.comic import (
    ComicScript,
    OutfitVariant,
    ScriptSection,
    ScriptSectionCharacter,
)
from backend.models.enums import (
    ApprovalStatus,
    ScriptPlanStatus,
    VisualAssetRole,
    VisualEntityType,
)
from backend.repositories.visual_settings_repository import VisualSettingsRepository
from backend.services.visual_settings_service import VisualSettingsService
from backend.tests.test_visual_settings_service import _seed_script_context, _session


@pytest.fixture
def context():
    session = _session()
    project, outline, character, scene, script, section, section_char = (
        _seed_script_context(session)
    )
    service = VisualSettingsService(VisualSettingsRepository(session))
    service.derive_script_outfit_drafts(
        project_id=project.id,
        section_characters=[section_char],
    )
    yield session, project, outline, character, scene, script, section, service
    session.close()


def test_delete_outfit_unbinds_keeps_originals_and_only_changed_content_reappears(
    context,
):
    session, project, _, character, _, _, _, service = context
    outfit = session.scalar(select(OutfitVariant))
    binding = session.scalar(select(ScriptSectionCharacter))
    assert outfit is not None and binding is not None

    content = BytesIO()
    Image.new("RGB", (8, 8)).save(content, format="PNG")
    asset = service.upload_asset(
        project_id=project.id,
        entity_type=VisualEntityType.CHARACTER,
        character_id=character.id,
        outfit_variant_id=outfit.id,
        role=VisualAssetRole.IDENTITY_FULL_BODY,
        content=content.getvalue(),
        approve=True,
    )
    object_key = asset.stored_object.key

    assert service.outfit_usage(outfit_id=outfit.id)["binding_count"] == 1
    service.delete_outfit_draft(outfit_id=outfit.id)
    session.expire_all()

    binding = session.get(ScriptSectionCharacter, binding.id)
    outfit = session.get(OutfitVariant, outfit.id)
    assert binding.outfit_variant_id is None
    assert outfit.status == ApprovalStatus.DELETED
    assert service.store.read_bytes(object_key) == content.getvalue()
    assert asset.outfit_variant_id == outfit.id
    assert service.list_outfits(project_id=project.id) == []

    # 同一内容不再重复派生
    service.derive_script_outfit_drafts(
        project_id=project.id,
        section_characters=list(session.scalars(select(ScriptSectionCharacter))),
    )
    assert session.query(OutfitVariant).count() == 1
    assert session.get(ScriptSectionCharacter, binding.id).outfit_variant_id is None

    with pytest.raises(AppError) as error:
        service.set_outfit_status(outfit_id=outfit.id, status=ApprovalStatus.APPROVED)
    assert error.value.code == "visual.configuration_deleted"

    # 服装内容变更后可重新派生新草稿
    binding = session.get(ScriptSectionCharacter, binding.id)
    binding.current_clothing = "红色衬衫"
    session.commit()
    service.derive_script_outfit_drafts(
        project_id=project.id,
        section_characters=list(session.scalars(select(ScriptSectionCharacter))),
    )
    assert session.query(OutfitVariant).count() == 2
    binding = session.get(ScriptSectionCharacter, binding.id)
    assert binding.outfit_variant_id is not None
    assert binding.outfit_variant_id != outfit.id


def test_approved_outfit_archives_and_cannot_be_deleted(context):
    session, project, _, _, _, _, _, service = context
    outfit = session.scalar(select(OutfitVariant))
    assert outfit is not None

    service.set_outfit_status(outfit_id=outfit.id, status=ApprovalStatus.APPROVED)
    assert outfit.approved_at is not None

    with pytest.raises(AppError) as error:
        service.delete_outfit_draft(outfit_id=outfit.id)
    assert error.value.code == "visual.configuration_delete_requires_draft"
    assert error.value.status_code == 409

    service.set_outfit_status(outfit_id=outfit.id, status=ApprovalStatus.ARCHIVED)
    assert outfit.status == ApprovalStatus.ARCHIVED
    assert outfit.approved_at is None
    assert session.scalar(select(ScriptSectionCharacter)).outfit_variant_id is None

    service.derive_script_outfit_drafts(
        project_id=project.id,
        section_characters=list(session.scalars(select(ScriptSectionCharacter))),
    )
    assert session.query(OutfitVariant).count() == 1
    assert session.scalar(select(ScriptSectionCharacter)).outfit_variant_id is None


def test_outfit_scene_and_prop_lifecycle_apis(context):
    from backend.api import visual_settings
    from backend.db.session import get_session

    session, project, _, _, linked_scene, _, _, _ = context

    def override_session():
        yield session

    app = FastAPI()
    from backend.tests.job_test_helpers import isolated_resource_router
    isolated_resource_router(app)
    app.include_router(visual_settings.router)
    app.dependency_overrides[get_session] = override_session

    with TestClient(app) as client:
        item = session.scalar(select(OutfitVariant))
        url = f"/api/visual-settings/outfits/{item.id}"
        assert client.get(url + "/usage").json()["binding_count"] == 1
        assert client.delete(url).status_code == 200
        assert client.delete(url).status_code == 200
        assert client.get(f"/api/visual-settings/projects/{project.id}/outfits").json() == []
        error = client.post(
            url + "/status",
            json={"status": "approved"},
            headers={"X-Locale": "en"},
        )
        assert error.status_code == 409
        assert error.json()["detail"]["code"] == "visual.configuration_deleted"
        assert client.post(url + "/status", json={"status": "deleted"}).status_code == 422
        assert client.delete("/api/visual-settings/outfits/999").status_code == 404

        # ProjectScene API 生命周期与在用保护
        created_scene = client.post(
            f"/api/visual-settings/projects/{project.id}/scenes",
            json={"scene_key": "rooftop", "name": "天台", "environment_details": "护栏"},
        )
        assert created_scene.status_code == 201
        scene_id = created_scene.json()["id"]
        assert (
            client.post(
                f"/api/visual-settings/scenes/{scene_id}/status",
                json={"status": "archived"},
            ).status_code
            == 200
        )
        active_scenes = client.get(
            f"/api/visual-settings/projects/{project.id}/scenes"
        ).json()
        assert all(s["id"] != scene_id for s in active_scenes)
        all_scenes = client.get(
            f"/api/visual-settings/projects/{project.id}/scenes?include_archived=true"
        ).json()
        assert any(s["id"] == scene_id for s in all_scenes)
        assert client.delete(f"/api/visual-settings/scenes/{scene_id}").status_code == 204
        in_use = client.delete(f"/api/visual-settings/scenes/{linked_scene.id}")
        assert in_use.status_code == 409
        assert in_use.json()["detail"]["code"] == "visual.scene_in_use"

        # ProjectProp API 生命周期
        created_prop = client.post(
            f"/api/visual-settings/projects/{project.id}/props",
            json={"prop_key": "ticket", "name": "旧车票", "description": "泛黄纸质车票"},
        )
        assert created_prop.status_code == 201
        prop_id = created_prop.json()["id"]
        assert (
            client.put(
                f"/api/visual-settings/props/{prop_id}",
                json={"description": "带打孔的泛黄纸质车票"},
            ).status_code
            == 200
        )
        assert (
            client.post(
                f"/api/visual-settings/props/{prop_id}/status",
                json={"status": "approved"},
            ).json()["status"]
            == "approved"
        )
        assert client.delete(f"/api/visual-settings/props/{prop_id}").status_code == 204


def test_deleting_shared_outfit_clears_bindings_in_other_scripts(context):
    session, project, outline, _, _, _, _, service = context
    outfit = session.scalar(select(OutfitVariant))
    second_script = ComicScript(
        project_id=project.id,
        outline_version_id=outline.id,
        title="第二话",
        total_pages=2,
        plan_status=ScriptPlanStatus.CONFIRMED,
    )
    second_section = ScriptSection(
        script=second_script, section_no=1, page_start=1, page_end=2
    )
    second_character = ScriptSectionCharacter(
        section=second_section,
        character_id=outfit.character_id,
        outfit_variant_id=outfit.id,
    )
    session.add(second_character)
    session.commit()

    usage = service.outfit_usage(outfit_id=outfit.id)
    assert usage["binding_count"] == 2
    service.delete_outfit_draft(outfit_id=outfit.id)
    session.expire_all()
    assert all(
        item.outfit_variant_id is None
        for item in session.scalars(select(ScriptSectionCharacter))
    )


def test_unbound_draft_can_be_deleted(context):
    session, project, _, _, _, _, _, service = context
    outfit = session.scalar(select(OutfitVariant))
    section_char = session.scalar(select(ScriptSectionCharacter))
    service.assign_outfit(section_character_id=section_char.id, outfit_variant_id=None)
    assert service.outfit_usage(outfit_id=outfit.id)["binding_count"] == 0
    service.delete_outfit_draft(outfit_id=outfit.id)
    assert service.list_outfits(project_id=project.id) == []
