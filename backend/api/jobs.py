"""通用后台 Job 查询、SSE 可重放进度订阅与暂停接口。"""

from __future__ import annotations

import asyncio
import json
from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.orm import Session, sessionmaker
from sse_starlette.sse import EventSourceResponse, ServerSentEvent

from backend.api.schemas.jobs import JobListResponse, JobResponse, job_to_response
from backend.api.scripts import SSE_HEADERS
from backend.db.session import get_session, get_session_factory
from backend.i18n.errors import AppError, http_exception
from backend.i18n.locale import request_locale
from backend.jobs.repository import JobRepository
from backend.jobs.runner import DEFAULT_POLL_INTERVAL_SECONDS, JobRuntime, get_job_runtime
from backend.models.enums import JobKind, TERMINAL_JOB_STATUSES


router = APIRouter(prefix="/api/jobs", tags=["jobs"])

EVENT_PAGE_SIZE = 500
TERMINAL_STATUS_VALUES = frozenset(status.value for status in TERMINAL_JOB_STATUSES)


def _parse_last_event_id(request: Request, query_last_event_id: int | None) -> int:
    raw = request.headers.get("last-event-id")
    if raw is None or not raw.strip():
        if query_last_event_id is None:
            return 0
        if query_last_event_id < 0:
            raise AppError(
                code="common.validation_error",
                status_code=422,
                debug_message=f"Invalid last_event_id: {query_last_event_id}",
            )
        return query_last_event_id
    try:
        parsed = int(raw.strip())
    except ValueError as exc:
        raise AppError(
            code="common.validation_error",
            status_code=422,
            debug_message=f"Invalid Last-Event-ID header: {raw!r}",
        ) from exc
    if parsed < 0:
        raise AppError(
            code="common.validation_error",
            status_code=422,
            debug_message=f"Negative Last-Event-ID header: {parsed}",
        )
    return parsed


def _read_events_and_job(
    session_factory: sessionmaker[Session],
    job_id: int,
    after_seq: int,
) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    """在独立短会话内读取增量事件与最新 Job 快照，禁止在 SSE 协程中长期持有连接。"""

    with session_factory() as session:
        repo = JobRepository(session)
        job = repo.get_job(job_id)
        if job is None:
            return [], None
        events = repo.list_events(job_id, after_seq=after_seq, limit=EVENT_PAGE_SIZE)
        event_payloads = [
            {
                "seq": event.seq,
                "type": event.type,
                "data": dict(event.data or {}),
            }
            for event in events
        ]
        job_payload = job_to_response(job).model_dump(mode="json")
        return event_payloads, job_payload


@router.get("", response_model=JobListResponse)
def list_jobs(
    project_id: int | None = None,
    target_type: str | None = None,
    target_id: int | None = None,
    active: bool | None = None,
    kind: JobKind | None = None,
    limit: int = Query(default=200, ge=1, le=500),
    session: Session = Depends(get_session),
) -> JobListResponse:
    """查询后台任务列表，供前端启动或切换项目时找回活跃任务。"""

    jobs = JobRepository(session).list_jobs(
        project_id=project_id,
        target_type=target_type,
        target_id=target_id,
        active=active,
        kind=kind,
        limit=limit,
    )
    return JobListResponse(items=[job_to_response(job) for job in jobs])


@router.get("/{job_id}", response_model=JobResponse)
def get_job(
    job_id: int,
    request: Request,
    session: Session = Depends(get_session),
) -> JobResponse:
    """读取单个后台 Job 状态快照。"""

    job = JobRepository(session).get_job(job_id)
    if job is None:
        raise http_exception(
            AppError(
                code="job.not_found",
                status_code=404,
                debug_message=f"BackgroundJob not found: {job_id}",
            ),
            request_locale(request),
        )
    return job_to_response(job)


@router.post("/{job_id}/suspend", response_model=JobResponse)
def suspend_job(
    job_id: int,
    request: Request,
    session: Session = Depends(get_session),
    runtime: JobRuntime = Depends(get_job_runtime),
) -> JobResponse:
    """请求暂停后台 Job：queued 直接转 suspended，running 立即置位取消令牌。"""

    try:
        job = runtime.suspend_job(session, job_id)
    except Exception as exc:
        raise http_exception(exc, request_locale(request)) from exc
    return job_to_response(job)


@router.get("/{job_id}/events")
def stream_job_events(
    job_id: int,
    request: Request,
    last_event_id: int | None = Query(default=None, ge=0),
    session_factory: sessionmaker[Session] = Depends(get_session_factory),
    runtime: JobRuntime = Depends(get_job_runtime),
) -> EventSourceResponse:
    """基于数据库 job_event 的可重放 SSE 流；支持 Last-Event-ID 续传，终态推送 done 并关闭。"""

    locale = request_locale(request)
    try:
        initial_last_seq = _parse_last_event_id(request, last_event_id)
        with session_factory() as session:
            if JobRepository(session).get_job(job_id) is None:
                raise AppError(
                    code="job.not_found",
                    status_code=404,
                    debug_message=f"BackgroundJob not found: {job_id}",
                )
    except Exception as exc:
        raise http_exception(exc, locale) from exc

    poll_timeout = min(max(runtime.poll_interval_seconds, 0.05), DEFAULT_POLL_INTERVAL_SECONDS)

    async def event_generator():
        last_seq = initial_last_seq
        while True:
            if await request.is_disconnected():
                return
            seen_version = runtime.notifier.current_version(job_id)
            events, job_snapshot = await asyncio.to_thread(
                _read_events_and_job,
                session_factory,
                job_id,
                last_seq,
            )
            if job_snapshot is None:
                return
            for event in events:
                yield ServerSentEvent(
                    id=str(event["seq"]),
                    event=event["type"],
                    data=json.dumps(event["data"], ensure_ascii=False),
                )
                last_seq = event["seq"]
            if len(events) == EVENT_PAGE_SIZE:
                continue
            if job_snapshot["status"] in TERMINAL_STATUS_VALUES:
                # 终态前再补扫一次增量事件，确保与终态同步提交的事件完整送达。
                while True:
                    tail_events, job_snapshot = await asyncio.to_thread(
                        _read_events_and_job,
                        session_factory,
                        job_id,
                        last_seq,
                    )
                    for event in tail_events:
                        yield ServerSentEvent(
                            id=str(event["seq"]),
                            event=event["type"],
                            data=json.dumps(event["data"], ensure_ascii=False),
                        )
                        last_seq = event["seq"]
                    if len(tail_events) < EVENT_PAGE_SIZE:
                        break
                if job_snapshot is not None:
                    yield ServerSentEvent(
                        id=str(last_seq),
                        event="done",
                        data=json.dumps(job_snapshot, ensure_ascii=False),
                    )
                return
            await runtime.notifier.wait(
                job_id,
                timeout=poll_timeout,
                since_version=seen_version,
            )

    return EventSourceResponse(event_generator(), headers=SSE_HEADERS, ping=5)
