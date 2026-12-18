"""BaseImageSpecCompiler 确定性组装回归：参考选图、能力声明与单轨正向 Prompt 保留。"""

from __future__ import annotations

import pytest

from backend.models.enums import ImagePromptType, ResolvedOutputLanguage
from backend.services.image_spec_compilers import (
    HybridImageSpecCompiler,
    NaturalLanguageImageSpecCompiler,
    TagImageSpecCompiler,
    compiler_for_prompt_type,
)


def _snapshot() -> dict:
    return {
        "characters": [
            {
                "character_key": "alice",
                "name": "Alice",
                "identity": {
                    "appearance": "young mechanic with amber eyes",
                },
                "hairstyle": "short black bob",
                "outfit": {
                    "variant_id": 7,
                    "description": "navy repair coat with brass buttons",
                    "assets": [
                        {"id": 2, "role": "outfit_front", "storage_kind": "local_file"}
                    ],
                },
                "accessories": {"description": "red tool belt"},
                "identity_assets": [
                    {"id": 1, "role": "identity_face", "storage_kind": "local_file"},
                ],
                "held_props": ["brass_key"],
                "held_prop_assets": [
                    {
                        "prop_key": "brass_key",
                        "assets": [{"id": 4, "role": "prop_reference", "storage_kind": "local_file"}],
                    }
                ],
            }
        ],
        "scene": {
            "scene_key": "workshop",
            "name": "Old workshop",
            "environment_details": "dense shelves and a rusted generator",
            "assets": [
                {"id": 3, "role": "scene_master", "storage_kind": "local_file"}
            ],
        },
        "scene_conditions": {
            "time_of_day": "night",
            "weather": "rain",
            "lighting": "warm desk lamp",
            "atmosphere": "quiet",
        },
        "prop_catalog": [
            {
                "key": "brass_key",
                "name": "Brass key",
                "description": "small brass key",
                "assets": [{"id": 4, "role": "prop_reference", "storage_kind": "local_file"}],
            }
        ],
    }


def _shot_plan(positive_prompt: str = "Medium shot of Alice reaching for the generator switch under a warm desk lamp.") -> dict:
    return {
        "subjects": [
            {
                "character_key": "alice",
                "reference_view": "three_quarter",
                "reference_framing": "half_body",
                "depth_order": 0,
                "visible_prop_keys": ["brass_key"],
            }
        ],
        "scene": {"background_visible": True, "visible_prop_keys": []},
        "positive_prompt": positive_prompt,
        "control_requirements": [],
        "warnings": [],
    }


@pytest.mark.parametrize(
    "prompt_type",
    [ImagePromptType.TAG, ImagePromptType.NATURAL_LANGUAGE, ImagePromptType.HYBRID],
)
def test_compilers_are_deterministic_and_omit_negative_prompt(prompt_type: ImagePromptType) -> None:
    compiler = compiler_for_prompt_type(prompt_type)
    kwargs = {
        "snapshot": _snapshot(),
        "shot_plan": _shot_plan(),
        "source_hash": "source-v1",
        "output_language": ResolvedOutputLanguage.ENGLISH,
    }
    first = compiler.compile(**kwargs)
    second = compiler.compile(**kwargs)

    assert first.spec_hash == second.spec_hash
    assert first.spec == second.spec
    assert first.positive_prompt == _shot_plan()["positive_prompt"]
    assert first.spec["prompt"] == {"positive": first.positive_prompt}
    assert "negative" not in first.spec["prompt"]
    assert first.spec["prompt_type"] == prompt_type.value
    assert first.spec["prompt_language"] == "en"
    assert "reference_image" in first.required_capabilities
    assert "txt2img" in first.required_capabilities
    assert "lora" not in first.required_capabilities


def test_compilers_share_reference_plan_and_subjects_structure() -> None:
    common = {
        "snapshot": _snapshot(),
        "shot_plan": _shot_plan(),
        "source_hash": "same-source",
        "output_language": ResolvedOutputLanguage.CHINESE,
    }
    tag = TagImageSpecCompiler().compile(**common)
    natural = NaturalLanguageImageSpecCompiler().compile(**common)
    hybrid = HybridImageSpecCompiler().compile(**common)

    assert tag.spec["subjects"] == natural.spec["subjects"] == hybrid.spec["subjects"]
    assert tag.spec["reference_plan"] == natural.spec["reference_plan"] == hybrid.spec["reference_plan"]
    assert tag.spec["prompt_language"] == natural.spec["prompt_language"] == hybrid.spec["prompt_language"] == "zh"
    assert "style" not in tag.spec


def test_missing_canonical_assets_emits_warning() -> None:
    snapshot = _snapshot()
    snapshot["characters"][0]["identity_assets"] = []
    compiled = TagImageSpecCompiler().compile(
        snapshot=snapshot,
        shot_plan=_shot_plan(),
        source_hash="source",
    )
    assert any(item["code"] == "image_spec.identity_asset_missing" for item in compiled.warnings)


def test_empty_positive_prompt_is_rejected() -> None:
    with pytest.raises(ValueError, match="empty"):
        NaturalLanguageImageSpecCompiler().compile(
            snapshot=_snapshot(),
            shot_plan=_shot_plan("   "),
            source_hash="source",
        )


def test_controls_and_visible_props_flow_into_required_capabilities_and_scene() -> None:
    shot_plan = _shot_plan()
    shot_plan["control_requirements"] = ["pose"]
    compiled = HybridImageSpecCompiler().compile(
        snapshot=_snapshot(),
        shot_plan=shot_plan,
        source_hash="source",
    )
    assert "pose" in compiled.required_capabilities
    assert [prop["prop_key"] for prop in compiled.spec["scene"]["props"]] == ["brass_key"]
    assert [prop["prop_key"] for prop in compiled.spec["subjects"][0]["props"]] == ["brass_key"]
