"""通用后台 Job API 的 Pydantic 响应模型。"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field

from backend.jobs.models import BackgroundJob
from backend.models.enums import JobKind, JobLane, JobStatus


class JobResponse(BaseModel):
    """后台 Job 对外视图；不包含内部租约令牌与原始冻结参数。"""

    id: int
    kind: JobKind
    lane: JobLane
    project_id: int | None
    drawing_version_id: int | None
    script_id: int | None
    target_type: str
    target_id: int
    status: JobStatus
    cancel_requested: bool
    error_code: str | None
    error_params: dict[str, Any] = Field(default_factory=dict)
    attempt: int
    started_at: datetime | None
    finished_at: datetime | None
    created_at: datetime
    updated_at: datetime


class JobListResponse(BaseModel):
    items: list[JobResponse]


def job_to_response(job: BackgroundJob) -> JobResponse:
    """把 ORM BackgroundJob 转换为稳定对外响应。"""

    return JobResponse(
        id=job.id,
        kind=job.kind,
        lane=job.lane,
        project_id=job.source_project_id or job.project_id,
        drawing_version_id=job.drawing_version_id,
        script_id=job.source_script_id,
        target_type=job.target_type,
        target_id=job.target_id,
        status=job.status,
        cancel_requested=job.cancel_requested,
        error_code=job.error_code,
        error_params=dict(job.error_params or {}),
        attempt=job.attempt,
        started_at=job.started_at,
        finished_at=job.finished_at,
        created_at=job.created_at,
        updated_at=job.updated_at,
    )
