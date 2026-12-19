"""剧本、分段规划（Step 1）与分页脚本（Step 2）API Schema。"""

from __future__ import annotations

from datetime import datetime

from pydantic import AwareDatetime
from pydantic import BaseModel, Field, model_validator

from backend.api.schemas.jobs import JobResponse
from backend.models.enums import AIOutputLanguage
from backend.models.scene_conditions import SceneConditions
from backend.models.script_review_rules import ScriptReviewEvidence


# ---------------------------------------------------------------------------
# 剧本容器（ComicScript）
# ---------------------------------------------------------------------------


class CreateComicScriptRequest(BaseModel):
    outline_version_id: int | None = Field(default=None, gt=0)
    title: str = Field(default="", max_length=255)
    total_pages: int = Field(gt=0, le=500)
    user_requirement: str | None = None


class UpdateComicScriptRequest(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=255)
    total_pages: int | None = Field(default=None, gt=0, le=500)
    user_requirement: str | None = None


class ComicScriptResponse(BaseModel):
    id: int
    project_id: int
    outline_version_id: int | None
    outline_version_no: int | None = None
    title: str
    total_pages: int
    user_requirement: str | None = None
    plan_status: str
    plan_confirmed_at: datetime | None = None
    section_count: int = 0
    ready_page_count: int = 0
    passed_page_count: int = 0
    last_output_language: str | None = None
    generated_image_count: int = 0
    selected_image_count: int = 0
    created_at: datetime
    updated_at: datetime


class ComicScriptJobResponse(BaseModel):
    """规划/写稿/复审启动接口统一 202 响应：包含后台 Job 与剧本摘要。"""

    job: JobResponse
    script: ComicScriptResponse
    skipped_manual_page_nos: list[int] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Step 1：分段规划生成、人工编辑与确认
# ---------------------------------------------------------------------------


class GenerateScriptPlanRequest(BaseModel):
    user_requirement: str | None = None
    output_language: AIOutputLanguage | None = None


class SectionCharacterPlanInput(BaseModel):
    id: int | None = Field(default=None, gt=0)
    character_id: int = Field(gt=0)
    outfit_variant_id: int | None = Field(default=None, gt=0)
    section_role: str = ""
    current_hairstyle: str = ""
    current_clothing: str = ""
    current_accessories: str = ""
    temporary_changes: str = ""


class PagePlanInput(BaseModel):
    page_id: int | None = Field(default=None, gt=0)
    page_no: int = Field(gt=0)
    planned_scene_id: int | None = Field(default=None, gt=0)
    plan_beat: str = ""


class SectionPlanInput(BaseModel):
    id: int | None = Field(default=None, gt=0)
    section_no: int = Field(gt=0)
    page_start: int = Field(gt=0)
    page_end: int = Field(gt=0)
    title: str = Field(default="", max_length=255)
    description: str = ""
    scene_ids: list[int] = Field(default_factory=list)
    characters: list[SectionCharacterPlanInput] = Field(default_factory=list)
    page_plans: list[PagePlanInput] = Field(default_factory=list)


class SaveScriptPlanRequest(BaseModel):
    total_pages: int | None = Field(default=None, gt=0, le=500)
    sections: list[SectionPlanInput] = Field(default_factory=list)


class DeletedPageImpactItem(BaseModel):
    page_id: int
    page_no: int
    has_script: bool
    image_count: int
    has_selected_image: bool


class DroppedCharacterBindingItem(BaseModel):
    page_no: int
    character_id: int
    character_name: str


class PreviewScriptPlanImpactResponse(BaseModel):
    deleted_pages: list[DeletedPageImpactItem] = Field(default_factory=list)
    outdated_page_nos: list[int] = Field(default_factory=list)
    stale_spec_page_nos: list[int] = Field(default_factory=list)
    dropped_character_bindings: list[DroppedCharacterBindingItem] = Field(
        default_factory=list
    )


class ScriptPlanImpactSummary(BaseModel):
    outdated_page_nos: list[int] = Field(default_factory=list)
    stale_spec_page_nos: list[int] = Field(default_factory=list)


class ConfirmScriptPlanResponse(BaseModel):
    script: ComicScriptResponse
    created_outfits: int = 0
    reused_outfits: int = 0
    preserved_outfits: int = 0
    skipped_characters: int = 0


# ---------------------------------------------------------------------------
# Step 2：页面脚本写作、复审与人工编辑
# ---------------------------------------------------------------------------


class WriteScriptPagesRequest(BaseModel):
    """基于已确认规划生成页面脚本；可指定分段、指定页码、仅重写已过期页或覆盖已通过页。"""

    section_ids: list[int] | None = None
    page_nos: list[int] | None = None
    overwrite_passed: bool = False
    outdated_only: bool = False
    user_requirement: str | None = None
    output_language: AIOutputLanguage | None = None


