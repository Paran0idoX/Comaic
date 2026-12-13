"""分页脚本统一 DTO 序列化器：确保 HTTP 响应与 job_event 载荷字段完全一致。"""

from __future__ import annotations

import json
import re
from typing import Any

from pydantic import ValidationError

from backend.api.schemas.script import (
    ScriptCharacterResponse,
    ScriptPageResponse,
    ScriptPageReviewAnnotation,
    ScriptSceneResponse,
    ScriptSectionResponse,
    ScriptTaskResponse,
)
from backend.models.comic import (
    ComicPage,
    ScriptCharacter,
    ScriptGenerationTask,
    ScriptScene,
    ScriptSection,
)
from backend.models.enums import PageScriptSource, ScriptReviewDecision
from backend.models.scene_conditions import page_binding_payload
from backend.models.script_review_rules import ScriptReviewEvidence


_PAGE_POINTER_RE = re.compile(r"^/pages/\d+/(.+)$")
_PAGE_DIRECT_FIELDS = frozenset(
    {
        "scene_key",
        "summary",
        "characters",
        "clothing",
        "scene",
        "composition",
        "character_action",
        "dialogue",
    }
)
_SCENE_CONDITION_SUBFIELDS = frozenset({"time_of_day", "weather", "lighting", "atmosphere"})


def parse_page_pointer_target_field(source_path: str | None) -> str | None:
    """将监督证据中的 JSON Pointer 归一化为页面字段路径，便于前端定位到具体表单项。"""

    if not isinstance(source_path, str):
        return None
    match = _PAGE_POINTER_RE.match(source_path.strip())
    if match is None:
        return None
    segments = [
        token.replace("~1", "/").replace("~0", "~")
        for token in match.group(1).split("/")
    ]
    if not segments:
        return None
    head = segments[0]
    if head in _PAGE_DIRECT_FIELDS:
        return head
    if head == "character_keys":
        return "character_keys"
    if head == "scene_conditions":
        if len(segments) >= 2 and segments[1] in _SCENE_CONDITION_SUBFIELDS:
            return f"scene_conditions.{segments[1]}"
        return "scene_conditions"
    return None


def extract_blocked_review_annotations(
    review: dict[str, Any] | None,
    *,
    rule_names: dict[str, str] | None = None,
) -> list[ScriptPageReviewAnnotation]:
    """从单页监督结论中提取逐规则 blocked 批注；通过或无逐项结果时返回空列表。"""

    if not isinstance(review, dict) or review.get("passed") is True:
        return []
    raw_results = review.get("rule_results")
    if not isinstance(raw_results, list):
        return []
    raw_page_no = review.get("page_no")
    page_prefix = (
        f"/pages/{raw_page_no}/"
        if isinstance(raw_page_no, int) and not isinstance(raw_page_no, bool) and raw_page_no > 0
        else None
    )
    resolved_names = rule_names or {}
    annotations: list[ScriptPageReviewAnnotation] = []
    for item in raw_results:
        if not isinstance(item, dict):
            continue
        decision = str(item.get("decision") or "").strip().lower()
        if decision != ScriptReviewDecision.BLOCKED.value:
            continue
        rule_id = str(item.get("rule_id") or "").strip()
        if not rule_id:
            continue
        reason = str(item.get("reason") or "").strip()
        evidence_list: list[ScriptReviewEvidence] = []
        raw_evidence = item.get("evidence")
        if isinstance(raw_evidence, list):
            for entry in raw_evidence:
                if not isinstance(entry, dict):
                    continue
                try:
                    evidence_list.append(ScriptReviewEvidence.model_validate(entry))
                except ValidationError:
                    continue
        primary_evidence: ScriptReviewEvidence | None = None
        if page_prefix is not None:
            primary_evidence = next(
                (entry for entry in evidence_list if entry.source_path.startswith(page_prefix)),
                None,
            )
        if primary_evidence is None:
            primary_evidence = next(
                (entry for entry in evidence_list if _PAGE_POINTER_RE.match(entry.source_path)),
                evidence_list[0] if evidence_list else None,
            )
        raw_suggestions = item.get("revision_suggestions")
        suggestions = (
            [str(entry).strip() for entry in raw_suggestions if str(entry).strip()]
            if isinstance(raw_suggestions, list)
            else []
        )
        source_path = primary_evidence.source_path if primary_evidence is not None else None
        annotations.append(
            ScriptPageReviewAnnotation(
                rule_id=rule_id,
                rule_name=resolved_names.get(rule_id) or rule_id,
                reason=reason,
                source_path=source_path,
                target_field=parse_page_pointer_target_field(source_path),
                quote=primary_evidence.quote if primary_evidence is not None else None,
                revision_suggestions=suggestions,
                evidence=evidence_list,
            )
        )
    return annotations


def task_to_response(task: ScriptGenerationTask) -> ScriptTaskResponse:
    """把脚本任务 ORM 对象转换为 API 响应。"""

    return ScriptTaskResponse(
        id=task.id,
        project_id=task.project_id,
        outline_version_id=task.outline_version_id,
        status=task.status.value,
        mode=task.mode.value,
        total_pages=task.total_pages,
        target_page_no=task.target_page_no,
        user_requirement=task.user_requirement,
        section_plan=(
            json.dumps(task.section_plan, ensure_ascii=False)
            if isinstance(task.section_plan, (list, dict))
            else task.section_plan
        ),
        error_code=getattr(task, "error_code", None),
        error_message=task.error_message,
        created_at=task.created_at,
        updated_at=task.updated_at,
    )


