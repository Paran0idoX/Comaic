"""参考图正向提示词直出的结构化模型定义。"""

from __future__ import annotations

from pydantic import BaseModel, Field


class CharacterReferencePromptsOutput(BaseModel):
    """单个人物（含可选造型）的 4 个标准视角正向提示词。"""

    identity_face: str = Field(
        min_length=1,
        description="正面脸部近景（头肩特写）参考图正向提示词，清晰展示五官、发型与面部特征，纯简背景，无剧情动作。",
    )
    identity_full_body: str = Field(
        min_length=1,
        description="正面全身站姿参考图正向提示词，从头到脚完整入镜，清晰展示体型、服装层级、鞋履与配饰，纯简背景。",
    )
    identity_side: str = Field(
        min_length=1,
        description="侧面全身站姿参考图正向提示词，清晰展示侧脸轮廓、发长与服装侧面结构，纯简背景。",
    )
    identity_back: str = Field(
        min_length=1,
        description="背面全身站姿参考图正向提示词，清晰展示后脑发型、背部服装细节与廓形，纯简背景。",
    )


class SceneReferencePromptOutput(BaseModel):
    """固定场景的主参考图正向提示词。"""

    scene_master: str = Field(
        min_length=1,
        description="固定空镜场景参考图正向提示词，展示建筑结构、空间布局、固定陈设、材质与固有色彩，无人物。",
    )


class PropReferencePromptOutput(BaseModel):
    """固定物品/道具的参考图正向提示词。"""

    prop_reference: str = Field(
        min_length=1,
        description="单件物品产品级参考图正向提示词，清晰展示外观、材质、颜色与结构细节，居中于简洁背景，无人物。",
    )
