"""参考图目录与用途定义。"""

from __future__ import annotations

from backend.models.enums import VisualAssetRole, VisualEntityType


CHARACTER_ROLES = (
    VisualAssetRole.IDENTITY_FACE,
    VisualAssetRole.IDENTITY_FULL_BODY,
    VisualAssetRole.IDENTITY_SIDE,
    VisualAssetRole.IDENTITY_BACK,
)
DEFAULT_CHARACTER_ROLES = (
    VisualAssetRole.IDENTITY_FACE,
    VisualAssetRole.IDENTITY_FULL_BODY,
)
REFERENCE_CATALOG = {
    VisualEntityType.CHARACTER: CHARACTER_ROLES,
    VisualEntityType.SCENE: (VisualAssetRole.SCENE_MASTER,),
    VisualEntityType.PROP: (VisualAssetRole.PROP_REFERENCE,),
}


def selected_task_roles(task) -> tuple[VisualAssetRole, ...]:
    """从任务冻结的用途列表恢复视角；缺省时回退到已落库 runs。"""

    values = list(task.selected_roles or [])
    if not values:
        values = list(dict.fromkeys(run.role.value for run in task.runs))
    return tuple(VisualAssetRole(value) for value in values)
