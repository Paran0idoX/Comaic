"""一致性评测后台 Job 编排器：在 eval 通道串行运行可终止子进程，不跨协程持有数据库会话。"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
import shutil
from typing import Any, Callable

from sqlalchemy.orm import Session

from backend.i18n.errors import AppError
from backend.jobs.context import JobCancelledError, JobContext
from backend.jobs.models import BackgroundJob
from backend.jobs.registry import JobRunOutcome
from backend.jobs.repository import JobRepository
from backend.models.enums import ConsistencyEvaluationStatus, JobKind, JobLane, JobStatus
from backend.repositories.consistency_evaluation_repository import (
    ConsistencyEvaluationRepository,
)
from backend.services.consistency_evaluation_service import ConsistencyEvaluationService
from backend.storage.base import ObjectStore


logger = logging.getLogger(__name__)


def _default_service_factory(
    session: Session,
    store: ObjectStore | None = None,
) -> ConsistencyEvaluationService:
    return ConsistencyEvaluationService(
        ConsistencyEvaluationRepository(session),
        store=store,
    )


class ConsistencyEvaluationHandler:
    """编排 eval 通道上的 ViStoryBench 旁路一致性评测，支持异步取消并终止子进程。"""

    kind = JobKind.CONSISTENCY_EVALUATION
    lane = JobLane.EVAL

    def __init__(
        self,
        *,
        service_factory: Callable[
            [Session, ObjectStore | None],
            ConsistencyEvaluationService,
        ]
        | None = None,
    ) -> None:
        self._service_factory = service_factory

    def _make_service(
        self,
        session: Session,
        store: ObjectStore | None = None,
    ) -> ConsistencyEvaluationService:
        if self._service_factory is not None:
            return self._service_factory(session, store)
        return ConsistencyEvaluationService(
            ConsistencyEvaluationRepository(session),
            store=store,
        )

    def on_start(self, session: Session, job: BackgroundJob) -> None:
        service = self._make_service(session, None)
        existing = service.repository.get_task(job.target_id)
        if existing is None or existing.status == ConsistencyEvaluationStatus.SUCCEEDED:
            return
        service.sync_task_status_from_job(
            job.target_id,
            status=ConsistencyEvaluationStatus.WAITING_RESOURCE,
            progress={"phase": "waiting_comfyui", "completed": 0},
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
            JobStatus.SUCCEEDED: ConsistencyEvaluationStatus.SUCCEEDED,
            JobStatus.FAILED: ConsistencyEvaluationStatus.FAILED,
            JobStatus.SUSPENDED: ConsistencyEvaluationStatus.SUSPENDED,
        }[status]
        progress: dict[str, Any] | None = None
        if status == JobStatus.FAILED:
            progress = {"phase": "failed"}
        elif status == JobStatus.SUSPENDED:
            progress = {"phase": "suspended"}
        service = self._make_service(session, None)
        service.sync_task_status_from_job(
            job.target_id,
            status=task_status,
            progress=progress,
            error_code=error_code if status == JobStatus.FAILED else None,
            commit=False,
        )

    def reconcile_interrupted(self, session: Session, job: BackgroundJob) -> None:
        service = self._make_service(session, None)
        service.sync_task_status_from_job(
            job.target_id,
            status=ConsistencyEvaluationStatus.SUSPENDED,
            progress={"phase": "suspended"},
            error_code="consistency.runtime_interrupted",
            commit=False,
        )

    async def run(self, ctx: JobContext) -> JobRunOutcome:
        task_id = int(ctx.params.get("task_id", ctx.target_id))

        def _load(session: Session) -> dict[str, Any]:
            service = self._make_service(session, ctx.store)
            snapshot = service.load_execution_snapshot(task_id)
            snapshot["work_dir"] = Path(service.work_dir)
            snapshot["comfy_client"] = service._comfy_client_for_batch(
                snapshot["batch_task_id"]
            )
            snapshot["process_runner"] = service.process_runner
            return snapshot

        snapshot = await ctx.db(_load)
        if snapshot["already_succeeded"]:
            return JobRunOutcome(status=JobStatus.SUCCEEDED)

        await ctx.progress(
            {"task_id": task_id, "phase": "waiting_comfyui", "completed": 0}
        )

        # 使用短会话外创建的 service 实例仅用于调用无状态/异步辅助方法，不触碰数据库。
        try:
            comfy_result = await self._wait_comfyui(
                ctx=ctx,
                task_id=task_id,
                comfy_client=snapshot["comfy_client"],
            )
        except JobCancelledError:
            return JobRunOutcome(status=JobStatus.SUSPENDED)
        except AppError as exc:
            return JobRunOutcome(
                status=JobStatus.FAILED,
                error_code=exc.code,
                error_params=dict(exc.params),
            )

        running_progress = {
            "phase": "vistorybench",
            "completed": 0,
            "total": snapshot["track_count"],
            "comfyui": comfy_result,
        }

        def _mark_running(session: Session) -> None:
            service = self._make_service(session, ctx.store)
            service.sync_task_status_from_job(
                task_id,
                status=ConsistencyEvaluationStatus.RUNNING,
                progress=running_progress,
                commit=False,
            )
            if not JobRepository(session).has_active_lease(
                ctx.job_id, ctx.run_token, for_update=True
            ):
                raise JobCancelledError(f"Job {ctx.job_id} lost its active lease")
            session.commit()

        await ctx.db_if_lease_active(_mark_running)
        await ctx.progress({"task_id": task_id, **running_progress})

        work_dir = Path(snapshot["work_dir"]) / f"job-{ctx.job_id}"
        process_runner = snapshot["process_runner"]
        manifest = snapshot["manifest"]
        try:
            with ctx.store.materialize(snapshot["object_keys"]) as materialized:
                runtime_manifest = ConsistencyEvaluationService._bind_materialized_paths(
                    manifest, materialized
                )
                if hasattr(process_runner, "arun"):
                    result = await process_runner.arun(
                        manifest=runtime_manifest,
                        work_dir=work_dir,
                        cancel_token=ctx.cancel_token,
                    )
                else:
                    result = await asyncio.to_thread(
                        process_runner.run,
                        manifest=runtime_manifest,
                        work_dir=work_dir,
                    )
        except JobCancelledError:
            shutil.rmtree(work_dir, ignore_errors=True)
            return JobRunOutcome(status=JobStatus.SUSPENDED)
        except AppError as exc:
            return JobRunOutcome(
                status=JobStatus.FAILED,
                error_code=exc.code,
                error_params=dict(exc.params),
            )
        except Exception:
            # 失败时保留 work_dir 便于排障，详见 docs/storage.md 与方案 §3.5。
            logger.exception("Consistency evaluation subprocess failed task_id=%s", task_id)
            return JobRunOutcome(
                status=JobStatus.FAILED,
                error_code="consistency.evaluation_failed",
            )

        def _persist_result(session: Session) -> dict[str, Any]:
            service = self._make_service(session, ctx.store)
            progress = service.apply_worker_result(
                task_id,
                manifest=manifest,
                thresholds=snapshot["thresholds"],
                result=result,
                comfy_result=comfy_result,
                commit=False,
            )
            # 在提交轨道结果前复核 run_token 租约，避免失租僵尸 worker 覆写已被对账或续跑的任务。
            if not JobRepository(session).has_active_lease(
                ctx.job_id, ctx.run_token, for_update=True
            ):
                raise JobCancelledError(f"Job {ctx.job_id} lost its active lease")
            session.commit()
            return progress

        try:
            final_progress = await ctx.db_if_lease_active(_persist_result)
        except JobCancelledError:
            shutil.rmtree(work_dir, ignore_errors=True)
            return JobRunOutcome(status=JobStatus.SUSPENDED)
        except AppError as exc:
            return JobRunOutcome(
                status=JobStatus.FAILED,
                error_code=exc.code,
                error_params=dict(exc.params),
            )
        except Exception:
            logger.exception("Failed to persist consistency evaluation result task_id=%s", task_id)
            return JobRunOutcome(
                status=JobStatus.FAILED,
                error_code="consistency.evaluation_failed",
            )

        # 评测成功后清理中间数据集目录；业务任务 SUCCEEDED 状态交由 run_token 围栏内的 on_finish 原子推进。
        shutil.rmtree(work_dir, ignore_errors=True)
        await ctx.progress({"task_id": task_id, **final_progress})
        return JobRunOutcome(
            status=JobStatus.SUCCEEDED,
            result={"task_id": task_id, "progress": final_progress},
        )

    async def _wait_comfyui(
        self,
        *,
        ctx: JobContext,
        task_id: int,
        comfy_client: Any,
    ) -> dict[str, Any]:
        async def _mark_waiting() -> None:
            await ctx.progress(
                {"task_id": task_id, "phase": "waiting_comfyui", "completed": 0}
            )

        return await ConsistencyEvaluationService.wait_and_release_comfyui_async(
            comfy_client=comfy_client,
            cancel_token=ctx.cancel_token,
            on_waiting=_mark_waiting,
        )
