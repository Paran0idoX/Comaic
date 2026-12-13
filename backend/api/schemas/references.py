"""统一参考图目录、视觉摘要、Prompt 预览与参考图生成任务 API Schema。"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, StrictInt, model_validator

from backend.api.schemas.jobs import JobResponse
from backend.models.enums import (
    AIOutputLanguage,
    ApprovalStatus,
    CharacterVisualType,
    GenerationRunStatus,
    GenerationTaskStatus,
    ImageGenerationProvider,
    ImagePromptType,
    ReferenceSourceMode,
    ResolvedOutputLanguage,
    VisualAssetRole,
    VisualEntityType,
)
from backend.models.reference_selection import reference_selection_slots
from backend.models.reference_visual import (
    ReferenceProfileRef,
    ReferenceProfileResponse,
)


class ReferencePromptPair(BaseModel):
    positive: str
    negative: str = ""


class ReferenceCharacterResponse(BaseModel):
    id: int
    project_id: int
    character_key: str
    name: str
    visual_type: CharacterVisualType


class ReferenceCharacterListResponse(BaseModel):
    items: list[ReferenceCharacterResponse]


class ReferencePromptPreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    entity_type: VisualEntityType
    character_id: int | None = Field(default=None, gt=0)
    scene_id: int | None = Field(default=None, gt=0)
    prop_id: int | None = Field(default=None, gt=0)
    outfit_variant_id: int | None = Field(default=None, gt=0)
    tool_preset_id: int = Field(gt=0)
    roles: list[VisualAssetRole] = Field(min_length=1)
    source_mode: ReferenceSourceMode = ReferenceSourceMode.AUTO
    source_asset_ids: list[int] = Field(default_factory=list)
    canvas_asset_id: int | None = Field(default=None, gt=0)
    sizes: dict[str, dict[str, StrictInt]] = Field(default_factory=dict)
    refresh_visual_profiles: bool = False
    output_language: AIOutputLanguage | None = None

    @model_validator(mode="after")
    def validate_selection(self):
        owners = [self.character_id, self.scene_id, self.prop_id]
        if sum(value is not None for value in owners) != 1:
            raise ValueError(
                "Exactly one of character_id, scene_id, or prop_id is required."
            )
        if self.entity_type == VisualEntityType.CHARACTER and self.character_id is None:
            raise ValueError("character_id is required for character entity_type.")
        if self.entity_type == VisualEntityType.SCENE and self.scene_id is None:
            raise ValueError("scene_id is required for scene entity_type.")
        if self.entity_type == VisualEntityType.PROP and self.prop_id is None:
            raise ValueError("prop_id is required for prop entity_type.")
        if len(set(self.roles)) != len(self.roles) or any(
            value <= 0 for value in self.source_asset_ids
        ):
            raise ValueError(
                "Reference roles must be distinct and source ids positive."
            )
        if self.source_mode != ReferenceSourceMode.MANUAL and self.source_asset_ids:
            raise ValueError("Only manual source mode accepts source_asset_ids.")
        return self


class CreateReferenceTaskRequest(ReferencePromptPreviewRequest):
    candidate_count: int = Field(default=2, ge=1, le=4)
    prompts: dict[str, ReferencePromptPair]
    visual_profile_refs: list[ReferenceProfileRef] | None = None


class ReferencePromptBatchPreviewRequest(BaseModel):
    """整批一次提交，后台 llm 通道 Job 逐项准备并通过 job_event 推送进度。"""

    model_config = ConfigDict(extra="forbid")
    items: list[ReferencePromptPreviewRequest] = Field(min_length=1, max_length=100)
    output_language: AIOutputLanguage | None = None

    @model_validator(mode="after")
    def distinct_slots(self):
        slots = set()
        for item in self.items:
            selected = reference_selection_slots(**item.model_dump())
            if slots.intersection(selected):
                raise ValueError(
                    "Reference batch purposes must be distinct within each subject and outfit scope."
                )
            slots.update(selected)
        return self


class CreateReferenceBatchRequest(BaseModel):
    """每个对象及造型分别冻结输入，类别和用途沿用单任务校验。"""

    model_config = ConfigDict(extra="forbid")
    items: list[CreateReferenceTaskRequest] = Field(min_length=1, max_length=100)
    output_language: AIOutputLanguage | None = None


class ReferencePromptPreviewResponse(BaseModel):
    visual_profiles: list[ReferenceProfileResponse] = Field(default_factory=list)
    entity_type: VisualEntityType
    character_id: int | None = None
    scene_id: int | None = None
    prop_id: int | None = None
    outfit_variant_id: int | None = None
    subject_name: str
    tool_preset_id: int
    prompt_type: str
    output_language: ResolvedOutputLanguage = ResolvedOutputLanguage.ENGLISH
    selected_roles: list[VisualAssetRole]
    source_asset_ids: list[int]
    canvas_asset_id: int | None = None
    warnings: list[str] = Field(default_factory=list)
    prompts: dict[str, ReferencePromptPair]
    sizes: dict[str, dict[str, int]] = Field(default_factory=dict)


class ReferenceImageResponse(BaseModel):
    id: int
    artifact_index: int
    object_id: int
    object_url: str
    sha256: str
    width: int | None
    height: int | None
    promoted_asset_id: int | None
    promoted_asset_status: ApprovalStatus | None = None


class ReferenceRunResponse(BaseModel):
    id: int
    candidate_index: int
    role: VisualAssetRole
    seed: int
    provider: ImageGenerationProvider
    prompt_type: ImagePromptType
    positive_prompt: str
    negative_prompt: str
    status: GenerationRunStatus
    review_status: ApprovalStatus
    seed_applied: bool
    external_request_id: str | None
    degradations: list[dict]
    error_code: str | None
    images: list[ReferenceImageResponse]
    primary_image: ReferenceImageResponse | None
    created_at: datetime
    updated_at: datetime
    finished_at: datetime | None


class ReferenceCandidateSetResponse(BaseModel):
    candidate_index: int
    seed: int
    status: str
    review_status: ApprovalStatus
    complete: bool
    roles: dict[str, ReferenceRunResponse]


class ReferenceTaskResponse(BaseModel):
    visual_profiles: list[ReferenceProfileResponse] = Field(default_factory=list)
    id: int
    project_id: int
    entity_type: VisualEntityType
    character_id: int | None = None
    scene_id: int | None = None
    prop_id: int | None = None
    outfit_variant_id: int | None = None
    subject_name: str
    tool_preset_id: int
    tool_name: str
    status: GenerationTaskStatus
    candidate_count: int
    prompt_type: ImagePromptType
    selected_roles: list[VisualAssetRole]
    source_asset_ids: list[int]
    sizes: dict[str, dict[str, int]] = Field(default_factory=dict)
    prompts: dict[str, ReferencePromptPair]
    progress: dict
    approved_candidate_index: int | None
    error_code: str | None
    finished_at: datetime | None
    created_at: datetime
    updated_at: datetime
    candidates: list[ReferenceCandidateSetResponse]


class ReferenceTaskListResponse(BaseModel):
    items: list[ReferenceTaskResponse]


class ReferenceTaskJobResponse(BaseModel):
    """参考图生成启动与续跑接口的统一 202 响应：包含后台 Job 与业务任务。"""

    job: JobResponse
    task: ReferenceTaskResponse


class ReferenceTaskBatchJobResponse(BaseModel):
    """批量参考图生成提交后的统一 202 响应：逐项返回对应后台 Job 与任务。"""

    items: list[ReferenceTaskJobResponse]


class ReferencePromptBatchJobResponse(BaseModel):
    """批量参考图提示词准备提交后的统一 202 响应：返回后台 llm 通道 Job。"""

    job: JobResponse
