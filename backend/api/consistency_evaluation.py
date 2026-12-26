"""ViStoryBench 旁路评测、历史查询和人工采用候选 API。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request, status
from sqlalchemy.orm import Session

from backend.api.drawings import require_drawing
from backend.api.schemas.consistency_evaluation import (
    ConsistencyReadinessResponse,
    ConsistencyTaskJobResponse,
    ConsistencyTaskListResponse,
    ConsistencyTaskResponse,
    ConsistencyTrackResponse,
)
from backend.api.schemas.jobs import job_to_response
from backend.db.session import get_session
from backend.i18n.errors import http_exception
from backend.i18n.locale import request_locale
from backend.jobs.runner import JobRuntime, get_job_runtime
from backend.models.comic import ConsistencyEvaluationTask, ConsistencyEvaluationTrack
from backend.models.enums import JobLane
from backend.repositories.consistency_evaluation_repository import (
    ConsistencyEvaluationRepository,
)
from backend.services.consistency_evaluation_service import ConsistencyEvaluationService


router = APIRouter(prefix="/api/consistency-evaluations", tags=["consistency-evaluations"])


def track_to_response(track: ConsistencyEvaluationTrack) -> ConsistencyTrackResponse:
    return ConsistencyTrackResponse(
        id=track.id,
        evaluation_task_id=track.evaluation_task_id,
        candidate_index=track.candidate_index,
        status=track.status.value,
        passed=track.passed,
        image_ids=dict(track.image_ids or {}),
        metrics=dict(track.metrics or {}),
        details=dict(track.details or {}),
        error_code=track.error_code,
        error_message=track.error_message,
        adopted_at=track.adopted_at,
        created_at=track.created_at,
        updated_at=track.updated_at,
    )


def task_to_response(task: ConsistencyEvaluationTask) -> ConsistencyTaskResponse:
    return ConsistencyTaskResponse(
        id=task.id,
        batch_task_id=task.batch_task_id,
        script_id=task.script_id,
        status=task.status.value,
        source_hash=task.source_hash,
        whole_book=task.manifest["whole_book"],
        include_previews=task.manifest["include_previews"],
        thresholds=dict(task.thresholds or {}),
        metric_version=task.metric_version,
        progress=dict(task.progress or {}),
        error_code=task.error_code,
        error_message=task.error_message,
        finished_at=task.finished_at,
        created_at=task.created_at,
        updated_at=task.updated_at,
        tracks=[track_to_response(track) for track in task.tracks],
    )


@router.get(
    "/batches/{batch_task_id}/readiness",
    response_model=ConsistencyReadinessResponse, dependencies=[Depends(require_drawing)])
def get_batch_readiness(
    batch_task_id: int,
    whole_book: bool = False,
    include_previews: bool = False,
    session: Session = Depends(get_session),
) -> ConsistencyReadinessResponse:
    """只检查评测需要的批次、基准图和环境，不影响出图或选图。"""

    result = ConsistencyEvaluationService(
        ConsistencyEvaluationRepository(session)
    ).batch_readiness(batch_task_id, whole_book=whole_book, include_previews=include_previews)
    result.pop("manifest", None)
    return ConsistencyReadinessResponse(**result)


@router.post(
    "/batches/{batch_task_id}",
    response_model=ConsistencyTaskJobResponse,
    status_code=status.HTTP_202_ACCEPTED, dependencies=[Depends(require_drawing)])
def create_evaluation(
    batch_task_id: int,
    http_request: Request,
    whole_book: bool = False,
    include_previews: bool = False,
    expected_source_hash: str | None = None,
    session: Session = Depends(get_session),
    runtime: JobRuntime = Depends(get_job_runtime),
) -> ConsistencyTaskJobResponse:
    """单事务校验、创建/重置评估并入队后台 Job；活跃中重复提交返回 409，已成功快照幂等返回。"""

    try:
        task, job, created_new_job = ConsistencyEvaluationService(
            ConsistencyEvaluationRepository(session)
        ).submit_task(
            batch_task_id, whole_book=whole_book, include_previews=include_previews,
            expected_source_hash=expected_source_hash,
        )
        response = ConsistencyTaskJobResponse(
            job=job_to_response(job) if job is not None else None,
            task=task_to_response(task),
        )
    except Exception as exc:
        raise http_exception(exc, request_locale(http_request)) from exc
    if created_new_job:
        runtime.wake_lane(JobLane.EVAL)
    return response


@router.get("/batches/{batch_task_id}/tasks", response_model=ConsistencyTaskListResponse, dependencies=[Depends(require_drawing)])
def list_batch_evaluations(
    batch_task_id: int,
    session: Session = Depends(get_session),
) -> ConsistencyTaskListResponse:
    repository = ConsistencyEvaluationRepository(session)
    return ConsistencyTaskListResponse(
        items=[
            task_to_response(task)
            for task in repository.list_batch_tasks(batch_task_id)
        ]
    )


@router.get("/tasks/{task_id}", response_model=ConsistencyTaskResponse, dependencies=[Depends(require_drawing)])
def get_evaluation(
    task_id: int,
    http_request: Request,
    session: Session = Depends(get_session),
) -> ConsistencyTaskResponse:
    try:
        task = ConsistencyEvaluationService(
            ConsistencyEvaluationRepository(session)
        ).get_task(task_id)
    except Exception as exc:
        raise http_exception(exc, request_locale(http_request)) from exc
    return task_to_response(task)


@router.post("/tracks/{track_id}/adopt", response_model=ConsistencyTrackResponse, dependencies=[Depends(require_drawing)])
def adopt_track(
    track_id: int,
    http_request: Request,
    session: Session = Depends(get_session),
) -> ConsistencyTrackResponse:
    """人工采用已完成评测且输入未过期的候选，分数不构成门槛。"""

    try:
        track = ConsistencyEvaluationService(
            ConsistencyEvaluationRepository(session)
        ).adopt_track(track_id)
    except Exception as exc:
        raise http_exception(exc, request_locale(http_request)) from exc
    return track_to_response(track)
