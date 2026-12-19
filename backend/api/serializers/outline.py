"""大纲版本与项目角色基准统一 DTO 序列化器。"""

from __future__ import annotations

from typing import Any

from sqlalchemy import inspect as sa_inspect

from backend.api.schemas.outline import (
    CharacterExtractionDiffItem,
    CharacterExtractionProposalResponse,
    CharacterFieldDiff,
    ExtractedCharacterPayload,
    OutlineReferencedScriptItem,
    OutlineVersionResponse,
    ProjectCharacterResponse,
)
from backend.models.comic import (
    CharacterExtractionProposal,
    OutlineVersion,
    ProjectCharacter,
)


DIFF_COMPARE_FIELDS = (
    "name",
    "role",
    "background",
    "appearance",
    "default_hairstyle",
    "default_clothing",
    "default_accessories",
    "default_color_palette",
)


def project_character_to_response(
    character: ProjectCharacter,
) -> ProjectCharacterResponse:
    return ProjectCharacterResponse(
        id=character.id,
        project_id=character.project_id,
        character_key=character.character_key,
        name=character.name,
        role=character.role,
        background=character.background,
        appearance=character.appearance,
        default_hairstyle=character.default_hairstyle,
        default_clothing=character.default_clothing,
        default_accessories=character.default_accessories,
        default_color_palette=character.default_color_palette,
        visual_type=character.visual_type,
        source=character.source.value,
        status=character.status.value,
        created_at=character.created_at,
        updated_at=character.updated_at,
    )


def outline_version_to_response(
    version: OutlineVersion,
    *,
    referenced_scripts: list[OutlineReferencedScriptItem] | None = None,
) -> OutlineVersionResponse:
    if referenced_scripts is not None:
        refs = list(referenced_scripts)
    elif "scripts" not in sa_inspect(version).unloaded:
        refs = [
            OutlineReferencedScriptItem(id=script.id, title=script.title)
            for script in sorted(version.scripts, key=lambda item: item.id)
        ]
    else:
        refs = []
    return OutlineVersionResponse(
        version_id=version.id,
        target_pages=version.target_pages,
        author_decisions=version.author_decisions,
        project_id=version.project_id,
        version_no=version.version_no,
        outline=version.content,
        source=version.source.value,
        status=version.status.value,
        created_at=version.created_at,
        updated_at=version.updated_at,
        confirmed_at=version.confirmed_at,
        referenced_scripts=refs,
    )


def serialize_outline_version(version: OutlineVersion) -> dict[str, Any]:
    return outline_version_to_response(version).model_dump(mode="json")


def build_character_extraction_proposal_response(
    proposal: CharacterExtractionProposal,
    current_characters: list[ProjectCharacter],
) -> CharacterExtractionProposalResponse:
    """将提取草案与当前最新项目角色实时计算逐字段 Diff，防止人工修改后旧差异失真。"""

    current_by_key = {item.character_key: item for item in current_characters}
    matched_keys: set[str] = set()
    items: list[CharacterExtractionDiffItem] = []

    for raw in proposal.extracted_characters or []:
        extracted = ExtractedCharacterPayload.model_validate(raw)
        existing = current_by_key.get(extracted.character_key)
        if existing is None:
            items.append(
                CharacterExtractionDiffItem(
                    change_type="added",
                    character_key=extracted.character_key,
                    existing_character_id=None,
                    current=None,
                    extracted=extracted,
                    changed_fields=[],
                )
            )
            continue

        matched_keys.add(extracted.character_key)
        changed_fields: list[CharacterFieldDiff] = []
        for field_name in DIFF_COMPARE_FIELDS:
            current_val = str(getattr(existing, field_name, "") or "").strip()
            extracted_val = str(getattr(extracted, field_name, "") or "").strip()
            if current_val != extracted_val:
                changed_fields.append(
                    CharacterFieldDiff(
                        field=field_name,
                        current=current_val,
                        extracted=extracted_val,
                    )
                )
        items.append(
            CharacterExtractionDiffItem(
                change_type="updated" if changed_fields else "unchanged",
                character_key=extracted.character_key,
                existing_character_id=existing.id,
                current=project_character_to_response(existing),
                extracted=extracted,
                changed_fields=changed_fields,
            )
        )

    for existing in current_characters:
        if existing.character_key in matched_keys:
            continue
        items.append(
            CharacterExtractionDiffItem(
                change_type="missing",
                character_key=existing.character_key,
                existing_character_id=existing.id,
                current=project_character_to_response(existing),
                extracted=None,
                changed_fields=[],
            )
        )

    return CharacterExtractionProposalResponse(
        id=proposal.id,
        project_id=proposal.project_id,
        outline_version_id=proposal.outline_version_id,
        job_id=proposal.job_id,
        status=proposal.status.value,
        items=items,
        created_at=proposal.created_at,
        updated_at=proposal.updated_at,
    )
