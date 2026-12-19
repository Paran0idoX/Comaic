from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, Field, model_validator

from backend.api.schemas.jobs import JobResponse
from backend.models.enums import (
    ImageGenerationProvider,
    ImagePromptType,
    ImageSpecSource,
    SeedStrategy,
)
from backend.services.reference_render_size import (
    MAX_RENDER_DIMENSION,
    MAX_RENDER_PIXELS,
    MIN_RENDER_DIMENSION,
    RENDER_DIMENSION_STEP,
)


class ImageGenerationToolPresetRequest(BaseModel):
    """创建或更新生图工具配置的请求体。"""

    name: str
    provider: ImageGenerationProvider = ImageGenerationProvider.COMFYUI
    prompt_type: ImagePromptType = ImagePromptType.NATURAL_LANGUAGE
    description: str | None = None
    is_default: bool = False
    capabilities: dict = Field(
        default_factory=lambda: {"features": ["txt2img"], "limits": {}}
    )
    bindings: dict = Field(
        default_factory=lambda: {"schema_version": 1, "bindings": []}
    )
    comfy_base_url: str | None = None
    workflow_json: str | None = None
    api_base_url: str | None = None
    endpoint_path: str | None = "/images/generations"
    api_key: str | None = None
    model: str | None = None
    size: str | None = "1024x1024"
    response_format: str | None = "b64_json"
    seed_field_name: str | None = None
    negative_prompt_field_name: str | None = None
    extra_body_json: str | None = None


class ImageGenerationToolPresetResponse(BaseModel):
    """生图工具配置响应体。"""

    id: int
    name: str
    provider: ImageGenerationProvider
    prompt_type: ImagePromptType
    description: str | None
    is_default: bool
    capabilities: dict
    bindings: dict
    comfy_base_url: str | None
    workflow_json: str | None
    api_base_url: str | None
    endpoint_path: str | None
    api_key: str | None
    model: str | None
    size: str | None
    response_format: str | None
    seed_field_name: str | None
    negative_prompt_field_name: str | None
    extra_body_json: str | None
    created_at: datetime
    updated_at: datetime


class ImageGenerationToolPresetListResponse(BaseModel):
    """生图工具配置列表响应体。"""

    items: list[ImageGenerationToolPresetResponse]


class ComfyUICheckRequest(BaseModel):
    """ComfyUI 连通性与节点校验请求体。"""

    comfy_base_url: str | None = None
    workflow_json: str | None = None


class ComfyUICheckResponse(BaseModel):
    """ComfyUI 连通性与节点校验响应体。"""

    reachable: bool
    base_url: str
    checked_node_types: int = 0
    missing_node_types: list[str] = Field(default_factory=list)
    error: str | None = None


class ComicImageResponse(BaseModel):
    """生成图片响应体。"""

    id: int
    page_id: int
    generation_run_id: int | None
    artifact_index: int
    object_id: int
    object_url: str
    seed: int | None
    workflow_name: str | None
    prompt: str | None
    negative_prompt: str | None
    score: float | None
    sha256: str | None
    width: int | None
    height: int | None
    is_selected: bool
    created_at: datetime


class ImageGenerationReferenceItem(BaseModel):
    """漫画出图页面实际传入或计划使用的只读参考图上下文条目。"""

    object_id: int | None = None
    object_url: str
    label: str
    role: str | None = None
    slot_label: str | None = None


class ImageGenerationPageResponse(BaseModel):
    """图片生成页面列表中的单页状态。"""

    page_id: int
    page_no: int
    prompt_type: ImagePromptType | None
    positive_prompt: str | None
    status: str
    selected_image_id: int | None
    review_image_id: int | None = None
    scope_revision: str
    selection_revision: int
    latest_spec_id: int | None = None
    spec_source: ImageSpecSource | None = None
    spec_stale: bool = False
    spec_warnings: list[dict] = Field(default_factory=list)
    available_prompt_types: list[ImagePromptType] = Field(default_factory=list)
    completed_candidates: int = 0
    images: list[ComicImageResponse]
    script_visual_description: str | None = None
    script_composition: str | None = None
    script_dialogue: str | None = None
    reference_images: list[ImageGenerationReferenceItem] = Field(default_factory=list)


class ImageGenerationPageListResponse(BaseModel):
    """剧本下可生成图片页面的响应。"""

    script_id: int
    project_id: int
    items: list[ImageGenerationPageResponse]


