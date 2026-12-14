"""剧本、分段规划与分页脚本统一 DTO 序列化器。"""

from __future__ import annotations

import re
from typing import Any

from pydantic import ValidationError

from backend.api.schemas.script import (
    ComicScriptResponse,
    ScriptPageResponse,
    ScriptPageReviewAnnotation,
    ScriptSectionCharacterResponse,
    ScriptSectionResponse,
    ScriptSectionSceneItem,
)
from backend.models.comic import (
    ComicPage,
    ComicScript,
    ProjectScene,
    ScriptSection,
    ScriptSectionCharacter,
)
from backend.models.enums import (
    PageScriptReviewStatus,
    PageScriptSource,
    ScriptReviewDecision,
)
from backend.models.scene_conditions import page_binding_payload
from backend.models.script_review_rules import ScriptReviewEvidence


_PAGE_POINTER_RE = re.compile(r"^/pages/\d+/(.+)$")
_PAGE_DIRECT_FIELDS = frozenset(
    {
        "scene_key",
        "visual_description",
        "composition",
        "temporary_state",
        "dialogue",
    }
)
_SCENE_CONDITION_SUBFIELDS = frozenset(
    {"time_of_day", "weather", "lighting", "atmosphere"}
)


def parse_page_pointer_target_field(source_path: str | None) -> str | None:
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
    if not isinstance(review, dict) or review.get("passed") is True:
        return []
    raw_results = review.get("rule_results")
    if not isinstance(raw_results, list):
        return []
    raw_page_no = review.get("page_no")
    page_prefix = (
        f"/pages/{raw_page_no}/"
        if isinstance(raw_page_no, int)
        and not isinstance(raw_page_no, bool)
        and raw_page_no > 0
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
                (
                    entry
                    for entry in evidence_list
                    if entry.source_path.startswith(page_prefix)
                ),
                None,
            )
        if primary_evidence is None:
            primary_evidence = next(
                (
                    entry
                    for entry in evidence_list
                    if _PAGE_POINTER_RE.match(entry.source_path)
                ),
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


def script_to_response(
    script: ComicScript,
    *,
    section_count: int | None = None,
    ready_page_count: int | None = None,
    passed_page_count: int | None = None,
    last_output_language: str | None = None,
    generated_image_count: int | None = None,
    selected_image_count: int | None = None,
) -> ComicScriptResponse:
    if section_count is None:
        section_count = len(script.sections)
    pages: list[ComicPage] | None = None
    if (
        ready_page_count is None
        or passed_page_count is None
        or generated_image_count is None
        or selected_image_count is None
    ):
        pages = list(script.pages)
    if ready_page_count is None:
        assert pages is not None
        ready_page_count = sum(
            1 for page in pages if bool((page.visual_description or "").strip())
        )
    if passed_page_count is None:
        assert pages is not None
        passed_page_count = sum(
            1
            for page in pages
            if bool((page.visual_description or "").strip())
            and page.script_review_status == PageScriptReviewStatus.PASSED
        )
    if generated_image_count is None:
        assert pages is not None
        generated_image_count = sum(len(page.images) for page in pages)
    if selected_image_count is None:
        assert pages is not None
        selected_image_count = sum(
            1 for page in pages if page.selected_image_id is not None
        )
    return ComicScriptResponse(
        id=script.id,
        project_id=script.project_id,
        outline_version_id=script.outline_version_id,
        outline_version_no=(
            script.outline_version.version_no
            if script.outline_version is not None
            else None
        ),
        title=script.title,
        total_pages=script.total_pages,
        user_requirement=script.user_requirement,
        plan_status=script.plan_status.value,
        plan_confirmed_at=script.plan_confirmed_at,
        section_count=section_count,
        ready_page_count=ready_page_count,
        passed_page_count=passed_page_count,
        last_output_language=last_output_language,
        generated_image_count=generated_image_count,
        selected_image_count=selected_image_count,
        created_at=script.created_at,
        updated_at=script.updated_at,
    )


def scene_item_to_response(scene: ProjectScene) -> ScriptSectionSceneItem:
    return ScriptSectionSceneItem(
        id=scene.id,
        project_id=scene.project_id,
        scene_key=scene.scene_key,
        name=scene.name,
        location_type=scene.location_type,
        environment_details=scene.environment_details,
        color_palette=scene.color_palette,
        status=scene.status.value,
    )


def section_character_to_response(
    item: ScriptSectionCharacter,
) -> ScriptSectionCharacterResponse:
    baseline = item.character
    return ScriptSectionCharacterResponse(
        id=item.id,
        script_id=item.section.script_id if item.section is not None else None,
        section_id=item.section_id,
        section_no=item.section.section_no if item.section is not None else None,
        character_id=item.character_id,
        outfit_variant_id=item.outfit_variant_id,
        character_key=baseline.character_key if baseline is not None else "",
        name=baseline.name if baseline is not None else "",
        section_role=item.section_role,
        current_hairstyle=item.current_hairstyle,
        current_clothing=item.current_clothing,
        current_accessories=item.current_accessories,
        temporary_changes=item.temporary_changes,
        baseline_character=(
            {
                "id": baseline.id,
                "character_key": baseline.character_key,
                "name": baseline.name,
                "role": baseline.role,
                "background": baseline.background,
                "appearance": baseline.appearance,
                "default_hairstyle": baseline.default_hairstyle,
                "default_clothing": baseline.default_clothing,
                "default_accessories": baseline.default_accessories,
                "default_color_palette": baseline.default_color_palette,
                "visual_type": baseline.visual_type.value,
            }
            if baseline is not None
            else None
        ),
        created_at=item.created_at,
        updated_at=item.updated_at,
    )


def page_to_response(
    page: ComicPage,
    *,
    review_annotations: list[ScriptPageReviewAnnotation] | None = None,
) -> ScriptPageResponse:
    raw_source = getattr(page, "script_source", PageScriptSource.GENERATED)
    script_source = (
        raw_source.value if isinstance(raw_source, PageScriptSource) else str(raw_source)
    )
    has_script = bool((page.visual_description or "").strip())
    plan_outdated = (
        has_script
        and page.script_plan_version is not None
        and page.script_plan_version < page.plan_version
    )
    bindings = page_binding_payload(page)
    return ScriptPageResponse(
        id=page.id,
        project_id=page.project_id,
        script_id=page.script_id,
        section_id=page.section_id,
        section_no=page.section.section_no if page.section is not None else None,
        page_no=page.page_no,
        planned_scene_id=page.planned_scene_id,
        planned_scene_key=bindings["planned_scene_key"],
        planned_scene_name=bindings["planned_scene_name"],
        plan_beat=page.plan_beat or "",
        plan_version=page.plan_version,
        plan_outdated=plan_outdated,
        scene_id=page.scene_id,
        scene_key=bindings["scene_key"],
        scene_name=bindings["scene_name"],
        character_keys=[entry["character_key"] for entry in bindings["character_bindings"]],
        character_bindings=bindings["character_bindings"],
        scene_conditions=bindings["scene_conditions"],
        visual_description=page.visual_description,
        composition=page.composition,
        temporary_state=page.temporary_state,
        dialogue=page.dialogue,
        status=page.status.value,
        script_source=script_source,
        script_plan_version=page.script_plan_version,
        script_review_status=page.script_review_status.value,
        script_review_error=page.script_review_error,
        script_review_annotations=list(review_annotations or []),
        created_at=page.created_at,
        updated_at=page.updated_at,
    )


def section_to_response(
    section: ScriptSection,
    *,
    include_pages: bool = True,
    annotations_by_page_id: dict[int, list[ScriptPageReviewAnnotation]] | None = None,
) -> ScriptSectionResponse:
    annotation_map = annotations_by_page_id or {}
    pages = (
        [
            page_to_response(page, review_annotations=annotation_map.get(page.id))
            for page in sorted(section.pages, key=lambda item: item.page_no)
        ]
        if include_pages
        else []
    )
    scenes = [
        scene_item_to_response(scene)
        for scene in sorted(section.scenes, key=lambda item: (item.scene_key, item.id))
    ]
    characters = [
        section_character_to_response(item)
        for item in sorted(
            section.characters,
            key=lambda value: (
                value.character.character_key if value.character is not None else "",
                value.id,
            ),
        )
    ]
    return ScriptSectionResponse(
        id=section.id,
        script_id=section.script_id,
        section_no=section.section_no,
        page_start=section.page_start,
        page_end=section.page_end,
        title=section.title,
        description=section.description,
        writing_status=section.writing_status.value,
        error_code=section.error_code,
        scenes=scenes,
        characters=characters,
        pages=pages,
        created_at=section.created_at,
        updated_at=section.updated_at,
    )


def serialize_script_page(
    page: ComicPage,
    *,
    review_annotations: list[ScriptPageReviewAnnotation] | None = None,
) -> dict[str, Any]:
    return page_to_response(page, review_annotations=review_annotations).model_dump(
        mode="json"
    )


def serialize_script_section(
    section: ScriptSection,
    *,
    include_pages: bool = False,
) -> dict[str, Any]:
    return section_to_response(section, include_pages=include_pages).model_dump(
        mode="json"
    )


def serialize_comic_script(script: ComicScript) -> dict[str, Any]:
    return script_to_response(script).model_dump(mode="json")
