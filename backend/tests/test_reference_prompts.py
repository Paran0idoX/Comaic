"""统一负向词解析与参考图单次负向词覆盖/清空回归测试。"""

from __future__ import annotations

import asyncio

import pytest

from backend.i18n.errors import AppError
from backend.models.comic import ImagePromptPreset
from backend.models.enums import (
    ImagePromptPresetKind,
    ImagePromptType,
    VisualAssetRole,
)
from backend.repositories.image_spec_repository import ImageSpecRepository
from backend.services.image_spec_service import ImageSpecService
from backend.services.negative_prompt_resolver import (
    render_negative_preset_for_prompt_type,
    resolve_unified_negative_prompt,
    supports_negative_prompt,
)
from backend.tests.test_reference_generation_service import reference_fixture  # noqa: F401
from backend.tests.test_reference_image_service import _selection, catalog_fixture  # noqa: F401


def test_negative_prompt_preset_allows_partial_fields_and_resolves_by_prompt_type(catalog_fixture):
    session = catalog_fixture["session"]
    spec_service = ImageSpecService(ImageSpecRepository(session))

    tag_only = spec_service.create_preset(
        name="Tag Only Neg",
        kind=ImagePromptPresetKind.NEGATIVE_PROMPT,
        tag_content="blurry, watermark",
        natural_language_content="",
        is_default=True,
    )
    assert render_negative_preset_for_prompt_type(tag_only, ImagePromptType.TAG) == "blurry, watermark"
    assert render_negative_preset_for_prompt_type(tag_only, ImagePromptType.NATURAL_LANGUAGE) == ""
    assert render_negative_preset_for_prompt_type(tag_only, ImagePromptType.HYBRID) == "blurry, watermark"

    nl_only = spec_service.create_preset(
        name="NL Only Neg",
        kind=ImagePromptPresetKind.NEGATIVE_PROMPT,
        tag_content="",
        natural_language_content="Avoid blur and text.",
    )
    assert render_negative_preset_for_prompt_type(nl_only, ImagePromptType.TAG) == ""
    assert render_negative_preset_for_prompt_type(nl_only, ImagePromptType.NATURAL_LANGUAGE) == "Avoid blur and text."
    assert render_negative_preset_for_prompt_type(nl_only, ImagePromptType.HYBRID) == "Avoid blur and text."

    both = spec_service.create_preset(
        name="Both Neg",
        kind=ImagePromptPresetKind.NEGATIVE_PROMPT,
        tag_content="lowres, text",
        natural_language_content="Avoid low resolution and text.",
    )
    assert render_negative_preset_for_prompt_type(both, ImagePromptType.TAG) == "lowres, text"
    assert render_negative_preset_for_prompt_type(both, ImagePromptType.NATURAL_LANGUAGE) == "Avoid low resolution and text."
    assert (
        render_negative_preset_for_prompt_type(both, ImagePromptType.HYBRID)
        == "Avoid low resolution and text.\nlowres, text"
    )

    with pytest.raises(ValueError):
        spec_service.create_preset(
            name="Empty Neg",
            kind=ImagePromptPresetKind.NEGATIVE_PROMPT,
            tag_content="  ",
            natural_language_content=" ",
        )


def test_resolve_unified_negative_prompt_supports_preset_override_and_clear(catalog_fixture):
    session = catalog_fixture["session"]
    preset = ImagePromptPreset(
        name="Global Default Neg",
        kind=ImagePromptPresetKind.NEGATIVE_PROMPT,
        content="low quality",
        tag_content="low quality, extra fingers",
        natural_language_content="Avoid low quality and extra fingers.",
        is_default=True,
    )
    session.add(preset)
    session.commit()

    preset_id, text = resolve_unified_negative_prompt(
        session, prompt_type=ImagePromptType.TAG
    )
    assert preset_id == preset.id
    assert text == "low quality, extra fingers"

    # 单次覆盖（不改写全局预设）
    _, override_text = resolve_unified_negative_prompt(
        session,
        prompt_type=ImagePromptType.TAG,
        negative_prompt="  temporary negative only  ",
    )
    assert override_text == "temporary negative only"

    # 单次清空（空字符串 "" 明确覆盖默认负向词）
    _, cleared_text = resolve_unified_negative_prompt(
        session,
        prompt_type=ImagePromptType.TAG,
        negative_prompt="",
    )
    assert cleared_text == ""
    session.refresh(preset)
    assert preset.tag_content == "low quality, extra fingers"

    with pytest.raises(AppError) as err:
        resolve_unified_negative_prompt(
            session,
            prompt_type=ImagePromptType.TAG,
            negative_prompt_preset_id=999999,
        )
    assert err.value.code == "image_spec.preset_not_found"

    # 即使显式提供覆盖文本，无效或错误类型的 negative_prompt_preset_id 也应被拒绝
    with pytest.raises(AppError) as override_not_found:
        resolve_unified_negative_prompt(
            session,
            prompt_type=ImagePromptType.TAG,
            negative_prompt="custom negative",
            negative_prompt_preset_id=999999,
        )
    assert override_not_found.value.code == "image_spec.preset_not_found"

    wrong_kind_preset = ImagePromptPreset(
        name="Planner Preset",
        kind=ImagePromptPresetKind.SHOT_PLANNER_SYSTEM_PROMPT,
        content="planner prompt",
        is_default=False,
    )
    session.add(wrong_kind_preset)
    session.commit()
    with pytest.raises(AppError) as wrong_kind_err:
        resolve_unified_negative_prompt(
            session,
            prompt_type=ImagePromptType.TAG,
            negative_prompt="custom negative",
            negative_prompt_preset_id=wrong_kind_preset.id,
        )
    assert wrong_kind_err.value.code == "image_spec.preset_kind_invalid"