class RestoreSelectionRequest(BaseModel, extra="forbid"):
    """恢复本次选图前的状态。当前选择必须仍与用户看到的一致。"""

    expected_revision: int = Field(ge=0)
    expected_image_id: int = Field(gt=0)
    previous_image_id: int | None = Field(default=None, gt=0)
    previous_under_review: bool = False


class ContinueBatchRequest(BaseModel, extra="forbid"):
    """仅接受本批次的冻结参数，续跑不允许改变范围。"""

    tool_preset_id: int = Field(gt=0)
    poll_interval_seconds: float = Field(default=2.0, ge=0.5, le=20)
    wait_timeout_seconds: float = Field(default=600.0, ge=30, le=3600)
    candidates_per_page: int = Field(default=1, ge=1, le=4)
    seed_strategy: SeedStrategy = SeedStrategy.PER_PAGE


class GeneratePageRequest(ContinueBatchRequest):
    """逐页生成必须校验预览修订。"""

    width: int = Field(
        default=1024,
        ge=MIN_RENDER_DIMENSION,
        le=MAX_RENDER_DIMENSION,
        multiple_of=RENDER_DIMENSION_STEP,
        strict=True,
    )
    height: int = Field(
        default=1536,
        ge=MIN_RENDER_DIMENSION,
        le=MAX_RENDER_DIMENSION,
        multiple_of=RENDER_DIMENSION_STEP,
        strict=True,
    )
    expected_scope: dict[
        Annotated[int, Field(gt=0)], Annotated[str, Field(min_length=1, max_length=128)]
    ] = Field(min_length=1)
    negative_prompt: str | None = None
    negative_prompt_preset_id: int | None = Field(default=None, gt=0)

    @model_validator(mode="after")
    def validate_pixel_budget(self) -> "GeneratePageRequest":
        if self.width * self.height > MAX_RENDER_PIXELS:
            raise ValueError(f"Total pixel count cannot exceed {MAX_RENDER_PIXELS}.")
        return self


class GenerateImagesRequest(GeneratePageRequest):
    page_ids: list[Annotated[int, Field(gt=0)]] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_page_scope(self) -> "GenerateImagesRequest":
        if len(self.page_ids) != len(set(self.page_ids)) or set(self.page_ids) != set(self.expected_scope):
            raise ValueError("Page IDs must match the preview exactly.")
        return self


class GenerationBatchProgress(BaseModel):
    """不携带 Prompt 或快照的批次进度，供外部生成时轻量轮询。"""

    completed_candidates: int = Field(ge=0)
    images_count: int = Field(ge=0)
    latest_image_id: int | None = None
    active_runs: int = Field(ge=0)


class GenerationTaskResponse(BaseModel):
    """图片生成任务响应体。"""

    id: int
    project_id: int
    page_id: int | None
    script_id: int | None
    tool_preset_id: int | None
    parent_task_id: int | None
    task_kind: str
    seed_strategy: str | None
    candidate_count: int
    external_request_id: str | None
    status: str
    batch_size: int
    error_code: str | None = None
    error_message: str | None
    created_at: datetime
    updated_at: datetime
    progress: GenerationBatchProgress | None = None


class GenerationTaskJobResponse(BaseModel):
    """漫画出图启动与续跑接口的统一 202 响应：包含后台 Job 与生成批次任务。"""

    job: JobResponse
    task: GenerationTaskResponse


class GenerationBatchListResponse(BaseModel):
    """脚本任务下可形成稳定候选轨道的生成批次。"""

    items: list[GenerationTaskResponse]


class GenerationRunResponse(BaseModel):
    """单候选生成溯源响应；JSON 快照保持原始结构。"""

    id: int
    generation_task_id: int
    batch_task_id: int | None
    page_id: int
    image_spec_id: int
    tool_preset_id: int
    provider: ImageGenerationProvider
    prompt_type: ImagePromptType
    candidate_index: int
    seed: int | None
    seed_applied: bool
    seed_strategy: str
    status: str
    external_request_id: str | None
    workflow: dict | None
    workflow_hash: str | None
    bindings: dict
    resolved_assets: list
    degradations: list
    applied_spec: dict
    error_code: str | None
    error_message: str | None
    created_at: datetime
    updated_at: datetime
    finished_at: datetime | None
