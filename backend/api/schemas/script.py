from datetime import datetime

from pydantic import BaseModel, Field, model_validator

from backend.api.schemas.jobs import JobResponse
from backend.models.enums import AIOutputLanguage
from backend.models.scene_conditions import SceneConditions
from backend.models.script_review_rules import ScriptReviewEvidence


class GenerateSinglePageScriptRequest(BaseModel):
    """单页脚本生成请求体。"""

    project_id: int = Field(gt=0)
    page_no: int = Field(gt=0)
    total_pages: int = Field(gt=0)
    outline_version_id: int | None = Field(default=None, gt=0)
    user_requirement: str | None = None
    output_language: AIOutputLanguage | None = None


class GenerateBatchScriptRequest(BaseModel):
    """批量脚本生成请求体。"""

    project_id: int = Field(gt=0)
    total_pages: int = Field(gt=0)
    outline_version_id: int | None = Field(default=None, gt=0)
    user_requirement: str | None = None
    output_language: AIOutputLanguage | None = None


class ContinueBatchScriptRequest(BaseModel):
    """继续批量脚本生成请求体。"""

    user_requirement: str | None = None
    output_language: AIOutputLanguage | None = None


class ReviewScriptPagesRequest(BaseModel):
    """复审已落库页面；不传页码时只审查当前未通过页面。"""

    page_nos: list[int] | None = None
    output_language: AIOutputLanguage | None = None


class PageVisualBindingsRequest(BaseModel):
    """省略表示保留；场景和条件不能用 null 清空，空人物列表允许。"""

    scene_id: int | None = Field(default=None, gt=0)
    character_ids: list[int] | None = None
    scene_conditions: SceneConditions | None = None

    @model_validator(mode="after")
    def validate_explicit_bindings(self):
        for name in ("scene_id", "character_ids", "scene_conditions"):
            if name in self.model_fields_set and getattr(self, name) is None:
                raise ValueError(f"{name} cannot be null")
        return self


class CreatePageScriptRequest(PageVisualBindingsRequest):
    """人工新增页面脚本请求体。"""

    page_no: int = Field(gt=0)
    task_id: int | None = Field(default=None, gt=0)
    summary: str
    characters: str
    clothing: str
    scene: str
    composition: str
    character_action: str
    dialogue: str


class UpdatePageScriptRequest(PageVisualBindingsRequest):
    """人工更新页面脚本请求体。"""

    task_id: int | None = Field(default=None, gt=0)
    summary: str
    characters: str
    clothing: str
    scene: str
    composition: str
    character_action: str
    dialogue: str


class PageCharacterBinding(BaseModel):
    id: int
    name: str
    outline_character_id: int | None = None
    outfit_variant_id: int | None = None


class ScriptPageReviewAnnotation(BaseModel):
    """单页逐规则 blocked 监督批注（只读增量透出，来源于最近一次未通过审查结果）。"""

    rule_id: str
    rule_name: str
    reason: str
    source_path: str | None = None
    target_field: str | None = None
    quote: str | None = None
    revision_suggestions: list[str] = Field(default_factory=list)
    evidence: list[ScriptReviewEvidence] = Field(default_factory=list)


class ScriptPageResponse(BaseModel):
    """页面脚本响应体。"""

    id: int
    project_id: int
    section_id: int | None = None
    section_no: int | None = None
    task_id: int | None = None
    scene_id: int | None = None
    scene_key: str | None = None
    character_keys: list[str] = Field(default_factory=list)
    scene_name: str | None = None
    reference_subject_id: int | None = None
    reference_subject_name: str | None = None
    character_bindings: list[PageCharacterBinding] = Field(default_factory=list)
    scene_conditions: SceneConditions = Field(default_factory=SceneConditions)
    page_no: int
    summary: str | None
    characters: str | None
    clothing: str | None
    scene: str | None
    composition: str | None
    character_action: str | None
    dialogue: str | None
    status: str
    script_source: str = "generated"
    script_review_status: str
    script_review_error: str | None = None
    script_review_annotations: list[ScriptPageReviewAnnotation] = Field(default_factory=list)
    created_at: datetime
    updated_at: datetime


class ScriptSectionResponse(BaseModel):
    """脚本分段响应体。"""

    id: int
    task_id: int
    section_no: int
    page_start: int
    page_end: int
    title: str
    description: str
    status: str
    error_message: str | None = None
    created_at: datetime
    updated_at: datetime
    pages: list[ScriptPageResponse] = Field(default_factory=list)


class ScriptTaskResponse(BaseModel):
    """分页脚本生成任务响应体。"""

    id: int
    project_id: int
    outline_version_id: int | None
    status: str
    mode: str
    total_pages: int
    target_page_no: int | None
    user_requirement: str | None
    section_plan: str | None
    error_code: str | None = None
    error_message: str | None
    created_at: datetime
    updated_at: datetime


class ScriptTaskJobResponse(BaseModel):
    """分页脚本生成/续跑/复审启动接口统一 202 响应：包含后台 Job 与脚本任务记录。"""

    job: JobResponse
    task: ScriptTaskResponse


class ScriptPageListResponse(BaseModel):
    """项目页面脚本列表响应体。"""

    items: list[ScriptPageResponse]


class ScriptSectionListResponse(BaseModel):
    """脚本任务分段列表响应体。"""

    items: list[ScriptSectionResponse]


class ScriptSceneResponse(BaseModel):
    """脚本任务内的中心化场景设定响应体。"""

    id: int
    task_id: int
    scene_key: str
    name: str
    location_type: str
    time_of_day: str
    lighting: str
    weather: str
    environment_details: str
    color_palette: str
    negative_constraints: str
    selected_visual_version_id: int | None = None
    reference_subject_id: int | None = None
    created_at: datetime
    updated_at: datetime


class ScriptSceneListResponse(BaseModel):
    """脚本任务场景设定列表响应体。"""

    items: list[ScriptSceneResponse]


class ScriptCharacterResponse(BaseModel):
    """脚本分段内的角色细化设定响应体。"""

    id: int
    task_id: int | None
    section_id: int
    section_no: int | None = None
    outline_character_id: int | None = None
    outfit_variant_id: int | None = None
    character_key: str
    name: str
    section_role: str
    current_hairstyle: str
    current_clothing: str
    current_accessories: str
    current_state: str
    emotion: str
    temporary_changes: str
    negative_constraints: str
    outline_character: dict | None = None
    created_at: datetime
    updated_at: datetime


class ScriptCharacterListResponse(BaseModel):
    """脚本任务角色设定列表响应体。"""

    items: list[ScriptCharacterResponse]
