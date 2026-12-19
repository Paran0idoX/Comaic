"""实际传图顺序冻结后生成参考图编号与身份绑定指令；按工具声明的 label_format 投影，不按模型名硬编码分支。"""

import json
from collections import defaultdict
from typing import Any

from backend.models.enums import (
    ReferenceImageLabelFormat,
    ResolvedOutputLanguage,
    SubjectReferenceView,
    VisualAssetRole,
)
from backend.utils.prompt_loader import PromptLoader

_FACE_DETAIL_ROLES = frozenset(
    {
        VisualAssetRole.IDENTITY_FACE.value,
        VisualAssetRole.IDENTITY_SIDE.value,
    }
)
_BODY_STRUCTURE_ROLES = frozenset(
    {
        VisualAssetRole.IDENTITY_FULL_BODY.value,
        VisualAssetRole.IDENTITY_BACK.value,
    }
)


def _coerce_label_format(
    label_format: ReferenceImageLabelFormat | str | None,
) -> ReferenceImageLabelFormat:
    if isinstance(label_format, ReferenceImageLabelFormat):
        return label_format
    if isinstance(label_format, str):
        try:
            return ReferenceImageLabelFormat(label_format)
        except ValueError:
            pass
    return ReferenceImageLabelFormat.IMAGE_N


def format_reference_label(
    index: int,
    *,
    total: int,
    label_format: ReferenceImageLabelFormat | str | None = ReferenceImageLabelFormat.IMAGE_N,
    chinese: bool = False,
) -> str:
    """按工具声明的 label_format 生成单张或多张参考图的编号标签。"""

    resolved = _coerce_label_format(label_format)
    if resolved == ReferenceImageLabelFormat.PICTURE_N:
        return f"<Picture {index}>"
    if resolved == ReferenceImageLabelFormat.BRACKET_N:
        return f"[{index}]"
    if total > 1:
        return f"<image{index}>"
    return "该参考图" if chinese else "the image"


def apply_reference_prompt(
    spec: dict[str, Any],
    items: list[dict[str, Any]],
    *,
    label_format: ReferenceImageLabelFormat | str | None = ReferenceImageLabelFormat.IMAGE_N,
) -> None:
    """只描述实际保留的参考输入；按工具 label_format 编号，并拆分人物脸部与身形职责防止串脸和照搬站姿。"""
    resolved_label_format = _coerce_label_format(label_format)
    if spec.get("reference_target"):
        _apply_reference_generation_prompt(spec, items, label_format=resolved_label_format)
        return
    chinese = spec.get("prompt_language") == ResolvedOutputLanguage.CHINESE.value
    templates = json.loads(
        PromptLoader.load(
            "qwen21_reference_prompt_zh.json"
            if chinese
            else "qwen21_reference_prompt.json"
        )
    )
    total = len(items)
    identities: dict[str, list[str]] = defaultdict(list)
    face_refs: dict[str, list[str]] = defaultdict(list)
    body_refs: dict[str, list[str]] = defaultdict(list)
    owner_counts: dict[tuple[str, str], int] = defaultdict(int)
    categories_present: set[str] = set()
    lines: list[str] = []
    for index, item in enumerate(items, 1):
        item["label"] = format_reference_label(
            index,
            total=total,
            label_format=resolved_label_format,
            chinese=chinese,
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
        role_value = str(item.get("role") or "")
        if raw_category == "character" and role_value in (_FACE_DETAIL_ROLES | _BODY_STRUCTURE_ROLES):
            identities[owner_key].append(item["label"])
            if role_value in _FACE_DETAIL_ROLES:
                face_refs[owner_key].append(item["label"])
            elif role_value in _BODY_STRUCTURE_ROLES:
                body_refs[owner_key].append(item["label"])

    ref_joiner = "和" if chinese else " and "
    identity_instructions: list[str] = []
    for subject in spec.get("subjects") or []:
        char_key = subject.get("character_key")
        if not char_key or not identities.get(char_key):
            continue
        shot = subject.get("shot") or {}
        is_back = shot.get("reference_view") == SubjectReferenceView.BACK.value
        subject_name = subject.get("name") or char_key
        if is_back:
            identity_instructions.append(
                templates["back_identity"].format(
                    name=subject_name,
                    reference=ref_joiner.join(identities[char_key]),
                )
            )
        elif face_refs.get(char_key) and body_refs.get(char_key) and "identity_split" in templates:
            identity_instructions.append(
                templates["identity_split"].format(
                    name=subject_name,
                    face_reference=ref_joiner.join(face_refs[char_key]),
                    body_reference=ref_joiner.join(body_refs[char_key]),
                )
            )
        elif face_refs.get(char_key) and not body_refs.get(char_key) and "identity_face_only" in templates:
            identity_instructions.append(
                templates["identity_face_only"].format(
                    name=subject_name,
                    face_reference=ref_joiner.join(face_refs[char_key]),
                )
            )
        else:
            identity_instructions.append(
                templates["identity"].format(
                    name=subject_name,
                    reference=ref_joiner.join(identities[char_key]),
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
    spec["reference_inputs"]["prompt_protocol"] = {
        "name": "reference_prompt",
        "version": 5,
        "label_format": resolved_label_format.value,
    }


def _apply_reference_generation_prompt(
    spec: dict[str, Any],
    items: list[dict[str, Any]],
    *,
    label_format: ReferenceImageLabelFormat = ReferenceImageLabelFormat.IMAGE_N,
) -> None:
    """参考原图没有漫画页面动作；按冻结语言与工具 label_format 一次编号说明，保留用户原 Prompt。"""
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
    total = len(items)
    identities: list[str] = []
    lines = [templates["header"]]
    for index, item in enumerate(items, 1):
        item["label"] = format_reference_label(
            index,
            total=total,
            label_format=label_format,
            chinese=chinese,
        )
        owner = item.get("owner") or {}
        category = templates.get("categories", {}).get(
            owner.get("category", "canvas"), owner.get("category", "canvas")
        )
        purpose = templates.get("purposes", {}).get(
            item.get("purpose", ""), item.get("purpose", "")
        )
        role = templates.get("role_names", {}).get(
            item.get("role", ""), item.get("role", "")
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
    spec["reference_inputs"]["prompt_protocol"] = {
        "name": "reference_generation",
        "version": 2,
        "label_format": label_format.value,
    }