def page_to_response(
    page: ComicPage,
    *,
    review_annotations: list[ScriptPageReviewAnnotation] | None = None,
) -> ScriptPageResponse:
    """把页面 ORM 对象转换为脚本页面响应。"""

    raw_source = getattr(page, "script_source", PageScriptSource.GENERATED)
    script_source = raw_source.value if isinstance(raw_source, PageScriptSource) else str(raw_source)
    return ScriptPageResponse(
        id=page.id,
        project_id=page.project_id,
        section_id=page.section_id,
        section_no=page.section.section_no if page.section is not None else None,
        task_id=page.section.task_id if page.section is not None else None,
        scene_id=page.scene_id,
        **page_binding_payload(page),
        scene_key=page.script_scene.scene_key if page.script_scene is not None else None,
        character_keys=[
            character.character_key
            for character in sorted(page.visual_characters, key=lambda item: item.character_key)
        ],
        page_no=page.page_no,
        summary=page.summary,
        characters=page.characters,
        clothing=page.clothing,
        scene=page.scene,
        composition=page.composition,
        character_action=page.character_action,
        dialogue=page.dialogue,
        status=page.status.value,
        script_source=script_source,
        script_review_status=page.script_review_status.value,
        script_review_error=page.script_review_error,
        script_review_annotations=list(review_annotations or []),
        created_at=page.created_at,
        updated_at=page.updated_at,
    )


def scene_to_response(scene: ScriptScene) -> ScriptSceneResponse:
    """把中心化场景设定 ORM 对象转换为 API 响应。"""

    return ScriptSceneResponse(
        id=scene.id,
        task_id=scene.task_id,
        scene_key=scene.scene_key,
        name=scene.name,
        location_type=scene.location_type,
        time_of_day=scene.time_of_day,
        lighting=scene.lighting,
        weather=scene.weather,
        environment_details=scene.environment_details,
        color_palette=scene.color_palette,
        negative_constraints=scene.negative_constraints,
        selected_visual_version_id=scene.selected_visual_version_id,
        reference_subject_id=scene.reference_subject_id,
        created_at=scene.created_at,
        updated_at=scene.updated_at,
    )


def character_to_response(character: ScriptCharacter) -> ScriptCharacterResponse:
    """把分段角色设定 ORM 对象转换为 API 响应。"""

    outline_character = character.outline_character

    return ScriptCharacterResponse(
        id=character.id,
        task_id=character.section.task_id if character.section is not None else None,
        section_id=character.section_id,
        section_no=character.section.section_no if character.section is not None else None,
        outline_character_id=character.outline_character_id,
        outfit_variant_id=character.outfit_variant_id,
        character_key=character.character_key,
        name=character.name,
        section_role=character.section_role,
        current_hairstyle=character.current_hairstyle,
        current_clothing=character.current_clothing,
        current_accessories=character.current_accessories,
        current_state=character.current_state,
        emotion=character.emotion,
        temporary_changes=character.temporary_changes,
        negative_constraints=character.negative_constraints,
        outline_character=(
            {
                "character_key": outline_character.character_key,
                "name": outline_character.name,
                "role": outline_character.role,
                "background": outline_character.background,
                "appearance": outline_character.appearance,
                "negative_constraints": outline_character.negative_constraints,
                "default_hairstyle": outline_character.default_hairstyle,
                "default_clothing": outline_character.default_clothing,
                "default_accessories": outline_character.default_accessories,
                "default_color_palette": outline_character.default_color_palette,
                "visual_type": outline_character.visual_type.value,
            }
            if outline_character is not None
            else None
        ),
        created_at=character.created_at,
        updated_at=character.updated_at,
    )


def section_to_response(
    section: ScriptSection,
    *,
    include_pages: bool = True,
    annotations_by_page_id: dict[int, list[ScriptPageReviewAnnotation]] | None = None,
) -> ScriptSectionResponse:
    """把脚本分段 ORM 对象转换为 API 响应。"""

    annotation_map = annotations_by_page_id or {}
    pages = (
        [
            page_to_response(page, review_annotations=annotation_map.get(page.id))
            for page in sorted(section.pages, key=lambda item: item.page_no)
        ]
        if include_pages
        else []
    )
    return ScriptSectionResponse(
        id=section.id,
        task_id=section.task_id,
        section_no=section.section_no,
        page_start=section.page_start,
        page_end=section.page_end,
        title=section.title,
        description=section.description,
        status=section.status.value,
        error_message=section.error_message,
        created_at=section.created_at,
        updated_at=section.updated_at,
        pages=pages,
    )


def serialize_script_page(
    page: ComicPage,
    *,
    review_annotations: list[ScriptPageReviewAnnotation] | None = None,
) -> dict[str, Any]:
    """生成与 HTTP ScriptPageResponse 完全一致的 JSON 字典，供 job_event 使用。"""

    return page_to_response(page, review_annotations=review_annotations).model_dump(mode="json")


def serialize_script_section(
    section: ScriptSection,
    *,
    include_pages: bool = False,
) -> dict[str, Any]:
    """生成与 HTTP ScriptSectionResponse 完全一致的 JSON 字典，供 job_event 使用。"""

    return section_to_response(section, include_pages=include_pages).model_dump(mode="json")


def serialize_script_task(task: ScriptGenerationTask) -> dict[str, Any]:
    """生成与 HTTP ScriptTaskResponse 完全一致的 JSON 字典。"""

    return task_to_response(task).model_dump(mode="json")
