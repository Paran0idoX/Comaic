"""参考图生成后台 Job 编排器：全部数据库操作通过 ctx.db 短会话完成，业务逻辑保留在 Service。"""

from __future__ import annotations

from typing import Any, Callable

from sqlalchemy.orm import Session

from backend.i18n.errors import app_error_from_exception
from backend.jobs.context import JobCancelledError, JobContext
from backend.jobs.models import BackgroundJob
from backend.jobs.registry import JobRunOutcome
from backend.models.enums import GenerationTaskStatus, JobKind, JobLane, JobStatus
from backend.repositories.reference_generation_repository import (
    ReferenceGenerationRepository,
)
import backend.services.references.generation_service as generation_service_module
from backend.storage.base import ObjectStore


def _default_service_factory(
    session: Session,
    store: ObjectStore | None = None,
) -> generation_service_module.ReferenceGenerationService:
    return generation_service_module.ReferenceGenerationService(
        ReferenceGenerationRepository(session),
        store=store,
    )


class ReferenceGenerationHandler:
    """编排 render 通道上的参考图生成任务，与 HTTP 请求彻底解耦。"""

    kind = JobKind.REFERENCE_GENERATION
    lane = JobLane.RENDER

    def __init__(
        self,
        *,
        service_factory: Callable[
            [Session, ObjectStore | None],
            generation_service_module.ReferenceGenerationService,
        ]
        | None = None,
        poll_interval_seconds: float = 2.0,
        wait_timeout_seconds: float = 600.0,
    ) -> None:
        self._service_factory = service_factory or _default_service_factory
        self.poll_interval_seconds = poll_interval_seconds
        self.wait_timeout_seconds = wait_timeout_seconds

    def on_start(self, session: Session, job: BackgroundJob) -> None:
        service = self._service_factory(session, None)
        existing = service.repository.get_task(job.target_id)
        if existing is None or existing.status == GenerationTaskStatus.SUCCEEDED:
            return
        service.sync_task_status_from_job(
            job.target_id,
            status=GenerationTaskStatus.RUNNING,
            commit=False,
        )

    def on_finish(
        self,
        session: Session,
        job: BackgroundJob,
        status: JobStatus,
        *,
        error_code: str | None = None,
        error_params: dict[str, Any] | None = None,
    ) -> None:
        del error_params
        task_status = {
            JobStatus.SUCCEEDED: GenerationTaskStatus.SUCCEEDED,
            JobStatus.FAILED: GenerationTaskStatus.FAILED,
            JobStatus.SUSPENDED: GenerationTaskStatus.SUSPENDED,
        }[status]
        service = self._service_factory(session, None)
        service.sync_task_status_from_job(
            job.target_id,
            status=task_status,
            error_code=error_code if status == JobStatus.FAILED else None,
            commit=False,
        )

    def reconcile_interrupted(self, session: Session, job: BackgroundJob) -> None:
        service = self._service_factory(session, None)
        service.sync_task_status_from_job(
            job.target_id,
            status=GenerationTaskStatus.SUSPENDED,
            error_code="reference_generation.runtime_interrupted",
            commit=False,
        )

    async def run(self, ctx: JobContext) -> JobRunOutcome:
        task_id = int(ctx.params.get("task_id", ctx.target_id))
        try:
            plan = await ctx.db(
                lambda session: self._service_factory(session, ctx.store).load_execution_plan(
                    task_id
                )
            )
        except Exception as exc:  # noqa: BLE001 - 工具或快照异常映射为稳定错误码
            error = app_error_from_exception(exc)
            return JobRunOutcome(
                status=JobStatus.FAILED,
                error_code=error.code,
                error_params=dict(error.params),
            )

        skip_status = plan["skip_status"]
        if skip_status == GenerationTaskStatus.SUCCEEDED:
            return JobRunOutcome(status=JobStatus.SUCCEEDED)
        if skip_status == GenerationTaskStatus.SUSPENDED:
            return JobRunOutcome(status=JobStatus.SUSPENDED)

        detached_tool = plan["detached_tool"]
        default_comfy_client = plan["comfy_client"]
        try:
            renderer = generation_service_module.backend_for_preset(
                detached_tool,
                default_comfy_client=default_comfy_client,
                store=ctx.store,
            )
        except Exception as exc:  # noqa: BLE001 - Provider 初始化异常映射为稳定错误码
            error = app_error_from_exception(exc)
            return JobRunOutcome(
                status=JobStatus.FAILED,
                error_code=error.code,
                error_params=dict(error.params),
            )

        for item in plan["runs"]:
            # 暂停只阻止提交后续 run；已提交的当前请求等待完成后正常保存产物。
            if ctx.is_cancelled:
                return JobRunOutcome(status=JobStatus.SUSPENDED)

            run_id = int(item["id"])
            run_error_code: str | None = None
            try:
                prepared = await ctx.db_if_lease_active(
                    lambda session, rid=run_id: self._service_factory(
                        session, ctx.store
                    ).prepare_run_for_submission(task_id, rid, detached_tool)
                )
                if prepared is None:
                    return JobRunOutcome(status=JobStatus.SUSPENDED)
                if prepared["skip"]:
                    continue
                submission = await renderer.submit(
                    spec=prepared["spec"],
                    seed=prepared["seed"],
                )
                await ctx.db_if_lease_active(
                    lambda session, rid=run_id, sub=submission: self._service_factory(
                        session, ctx.store
                    ).record_run_submitted(rid, sub)
                )
                artifacts = await renderer.wait(
                    submission,
                    poll_interval_seconds=self.poll_interval_seconds,
                    timeout_seconds=self.wait_timeout_seconds,
                )
                await ctx.db_if_lease_active(
                    lambda session, rid=run_id, sp=prepared["spec"], arts=artifacts: (
                        self._service_factory(session, ctx.store).complete_run_artifacts(
                            rid, sp, arts
                        )
                    )
                )
            except JobCancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - 单张候选失败不阻断其余候选生成
                run_error_code = await ctx.db_if_lease_active(
                    lambda session, rid=run_id, err=exc: self._service_factory(
                        session, ctx.store
                    ).fail_run(rid, err)
                )

            progress_snapshot = await ctx.db_if_lease_active(
                lambda session: self._service_factory(
                    session, ctx.store
                ).sync_task_progress(task_id)
            )
            await ctx.progress(
                {
                    "task_id": task_id,
                    "run_id": run_id,
                    "candidate_index": item["candidate_index"],
                    "role": item["role"],
                    "error_code": run_error_code,
                    "progress": progress_snapshot["progress"],
                }
            )

        final_summary = await ctx.db_if_lease_active(
            lambda session: self._service_factory(session, ctx.store).sync_task_progress(
                task_id
            )
        )
        if final_summary["has_failures"]:
            return JobRunOutcome(
                status=JobStatus.FAILED,
                error_code="reference_generation.partial_failure",
                result={"task_id": task_id, "progress": final_summary["progress"]},
            )
        return JobRunOutcome(
            status=JobStatus.SUCCEEDED,
            result={"task_id": task_id, "progress": final_summary["progress"]},
        )
