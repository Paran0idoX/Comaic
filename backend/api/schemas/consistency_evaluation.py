"""一致性评估 API 的请求与响应结构。"""

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field

from backend.api.schemas.jobs import JobResponse


class ConsistencyThresholdsResponse(BaseModel):
    cids_cross_min: float = Field(ge=0, le=1)
    cids_self_min: float = Field(ge=0, le=1)
    csd_cross_min: float = Field(ge=0, le=1)
    csd_self_min: float = Field(ge=0, le=1)
    occm_min: float = Field(ge=0, le=100)
    copy_paste_max: float = Field(ge=0, le=1)


class UpdateConsistencyThresholdsRequest(ConsistencyThresholdsResponse):
    """更新全局准出阈值；已有评估仍保留原始阈值快照。"""


class ConsistencySettingsResponse(ConsistencyThresholdsResponse):
    runtime: dict[str, Any]
    metric_version: str


class BookEvaluationPage(BaseModel):
    page_id: int
    page_no: int
    image_id: int
    batch_task_id: int | None
    temporary: bool


class ConsistencyReadinessResponse(BaseModel):
    book_pages: list[BookEvaluationPage] = Field(default_factory=list)
    ready: bool
    batch_task_id: int
    metric_version: str
    errors: list[dict[str, Any]]
    warnings: list[dict[str, Any]]
    runtime: dict[str, Any] | None
    track_count: int
    incomplete_tracks: list[dict[str, Any]]
    source_hash: str | None
    reference_baseline: dict[str, Any] | None


class ConsistencyTrackResponse(BaseModel):
    id: int
    evaluation_task_id: int
    candidate_index: int
    status: str
    passed: bool
    image_ids: dict[str, int]
    metrics: dict[str, Any]
    details: dict[str, Any]
    error_code: str | None
    error_message: str | None
    adopted_at: datetime | None
    created_at: datetime
    updated_at: datetime


class ConsistencyTaskResponse(BaseModel):
    whole_book: bool = False
    include_previews: bool = False
    id: int
    batch_task_id: int
    script_id: int
    status: str
    source_hash: str
    thresholds: dict[str, float]
    metric_version: str
    progress: dict[str, Any]
    error_code: str | None
    error_message: str | None
    finished_at: datetime | None
    created_at: datetime
    updated_at: datetime
    tracks: list[ConsistencyTrackResponse]


class ConsistencyTaskListResponse(BaseModel):
    items: list[ConsistencyTaskResponse]


class ConsistencyTaskJobResponse(BaseModel):
    """一致性评测启动接口的统一 202 响应：返回后台 Job 与业务评测任务。"""

    job: JobResponse | None
    task: ConsistencyTaskResponse
