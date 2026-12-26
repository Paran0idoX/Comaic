"""ImageSpec 编译、单页人工微调与预设配置 API Schema。"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any

from pydantic import BaseModel, Field

from backend.api.schemas.jobs import JobResponse
from backend.models.enums import (
    AIOutputLanguage,
    ImagePromptPresetKind,
    ImagePromptType,
    ImageSpecSource,
    ImageSpecStaleReason,
)


class CompileImageSpecsRequest(BaseModel, extra="forbid"):
    prompt_type: ImagePromptType = ImagePromptType.NATURAL_LANGUAGE
    shot_planner_preset_id: int | None = Field(default=None, gt=0)
    output_language: AIOutputLanguage | None = None
    concurrency: int = Field(default=8, ge=1, le=20)
    resume_existing: bool = True
    propose_manual: bool = False
    page_ids: list[Annotated[int, Field(gt=0)]] = Field(min_length=1)


class CreateManualImageSpecRequest(BaseModel):
    """单页从零手动创建 ImageSpec 请求（不依赖 LLM 配置或前置 ShotPlan）。"""

    prompt_type: ImagePromptType
    positive_prompt: str = Field(min_length=1)
    reference_asset_ids: list[Annotated[int, Field(gt=0)]] = Field(default_factory=list)


class UpdateImageSpecRequest(BaseModel, extra="forbid"):
    """单页 ImageSpec 人工编辑请求，支持对照建议与自定义参考图顺序。"""

    proposal_id: int | None = Field(default=None, gt=0)

    positive_prompt: str = Field(min_length=1)
    reference_asset_ids: list[Annotated[int, Field(gt=0)]] | None = None


class ImageSpecPresetRequest(BaseModel):
    name: str
    kind: ImagePromptPresetKind
    content: str = ""
    tag_content: str = ""
    natural_language_content: str = ""
    description: str | None = None
    is_default: bool = False


class ImageSpecPresetResponse(ImageSpecPresetRequest):
    id: int
    created_at: datetime
    updated_at: datetime


class ImageSpecCompilationResponse(BaseModel):
    id: int
    script_id: int
    prompt_type: ImagePromptType
    source_hash: str
    status: str
    total_pages: int
    completed_pages: int
    total_specs: int
    completed_specs: int
    page_results: dict[str, Any]
    failed_pages: list[dict[str, Any]]
    error_code: str | None
    error_message: str | None
    created_at: datetime
    updated_at: datetime


class ImageSpecCompilationJobResponse(BaseModel):
    """ImageSpec 编译启动接口的统一 202 响应：包含后台 Job 与编译任务记录。"""

    job: JobResponse
    task: ImageSpecCompilationResponse


class ImageSpecResponse(BaseModel):
    id: int
    page_id: int
    page_no: int
    shot_plan_id: int
    prompt_type: ImagePromptType
    source: ImageSpecSource = ImageSpecSource.COMPILED
    spec: dict[str, Any]
    positive_prompt: str
    required_capabilities: list[str]
    warnings: list[Any]
    source_hash: str
    spec_hash: str
    compiler_key: str
    compiler_version: str
    created_at: datetime
    updated_at: datetime
    spec_stale: bool = False
    stale_reasons: list[ImageSpecStaleReason] = Field(default_factory=list)
    plan_beat: str | None = None
    script_scene_name: str | None = None
    script_visual_description: str | None = None
    script_composition: str | None = None
    script_dialogue: str | None = None
