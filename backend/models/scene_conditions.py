"""页面环境条件及关联摘要；固定地点与当前时刻的条件分别读取。"""

from typing import Any

from pydantic import BaseModel, ConfigDict


class SceneConditions(BaseModel):
    """自由文本条件，不把天气、时段或光照固化成地点身份。"""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    time_of_day: str = ""
    weather: str = ""
    lighting: str = ""
    atmosphere: str = ""


def page_scene_conditions(page: Any) -> dict[str, str]:
    """每页场景条件仅从页面显式记录读取；未设置时返回空条件。"""

    stored = getattr(page, "scene_conditions", None)
    if stored is not None:
        return SceneConditions.model_validate(stored).model_dump()
    return SceneConditions().model_dump()


def page_binding_payload(page: Any) -> dict[str, Any]:
    """HTTP 与 SSE 共用关联摘要，前端无需通过 key 猜测条目归属。"""

    bound_scene = getattr(page, "bound_scene", None)
    planned_scene = getattr(page, "planned_scene", None)
    return {
        "planned_scene_key": planned_scene.scene_key if planned_scene is not None else None,
        "planned_scene_name": planned_scene.name if planned_scene is not None else None,
        "scene_key": bound_scene.scene_key if bound_scene is not None else None,
        "scene_name": bound_scene.name if bound_scene is not None else None,
        "scene_conditions": page_scene_conditions(page),
        "character_bindings": [
            {
                "id": item.id,
                "character_id": item.character_id,
                "character_key": item.character.character_key if item.character is not None else "",
                "name": item.character.name if item.character is not None else "",
                "outfit_variant_id": item.outfit_variant_id,
            }
            for item in sorted(
                page.visual_characters,
                key=lambda value: (
                    value.character.character_key if value.character is not None else "",
                    value.id,
                ),
            )
        ],
    }
