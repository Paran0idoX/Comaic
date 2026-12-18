"""参考图批量输入的互斥范围；预览与任务创建共用相同规则。"""

from backend.models.enums import VisualAssetRole, VisualEntityType


def reference_selection_slots(
    *,
    entity_type: VisualEntityType,
    character_id: int | None = None,
    scene_id: int | None = None,
    prop_id: int | None = None,
    outfit_variant_id: int | None = None,
    roles: list[VisualAssetRole] | tuple[VisualAssetRole, ...],
    **_,
) -> set[tuple]:
    """身体图按造型区分，脸部按人物共用；同槽用途不能在一批内重复生成。"""

    owner_id = (
        character_id
        if entity_type == VisualEntityType.CHARACTER
        else (scene_id if entity_type == VisualEntityType.SCENE else prop_id)
    )
    return {
        (
            entity_type,
            owner_id,
            role,
            outfit_variant_id
            if entity_type == VisualEntityType.CHARACTER
            and role != VisualAssetRole.IDENTITY_FACE
            else None,
        )
        for role in roles
    }
