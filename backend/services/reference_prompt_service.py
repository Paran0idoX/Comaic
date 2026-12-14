"""实际传图顺序冻结后生成参考图编号与身份绑定指令；不按模型名或 Provider 分支。"""

import json
from collections import defaultdict
from typing import Any

from backend.models.enums import ResolvedOutputLanguage, SubjectReferenceView, VisualAssetRole
from backend.utils.prompt_loader import PromptLoader


def apply_reference_prompt(spec: dict[str, Any], items: list[dict[str, Any]]) -> None:
    """只描述实际保留的参考输入；单图自然引用，多图编号，保留原有正向 Prompt。"""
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
    lines: list[str] = []
    for index, item in enumerate(items, 1):
        item["label"] = (
            f"<image{index}>" if multiple else ("该参考图" if chinese else "the image")
        )
        owner = item.get("owner") or {}
        lines.append(
            templates["source"].format(
                label=item["label"],
                name=owner.get("name")
                or owner.get("key")
                or ("编辑画布" if chinese else "editing canvas"),
                category=(
                    templates["categories"].get(
                        owner.get("category", "canvas"), "参考对象"
                    )
                    if chinese
                    else owner.get("category", "canvas")
                ),
                key=owner.get("key") or owner.get("id", ""),
                purpose=(
                    templates["purposes"].get(item.get("purpose", ""), "图像参考")
                    if chinese
                    else item.get("purpose", "")
                ),
                role=(
                    templates["role_names"].get(item.get("role", ""), "画面外观")
                    if chinese
                    else item.get("role", "")
                ),
                reason=item.get("reason", ""),
            )
        )
        if owner.get("category") == "character" and item.get("role") in {
            VisualAssetRole.IDENTITY_FACE.value,
            VisualAssetRole.IDENTITY_FULL_BODY.value,
            VisualAssetRole.IDENTITY_SIDE.value,
            VisualAssetRole.IDENTITY_BACK.value,
        }:
            identities[owner.get("key", "")].append(item["label"])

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
    joiner = "\n" if chinese else " "
    instructions = joiner.join(
        [
            templates["canvas_header" if canvas else "header"],
            *lines,
            templates["canvas_scope"].format(canvas=canvas["label"])
            if canvas
            else templates["source_scope"],
            templates["ownership"],
            templates["roles"],
            *identity_instructions,
        ]
    )
    prompt = spec.setdefault("prompt", {})
    prompt["positive"] = instructions + "\n" + str(prompt.get("positive") or "")
    spec["reference_inputs"]["prompt_protocol"] = {"name": "qwen_image_2_1", "version": 3}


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
