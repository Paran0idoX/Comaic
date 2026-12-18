"""实际传图顺序冻结后生成参考图编号与身份绑定指令；不按模型名或 Provider 分支。"""

import json
from collections import defaultdict
from typing import Any

from backend.models.enums import ResolvedOutputLanguage, SubjectReferenceView, VisualAssetRole
from backend.utils.prompt_loader import PromptLoader


def apply_reference_prompt(spec: dict[str, Any], items: list[dict[str, Any]]) -> None:
    """只描述实际保留的参考输入；单图自然引用，多图编号，按实际素材类型精简拼接正向说明。"""
    if spec.get("reference_target"):
        _apply_reference_generation_prompt(spec, items)
        return
    chinese = spec.get("prompt_language") == ResolvedOutputLanguage.CHINESE.value
    templates = json.loads(
        PromptLoader.load(
            "qwen21_reference_prompt_zh.json"
            if chinese
            else "qwen21_reference_prompt.json"
        )
    )
    multiple = len(items) > 1
    identities: dict[str, list[str]] = defaultdict(list)
    owner_counts: dict[tuple[str, str], int] = defaultdict(int)
    categories_present: set[str] = set()
    lines: list[str] = []
    for index, item in enumerate(items, 1):
        item["label"] = (
            f"<image{index}>" if multiple else ("该参考图" if chinese else "the image")
        )
        owner = item.get("owner") or {}
        raw_category = str(owner.get("category") or "canvas")
        owner_key = str(owner.get("key") or owner.get("id") or "")
        name = (
            owner.get("name")
            or owner.get("key")
            or ("编辑画布" if chinese else "editing canvas")
        )
        if item.get("purpose") == "canvas":
            lines.append(
                templates["canvas_source"].format(
                    label=item["label"],
                    name=name,
                )
            )
        else:
            categories_present.add(raw_category)
            if owner_key:
                owner_counts[(raw_category, owner_key)] += 1
            category_label = templates["categories"].get(
                raw_category, "参考对象" if chinese else raw_category
            )
            role_label = templates["role_names"].get(
                item.get("role", ""),
                "外观" if chinese else (item.get("role", "") or "visual"),
            )
            lines.append(
                templates["source"].format(
                    label=item["label"],
                    name=name,
                    category=category_label,
                    role=role_label,
                )
            )
        if raw_category == "character" and item.get("role") in {
            VisualAssetRole.IDENTITY_FACE.value,
            VisualAssetRole.IDENTITY_FULL_BODY.value,
            VisualAssetRole.IDENTITY_SIDE.value,
            VisualAssetRole.IDENTITY_BACK.value,
        }:
            identities[owner_key].append(item["label"])

    identity_instructions: list[str] = []
    for subject in spec.get("subjects") or []:
        char_key = subject.get("character_key")
        if not char_key or not identities.get(char_key):
            continue
        shot = subject.get("shot") or {}
        is_back = shot.get("reference_view") == SubjectReferenceView.BACK.value
        template_key = "back_identity" if is_back else "identity"
        identity_instructions.append(
            templates[template_key].format(
                name=subject.get("name") or char_key,
                reference=("和" if chinese else " and ").join(identities[char_key]),
            )
        )

    canvas = next((item for item in items if item.get("purpose") == "canvas"), None)
    guidance_parts: list[str] = [
        templates["canvas_scope"].format(canvas=canvas["label"])
        if canvas
        else templates["source_scope"]
    ]
    if any(count > 1 for count in owner_counts.values()):
        guidance_parts.append(templates["shared_owner"])
    if "character" in categories_present:
        guidance_parts.append(templates["character_guidance"])
    if "scene" in categories_present:
        guidance_parts.append(templates["scene_guidance"])
    if "prop" in categories_present:
        guidance_parts.append(templates["prop_guidance"])

    sentence_joiner = "" if chinese else " "
    instructions = "\n".join(
        [
            templates["canvas_header" if canvas else "header"],
            *lines,
            sentence_joiner.join(guidance_parts),
            *identity_instructions,
        ]
    )
    prompt = spec.setdefault("prompt", {})
    prompt["positive"] = instructions + "\n" + str(prompt.get("positive") or "")
    spec["reference_inputs"]["prompt_protocol"] = {"name": "qwen_image_2_1", "version": 4}


def _apply_reference_generation_prompt(spec: dict[str, Any], items: list[dict[str, Any]]) -> None:
    """参考原图没有漫画页面动作；按冻结语言一次编号说明，保留用户原 Prompt 的换行和文字。"""
    chinese = (
        str(spec.get("prompt_language") or ResolvedOutputLanguage.ENGLISH.value)
        == ResolvedOutputLanguage.CHINESE.value
    )
    templates = json.loads(
        PromptLoader.load(
            "reference_generation_input_protocol_zh.json"
            if chinese
            else "reference_generation_input_protocol.json"
        )
    )
    target = spec["reference_target"]
    identities: list[str] = []
    lines = [templates["header"]]
    for index, item in enumerate(items, 1):
        item["label"] = (
            f"<image{index}>" if len(items) > 1 else ("该参考图" if chinese else "the image")
        )
        owner = item.get("owner") or {}
        category = (
            templates["categories"].get(
                owner.get("category", "canvas"), owner.get("category", "canvas")
            )
            if chinese
            else owner.get("category", "canvas")
        )
        purpose = (
            templates["purposes"].get(item.get("purpose", ""), item.get("purpose", ""))
            if chinese
            else item.get("purpose", "")
        )
        role = (
            templates["role_names"].get(item.get("role", ""), item.get("role", ""))
            if chinese
            else item.get("role", "")
        )
        lines.append(
            templates["source"].format(
                label=item["label"],
                name=owner.get("name")
                or owner.get("key")
                or ("编辑画布" if chinese else "editing canvas"),
                category=category,
                key=owner.get("key") or owner.get("id", ""),
                purpose=purpose,
                role=role,
            )
        )
        if owner.get("category") == "character" and owner.get("key") == target.get("key"):
            identities.append(item["label"])
        if item.get("purpose") == "canvas":
            lines.append(templates["canvas"].format(canvas=item["label"]))
    lines.append(templates["scope"])
    if identities and target.get("category") == "character":
        key = (
            "back_identity"
            if target.get("role") == VisualAssetRole.IDENTITY_BACK.value
            else "identity"
        )
        lines.append(
            templates[key].format(
                name=target.get("name") or target["key"],
                reference=("和" if chinese else " and ").join(identities),
            )
        )
    joiner = "\n" if chinese else " "
    spec["prompt"]["positive"] = joiner.join(lines) + "\n" + spec["prompt"]["positive"]
    spec["reference_inputs"]["prompt_protocol"] = {"name": "reference_generation", "version": 1}
