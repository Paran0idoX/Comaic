"""编辑服装造型的一次保存只替换指定分段绑定，并保持版本和事务边界。"""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

from backend.i18n.errors import AppError
from backend.models.comic import (
    OutfitVariant,
    ProjectCharacter,
    ScriptSection,
    ScriptSectionCharacter,
)
from backend.models.enums import ApprovalStatus
from backend.repositories.visual_settings_repository import VisualSettingsRepository
from backend.services.visual_settings_service import VisualSettingsService
from backend.tests.test_visual_settings_service import _seed_script_context, _session


@pytest.fixture
def context():
    session = _session()
    project, _, character, _, script, _, section_character = _seed_script_context(
        session
    )
    service = VisualSettingsService(VisualSettingsRepository(session))
    service.derive_script_outfit_drafts(
        project_id=project.id,
        section_characters=[section_character],
    )
    outfit = session.scalar(select(OutfitVariant))
    assert outfit is not None
    service.set_outfit_status(outfit_id=outfit.id, status=ApprovalStatus.APPROVED)
    yield session, project, script, service
    session.close()


def create_outfit(context, *, apply: bool = True, **target_overrides) -> OutfitVariant:
    session, project, script, service = context
    section_char = session.scalar(
        select(ScriptSectionCharacter).order_by(ScriptSectionCharacter.id)
    )
    assert section_char is not None
    old = session.get(OutfitVariant, section_char.outfit_variant_id)
    assert old is not None
    target = dict(
        section_character_id=section_char.id,
        script_id=script.id,
        expected_outfit_variant_id=old.id,
    )
    target.update(target_overrides)
    return service.create_outfit(
        project_id=project.id,
        character_id=old.character_id,
        key=old.key,
        name="修改后的造型",
        garment_components=["红色外套"],
        apply_to=target if apply else None,
    )


def test_save_apply_preserves_old_version_and_other_bindings(context):
    session, _, script, _ = context
    target = session.scalar(select(ScriptSectionCharacter))
    assert target is not None
    old = session.get(OutfitVariant, target.outfit_variant_id)
    assert old is not None
    old_timestamp = old.approved_at
    section = ScriptSection(script=script, section_no=2, page_start=3, page_end=4)
    other = ScriptSectionCharacter(
        section=section,
        character_id=target.character_id,
        outfit_variant_id=old.id,
    )
    session.add(other)
    session.commit()

    new = create_outfit(context)
    session.expire_all()
    target = session.get(ScriptSectionCharacter, target.id)
    other = session.get(ScriptSectionCharacter, other.id)
    old = session.get(OutfitVariant, old.id)

    assert new.status == ApprovalStatus.APPROVED and new.approved_at is not None
    assert new.id != old.id and new.version == old.version + 1
    assert target.outfit_variant_id == new.id
    assert other.outfit_variant_id == old.id
    assert old.status == ApprovalStatus.APPROVED and old.approved_at == old_timestamp


def test_draft_still_leaves_current_binding_unchanged(context):
    session, _, _, _ = context
    binding = session.scalar(select(ScriptSectionCharacter))
    old_id = binding.outfit_variant_id
    new = create_outfit(context, apply=False)
    assert new.status == ApprovalStatus.DRAFT and new.approved_at is None
    assert binding.outfit_variant_id == old_id


def test_changed_binding_rolls_back_created_and_approved_version(context):
    session, _, _, _ = context
    count = session.query(OutfitVariant).count()
    with pytest.raises(AppError) as error:
        create_outfit(context, expected_outfit_variant_id=None)
    assert error.value.code == "visual.configuration_binding_changed"
    assert error.value.status_code == 409
    assert session.query(OutfitVariant).count() == count


def test_wrong_script_rejected_before_creating_a_version(context):
    session, _, _, _ = context
    count = session.query(OutfitVariant).count()
    with pytest.raises(AppError) as error:
        create_outfit(context, script_id=999)
    assert error.value.code == "visual.configuration_apply_target_invalid"
    assert session.query(OutfitVariant).count() == count


def test_outfit_cannot_apply_to_another_identity(context):
    session, project, script, service = context
    old = session.scalar(select(OutfitVariant))
    section_char = session.scalar(select(ScriptSectionCharacter))
    another = ProjectCharacter(
        project_id=project.id,
        character_key="other",
        name="其他人物",
        appearance="短发",
    )
    session.add(another)
    session.commit()
    with pytest.raises(AppError) as error:
        service.create_outfit(
            project_id=project.id,
            character_id=another.id,
            key="other",
            name="误选",
            apply_to=dict(
                section_character_id=section_char.id,
                script_id=script.id,
                expected_outfit_variant_id=old.id,
            ),
        )
    assert error.value.code == "visual.configuration_apply_target_invalid"
    assert session.query(OutfitVariant).count() == 1
    assert section_char.outfit_variant_id == old.id


def test_commit_failure_rolls_back_new_version_and_binding(context, monkeypatch):
    session, _, _, _ = context
    binding = session.scalar(select(ScriptSectionCharacter))
    old_id = binding.outfit_variant_id

    def fail_commit():
        raise RuntimeError("simulated database failure")

    monkeypatch.setattr(session, "commit", fail_commit)
    with pytest.raises(RuntimeError, match="simulated database failure"):
        create_outfit(context)
    session.expire_all()
    assert session.query(OutfitVariant).count() == 1
    assert session.get(ScriptSectionCharacter, binding.id).outfit_variant_id == old_id


def test_create_api_exposes_atomic_apply_and_detects_stale_binding(context):
    from backend.api import visual_settings
    from backend.db.session import get_session

    session, project, script, _ = context

    def override_session():
        yield session

    app = FastAPI()
    from backend.tests.job_test_helpers import isolated_resource_router
    isolated_resource_router(app)
    app.include_router(visual_settings.router)
    app.dependency_overrides[get_session] = override_session
    section_char = session.scalar(select(ScriptSectionCharacter))
    payload = dict(
        character_id=section_char.character_id,
        key="manual",
        name="应用",
        apply_to=dict(
            section_character_id=section_char.id,
            script_id=script.id,
            expected_outfit_variant_id=section_char.outfit_variant_id,
        ),
    )
    with TestClient(app) as client:
        url = f"/api/visual-settings/projects/{project.id}/outfits"
        result = client.post(url, json=payload)
        assert result.status_code == 201 and result.json()["status"] == "approved"
        assert "apply_to" not in result.json()
        session.expire_all()
        assert (
            session.get(ScriptSectionCharacter, section_char.id).outfit_variant_id
            == result.json()["id"]
        )
        conflict = client.post(url, json=payload)
        assert conflict.status_code == 409
        assert (
            conflict.json()["detail"]["code"] == "visual.configuration_binding_changed"
        )
