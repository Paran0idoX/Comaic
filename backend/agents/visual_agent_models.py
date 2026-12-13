from pydantic import BaseModel, Field, model_validator

from backend.models.enums import (
    SubjectReferenceFraming,
    SubjectReferenceView,
)


class NormalizedBox(BaseModel):
    """0-1 归一化主体区域。"""

    x: float = Field(ge=0, le=1)
    y: float = Field(ge=0, le=1)
    width: float = Field(gt=0, le=1)
    height: float = Field(gt=0, le=1)

    @model_validator(mode="after")
    def validate_bounds(self):
        if self.x + self.width > 1.000001 or self.y + self.height > 1.000001:
            raise ValueError("subject region must remain inside the normalized canvas")
        return self


class SubjectShotPlan(BaseModel):
    """单个出场角色在当前镜头中的参考选图元数据。"""

    character_key: str
    reference_view: SubjectReferenceView = SubjectReferenceView.UNKNOWN
    reference_framing: SubjectReferenceFraming = SubjectReferenceFraming.UNKNOWN
    depth_order: int = Field(ge=0)
    visible_prop_keys: list[str] = Field(
        default_factory=list,
        description="该人物处实际可见且属于输入 prop_catalog 的物品 key；每个 key 在全部 subject/scene 中最多出现一次。目录外物品只写在 positive_prompt 中。",
    )
    region: NormalizedBox | None = None


class SceneShotPlan(BaseModel):
    """当前镜头的场景背景可见性与目录物品归属。"""

    background_visible: bool = True
    visible_prop_keys: list[str] = Field(
        default_factory=list,
        description="场景中实际可见且属于输入 prop_catalog 的物品 key；每个 key 在全部 subject/scene 中最多出现一次。目录外物品只写在 positive_prompt 中。",
    )


class ShotPlanResponse(BaseModel):
    """ShotPlanner 单次调用的结构化输出：参考选图元数据与目标格式正向 Prompt。"""

    subjects: list[SubjectShotPlan] = Field(default_factory=list)
    scene: SceneShotPlan
    positive_prompt: str = Field(
        min_length=1,
        description="按目标 prompt_type 和输出语言直接生成的完整生图正向提示词，不包含负向词、对白文字、气泡或分镜框。",
    )
    control_requirements: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_response(self):
        if not self.positive_prompt.strip():
            raise ValueError("shot plan positive_prompt cannot be empty")
        keys = [subject.character_key for subject in self.subjects]
        if len(keys) != len(set(keys)):
            raise ValueError("shot plan contains duplicate character_key")
        return self