class ReviewPageIdentity(BaseModel):
    page_id: int = Field(gt=0)
    plan_version: int = Field(gt=0)


class ReviewScriptPagesRequest(BaseModel, extra="forbid"):
    """复审仅接受作者确认过的非空页面清单。"""

    expected_pages: dict[int, ReviewPageIdentity] = Field(min_length=1)
    output_language: AIOutputLanguage | None = None


class UpdatePageScriptRequest(BaseModel, extra="forbid"):
    """人工编辑单页结构化脚本与绑定；省略绑定保留原值，空人物列表允许。"""

    expected_updated_at: AwareDatetime
    scene_id: int | None = Field(default=None, gt=0)
    section_character_ids: list[int] | None = None
    scene_conditions: SceneConditions | None = None
    visual_description: str
    composition: str
    temporary_state: str = ""
    dialogue: str

    @model_validator(mode="after")
    def validate_explicit_bindings(self):
        for name in ("scene_id", "section_character_ids", "scene_conditions"):
            if name in self.model_fields_set and getattr(self, name) is None:
                raise ValueError(f"{name} cannot be null")
        return self


# ---------------------------------------------------------------------------
# 响应 DTO
# ---------------------------------------------------------------------------


class PageCharacterBinding(BaseModel):
    id: int
    character_id: int
    character_key: str
    name: str
    outfit_variant_id: int | None = None


class ScriptPageReviewAnnotation(BaseModel):
    rule_id: str
    rule_name: str
    reason: str
    source_path: str | None = None
    target_field: str | None = None
    quote: str | None = None
    revision_suggestions: list[str] = Field(default_factory=list)
    evidence: list[ScriptReviewEvidence] = Field(default_factory=list)


class ScriptPageResponse(BaseModel):
    id: int
    project_id: int
    script_id: int
    section_id: int
    section_no: int | None = None
    page_no: int

    # Step 1 逐页规划
    planned_scene_id: int | None = None
    planned_scene_key: str | None = None
    planned_scene_name: str | None = None
    plan_beat: str = ""
    plan_version: int = 1
    plan_outdated: bool = False

    # Step 2 页面脚本与绑定
    scene_id: int | None = None
    scene_key: str | None = None
    scene_name: str | None = None
    character_keys: list[str] = Field(default_factory=list)
    character_bindings: list[PageCharacterBinding] = Field(default_factory=list)
    scene_conditions: SceneConditions = Field(default_factory=SceneConditions)
    visual_description: str | None = None
    composition: str | None = None
    temporary_state: str | None = None
    dialogue: str | None = None
    status: str
    script_source: str = "generated"
    script_plan_version: int | None = None
    script_review_status: str
    script_review_error: str | None = None
    script_review_annotations: list[ScriptPageReviewAnnotation] = Field(
        default_factory=list
    )
    created_at: datetime
    updated_at: datetime


class ScriptSectionSceneItem(BaseModel):
    id: int
    project_id: int
    scene_key: str
    name: str
    location_type: str
    environment_details: str
    color_palette: str
    status: str


class ScriptSectionCharacterResponse(BaseModel):
    id: int
    script_id: int | None = None
    section_id: int
    section_no: int | None = None
    character_id: int
    outfit_variant_id: int | None = None
    character_key: str
    name: str
    section_role: str
    current_hairstyle: str
    current_clothing: str
    current_accessories: str
    temporary_changes: str
    baseline_character: dict | None = None
    created_at: datetime
    updated_at: datetime


class ScriptSectionResponse(BaseModel):
    id: int
    script_id: int
    section_no: int
    page_start: int
    page_end: int
    title: str
    description: str
    writing_status: str
    error_code: str | None = None
    scenes: list[ScriptSectionSceneItem] = Field(default_factory=list)
    characters: list[ScriptSectionCharacterResponse] = Field(default_factory=list)
    pages: list[ScriptPageResponse] = Field(default_factory=list)
    created_at: datetime
    updated_at: datetime


class ScriptPageListResponse(BaseModel):
    items: list[ScriptPageResponse]


class ScriptSectionListResponse(BaseModel):
    items: list[ScriptSectionResponse]


class SaveScriptPlanResponse(BaseModel):
    script: ComicScriptResponse
    sections: list[ScriptSectionResponse]
    impact_summary: ScriptPlanImpactSummary = Field(
        default_factory=ScriptPlanImpactSummary
    )


class ScriptSectionCharacterListResponse(BaseModel):
    items: list[ScriptSectionCharacterResponse]


class ScriptSceneListResponse(BaseModel):
    items: list[ScriptSectionSceneItem]
