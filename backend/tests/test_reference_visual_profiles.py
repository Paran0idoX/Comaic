"""参考图正向 Prompt 缓存与强外键约束离线回归。"""

from __future__ import annotations

import asyncio

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from backend.models.comic import OutfitVariant, ProjectScene, ReferencePromptCache
from backend.models.enums import (
    ApprovalStatus,
    ImagePromptType,
    ResolvedOutputLanguage,
    VisualAssetRole,
    VisualEntityType,
)
from backend.services.references.profiles import ReferencePromptCacheService
from backend.tests.test_reference_generation_service import reference_fixture  # noqa: F401
from backend.tests.test_reference_image_service import _selection, catalog_fixture  # noqa: F401


def test_prompt_cache_hits_on_repeat_and_rebuilds_on_source_or_refresh(catalog_fixture):
    f = catalog_fixture
    selection = _selection(
        f,
        (VisualAssetRole.IDENTITY_FACE, VisualAssetRole.IDENTITY_FULL_BODY),
    )
    first = asyncio.run(f["service"].preview_reference_prompts(**selection))
    assert len(f["agent_calls"]) == 1
    assert first["prompts"]["identity_face"]
    assert first["prompts"]["identity_full_body"]

    # 第二次预览命中缓存，不重复调用模型
    second = asyncio.run(f["service"].preview_reference_prompts(**selection))
    assert second["prompts"] == first["prompts"]
    assert len(f["agent_calls"]) == 1

    # 修改角色外貌后来源 hash 变化，缓存自动重建
    f["character"].appearance = "young woman with green eyes"
    f["session"].commit()
    rebuilt = asyncio.run(f["service"].preview_reference_prompts(**selection))
    assert len(f["agent_calls"]) == 2
    assert "green eyes" in rebuilt["prompts"]["identity_face"]
    assert "reference.profile_rebuilt" in rebuilt["warnings"]

    # 显式 refresh_prompts=True 强制重生成
    refreshed = asyncio.run(
        f["service"].preview_reference_prompts(**selection, refresh_prompts=True)
    )
    assert len(f["agent_calls"]) == 3
    assert refreshed["prompts"] == rebuilt["prompts"]


def test_prompt_cache_isolates_outfits_and_prompt_types(catalog_fixture):
    f = catalog_fixture
    outfit = OutfitVariant(
        project_id=f["project"].id,
        character_id=f["character"].id,
        key="winter",
        version=1,
        name="Winter coat",
        garment_components=["heavy wool coat"],
        status=ApprovalStatus.APPROVED,
    )
    f["session"].add(outfit)
    f["session"].commit()

    base_preview = asyncio.run(
        f["service"].preview_reference_prompts(
            **_selection(f, (VisualAssetRole.IDENTITY_FULL_BODY,))
        )
    )
    outfit_preview = asyncio.run(
        f["service"].preview_reference_prompts(
            **_selection(
                f,
                (VisualAssetRole.IDENTITY_FULL_BODY,),
                outfit_variant_id=outfit.id,
            )
        )
    )
    assert len(f["agent_calls"]) == 2
    assert "heavy wool coat" in outfit_preview["prompts"]["identity_full_body"]
    assert "heavy wool coat" not in base_preview["prompts"]["identity_full_body"]

    # 切换不同 prompt_type 的工具时各自独立缓存
    openai_preview = asyncio.run(
        f["service"].preview_reference_prompts(
            **_selection(
                f,
                (VisualAssetRole.IDENTITY_FULL_BODY,),
                tool_preset_id=f["openai_tool"].id,
            )
        )
    )
    assert len(f["agent_calls"]) == 3
    assert openai_preview["tool"].prompt_type == ImagePromptType.NATURAL_LANGUAGE
    rows = list(f["session"].scalars(select(ReferencePromptCache)))
    assert len(rows) == 3


def test_prompt_cache_enforces_strong_owner_check_constraint(catalog_fixture):
    f = catalog_fixture
    scene = ProjectScene(
        project_id=f["project"].id,
        scene_key="atrium",
        name="Atrium",
        environment_details="glass roof",
    )
    f["session"].add(scene)
    f["session"].commit()

    invalid = ReferencePromptCache(
        project_id=f["project"].id,
        cache_key="invalid-dual-owner",
        entity_type=VisualEntityType.SCENE,
        character_id=f["character"].id,
        scene_id=scene.id,
        prompt_type=ImagePromptType.NATURAL_LANGUAGE,
        output_language=ResolvedOutputLanguage.ENGLISH.value,
        source_hash="a" * 64,
        prompts={"scene_master": "Atrium"},
    )
    f["session"].add(invalid)
    with pytest.raises(IntegrityError):
        f["session"].commit()
    f["session"].rollback()

    service = ReferencePromptCacheService(f["session"])
    fields = service.build_source_fields(
        project_id=f["project"].id,
        entity_type=VisualEntityType.SCENE,
        scene_id=scene.id,
    )
    assert fields["environment_details"] == "glass roof"
    assert "negative_constraints" not in fields
