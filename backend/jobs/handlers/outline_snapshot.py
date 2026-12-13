"""大纲版本快照后台 Job 编排器：解耦对话流与角色提取落库，支持协作暂停与租约围栏。"""

from __future__ import annotations

import asyncio
from contextlib import suppress
from typing import Any, Callable

from sqlalchemy.orm import Session

from backend.api.serializers.outline import serialize_outline_version
from backend.i18n.errors import app_error_from_exception
from backend.jobs.context import JobCancelledError, JobContext
from backend.jobs.models import BackgroundJob
from backend.jobs.registry import JobRunOutcome
from backend.models.enums import JobKind, JobLane, JobStatus
from backend.repositories.comic_repository import ComicRepository
from backend.services.outline_service import OutlineService
from backend.utils.output_language import coerce_resolved_output_language


def _default_service_factory(session: Session) -> OutlineService:
    return OutlineService(ComicRepository(session))


async def _await_cancellable(coro, cancel_token: asyncio.Event, job_id: int):
    """在当前事件循环等待异步角色提取，并在收到暂停/失租信号时立即取消。"""

    if cancel_token.is_set():
        coro.close()
        raise JobCancelledError(f"Job {job_id} was cancelled")
    task = asyncio.create_task(coro)
    cancel_task = asyncio.create_task(cancel_token.wait())
    try:
        done, _ = await asyncio.wait(
            {task, cancel_task},
            return_when=asyncio.FIRST_COMPLETED,
        )
        if task in done:
            return task.result()
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task
        raise JobCancelledError(f"Job {job_id} was cancelled")
    finally:
        cancel_task.cancel()
        with suppress(asyncio.CancelledError):
            await cancel_task


class OutlineSnapshotHandler:
    """编排 llm 通道上的大纲角色提取与版本落库任务，避免客户端断连丢失新大纲。"""

    kind = JobKind.OUTLINE_SNAPSHOT
    lane = JobLane.LLM

    def __init__(
        self,
        *,
        service_factory: Callable[[Session], OutlineService] | None = None,
    ) -> None:
        self._service_factory = service_factory or _default_service_factory

    def on_start(self, session: Session, job: BackgroundJob) -> None:
        del session, job

    def on_finish(
        self,
        session: Session,
        job: BackgroundJob,
        status: JobStatus,
        *,
        error_code: str | None = None,
        error_params: dict[str, Any] | None = None,
    ) -> None:
        del session, job, status, error_code, error_params

    def reconcile_interrupted(self, session: Session, job: BackgroundJob) -> None:
        del session, job

    async def run(self, ctx: JobContext) -> JobRunOutcome:
        session_id = int(ctx.params.get("session_id", ctx.target_id))
        thread_id = str(ctx.params.get("thread_id", ""))
        outline = str(ctx.params.get("outline", ""))
        user_message = str(ctx.params.get("user_message", ""))
        llm_config_id = ctx.params.get("llm_config_id")
        output_language = coerce_resolved_output_language(ctx.params.get("output_language"))

        ctx.raise_if_cancelled()
        await ctx.progress(
            {
                "kind": "extracting_characters",
                "session_id": session_id,
                "project_id": ctx.project_id,
                "thread_id": thread_id,
            }
        )

        try:
            inputs = await ctx.db(
                lambda session: self._service_factory(session).load_snapshot_extraction_inputs(
                    session_id=session_id,
                    llm_config_id=llm_config_id,
                )
            )
        except Exception as exc:  # noqa: BLE001 - 会话或配置异常映射为稳定错误码
            error = app_error_from_exception(exc)
            return JobRunOutcome(
                status=JobStatus.FAILED,
                error_code=error.code,
                error_params=dict(error.params),
            )

        ctx.raise_if_cancelled()

        try:
            normalized_characters = await _await_cancellable(
                OutlineService.extract_outline_characters(
                    outline=outline,
                    previous_characters=inputs["previous_characters"],
                    user_message=user_message,
                    llm_config=inputs["llm_config"],
                    output_language=output_language,
                ),
                ctx.cancel_token,
                ctx.job_id,
            )
        except JobCancelledError:
            return JobRunOutcome(status=JobStatus.SUSPENDED)
        except Exception as exc:  # noqa: BLE001 - 分类或模型配置异常映射为稳定错误码
            error = app_error_from_exception(exc)
            return JobRunOutcome(
                status=JobStatus.FAILED,
                error_code=error.code,
                error_params=dict(error.params),
            )

        ctx.raise_if_cancelled()

        try:
            serialized_version = await ctx.db_if_lease_active(
                lambda session: serialize_outline_version(
                    self._service_factory(session).persist_outline_snapshot(
                        session_id=session_id,
                        outline=outline,
                        characters=normalized_characters,
                    )
                )
            )
        except JobCancelledError:
            return JobRunOutcome(status=JobStatus.SUSPENDED)
        except Exception as exc:  # noqa: BLE001 - 落库失败映射为稳定错误码
            error = app_error_from_exception(exc)
            return JobRunOutcome(
                status=JobStatus.FAILED,
                error_code=error.code,
                error_params=dict(error.params),
            )

        resolved_thread_id = str(inputs["thread_id"] or thread_id)
        await ctx.progress(
            {
                "kind": "outline_saved",
                "session_id": session_id,
                "project_id": ctx.project_id,
                "thread_id": resolved_thread_id,
                "outline": serialized_version,
            }
        )
        return JobRunOutcome(
            status=JobStatus.SUCCEEDED,
            result={
                "session_id": session_id,
                "project_id": ctx.project_id,
                "thread_id": resolved_thread_id,
                "version_id": serialized_version["version_id"],
                "outline": serialized_version,
            },
        )
