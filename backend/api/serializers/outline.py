"""大纲与角色基准统一 DTO 序列化器：确保 HTTP 响应与后台 Job 事件载荷字段完全一致。"""

from __future__ import annotations

from typing import Any

from backend.api.schemas.outline import (
    OutlineCharacterResponse,
    OutlineVersionResponse,
)
from backend.models.comic import OutlineCharacter, OutlineVersion


def outline_character_to_response(character: OutlineCharacter) -> OutlineCharacterResponse:
    """把大纲角色基准设定 ORM 对象转换为 API 响应。"""

    return OutlineCharacterResponse(
        id=character.id,
        outline_version_id=character.outline_version_id,
        character_key=character.character_key,
        name=character.name,
        role=character.role,
        background=character.background,
        appearance=character.appearance,
        negative_constraints=character.negative_constraints,
        default_hairstyle=character.default_hairstyle,
        default_clothing=character.default_clothing,
        default_accessories=character.default_accessories,
        default_color_palette=character.default_color_palette,
        created_at=character.created_at,
        updated_at=character.updated_at,
    )


def outline_version_to_response(version: OutlineVersion) -> OutlineVersionResponse:
    """把大纲版本 ORM 对象转换为前端稳定使用的响应结构。"""

    return OutlineVersionResponse(
        version_id=version.id,
        version_no=version.version_no,
        outline=version.content,
        status=version.status.value,
        created_at=version.created_at,
        confirmed_at=version.confirmed_at,
        characters=[
            outline_character_to_response(character)
            for character in sorted(version.characters, key=lambda item: item.character_key)
        ],
    )


def serialize_outline_version(version: OutlineVersion) -> dict[str, Any]:
    """序列化为 JSON 友好字典，供 outline_snapshot Job 事件与结果快照复用。"""

    return outline_version_to_response(version).model_dump(mode="json")