def test_reference_task_injects_unified_negative_prompt_and_supports_per_run_override(catalog_fixture):
    f = catalog_fixture
    session = f["session"]
    # 为默认 ComfyUI 测试工具绑定 prompt.negative，模拟支持负向词的工作流
    f["tool"].bindings = {
        "schema_version": 1,
        "bindings": [
            {"source": "prompt.positive", "node_id": "1", "input_name": "text"},
            {"source": "prompt.negative", "node_id": "1", "input_name": "negative"},
        ],
    }
    f["tool"].workflow = {"1": {"inputs": {"text": "placeholder", "negative": ""}}}
    preset = ImagePromptPreset(
        name="Global Neg",
        kind=ImagePromptPresetKind.NEGATIVE_PROMPT,
        content="bad anatomy",
        tag_content="bad anatomy, watermark",
        natural_language_content="Avoid bad anatomy and watermarks.",
        is_default=True,
    )
    session.add(preset)
    session.commit()

    selection = _selection(f, (VisualAssetRole.IDENTITY_FACE,))
    preview = asyncio.run(f["service"].preview_reference_prompts(**selection))
    assert isinstance(preview["prompts"]["identity_face"], str)

    # 默认按工具 prompt_type (HYBRID) 注入全局负向预设
    default_task = f["service"].create_reference_task(
        candidate_count=1,
        prompts=preview["prompts"],
        **selection,
    )
    expected_hybrid = "Avoid bad anatomy and watermarks.\nbad anatomy, watermark"
    assert default_task.runs[0].negative_prompt == expected_hybrid
    assert default_task.runs[0].applied_spec["prompt"]["negative"] == expected_hybrid

    # 本次临时覆盖负向词
    custom_task = f["service"].create_reference_task(
        candidate_count=1,
        prompts=preview["prompts"],
        negative_prompt="no hats, no glasses",
        **selection,
    )
    assert custom_task.runs[0].negative_prompt == "no hats, no glasses"
    assert custom_task.runs[0].applied_spec["prompt"]["negative"] == "no hats, no glasses"

    # 本次临时清空负向词
    empty_task = f["service"].create_reference_task(
        candidate_count=1,
        prompts=preview["prompts"],
        negative_prompt="",
        **selection,
    )
    assert empty_task.runs[0].negative_prompt == ""
    assert empty_task.runs[0].applied_spec["prompt"]["negative"] == ""


def test_tool_without_negative_binding_skips_auto_default_negative_prompt(catalog_fixture):
    """未绑定 prompt.negative / negative_prompt_field_name 的工具（如 CFG=1 工作流）不自动注入全局默认负向词。"""
    f = catalog_fixture
    session = f["session"]
    preset = ImagePromptPreset(
        name="Global Neg",
        kind=ImagePromptPresetKind.NEGATIVE_PROMPT,
        content="bad anatomy",
        tag_content="bad anatomy",
        natural_language_content="Avoid bad anatomy.",
        is_default=True,
    )
    session.add(preset)
    session.commit()

    assert supports_negative_prompt(f["tool"]) is False
    assert supports_negative_prompt(f["openai_tool"]) is False

    # 未显式传负向词时返回空串，避免无意义降级警告
    preset_id, neg_text = resolve_unified_negative_prompt(
        session, prompt_type=ImagePromptType.NATURAL_LANGUAGE, tool=f["tool"]
    )
    assert preset_id is None
    assert neg_text == ""

    # 显式覆盖时仍保留调用方传入值
    _, explicit_text = resolve_unified_negative_prompt(
        session,
        prompt_type=ImagePromptType.NATURAL_LANGUAGE,
        negative_prompt="explicit override",
        tool=f["tool"],
    )
    assert explicit_text == "explicit override"


def test_ensure_default_presets_seeds_chinese_default_and_english_negative_presets(catalog_fixture):
    session = catalog_fixture["session"]
    spec_service = ImageSpecService(ImageSpecRepository(session))
    spec_service.ensure_default_presets()
    negatives = spec_service.list_presets(ImagePromptPresetKind.NEGATIVE_PROMPT)
    by_name = {item.name: item for item in negatives}
    assert "默认负向词（中文）" in by_name
    assert by_name["默认负向词（中文）"].is_default is True
    assert "避免" in by_name["默认负向词（中文）"].natural_language_content
    assert "Default negative prompt (EN)" in by_name
    assert by_name["Default negative prompt (EN)"].is_default is False
    assert "Avoid" in by_name["Default negative prompt (EN)"].natural_language_content


def test_shot_planner_filters_non_visual_identity_fields_before_llm_call():
    from backend.agents.shot_planner_agent import ShotPlannerAgent

    raw = {
        "characters": [
            {
                "character_key": "su_wan",
                "name": "苏晚",
                "identity": {
                    "role": "女主",
                    "background": "长段背景故事",
                    "appearance": "30岁女性，整齐盘发",
                },
            }
        ]
    }
    filtered = ShotPlannerAgent._visual_snapshot_for_planner(raw)
    assert filtered["characters"][0]["identity"] == {"appearance": "30岁女性，整齐盘发"}
    # 不修改调用方原快照对象
    assert raw["characters"][0]["identity"]["role"] == "女主"
