"""漫画出图后台 Job 编排器：在 render 通道串行调度 ComfyUI / 外部生图，全部写库经 run_token 租约保护。"""

from __future__ import annotations

from typing import Any, Callable

from sqlalchemy.orm import Session

from backend.i18n.errors import AppError, app_error_from_exception
from backend.jobs.context import JobCancelledError, JobContext
from backend.jobs.models import BackgroundJob
from backend.jobs.registry import JobRunOutcome
from backend.jobs.repository import JobRepository
from backend.models.enums import (
    GenerationTaskStatus,
    JobKind,
    JobLane,
    JobStatus,
    SeedStrategy,
)
from backend.repositories.comic_repository import ComicRepository
import backend.services.image_generation_service as image_generation_service_module
from backend.storage.base import ObjectStore


def _default_service_factory(
    session: Session,
    store: ObjectStore | None = None,
) -> image_generation_service_module.ImageGenerationService:
    return image_generation_service_module.ImageGenerationService(
        ComicRepository(session),
        store=store,
    )


class ImageGenerationHandler:
    """编排 render 通道上的漫画批次出图与断点续跑，与 HTTP 连接彻底解耦。"""

    kind = JobKind.IMAGE_GENERATION
    lane = JobLane.RENDER

    def __init__(
        self,
        *,
        service_factory: Callable[
            [Session, ObjectStore | None],
            image_generation_service_module.ImageGenerationService,
        ]
        | None = None,
    ) -> None:
        self._service_factory = service_factory or _default_service_factory

    def on_start(self, session: Session, job: BackgroundJob) -> None:
        service = self._service_factory(session, None)
        existing = service.repository.get_generation_task(job.target_id)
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
        previous_status = (
            str(job.params.get("previous_status"))
            if isinstance(job.params, dict) and job.params.get("previous_status")
            else None
        )
        service = self._service_factory(session, None)
        service.sync_task_status_from_job(
            job.target_id,
            status=task_status,
            error_code=error_code if status == JobStatus.FAILED else None,
            previous_status=previous_status,
            commit=False,
        )

    def reconcile_interrupted(self, session: Session, job: BackgroundJob) -> None:
        service = self._service_factory(session, None)
        service.reconcile_interrupted_batch(job.target_id, commit=False)

    async def run(self, ctx: JobContext) -> JobRunOutcome:
        batch_task_id = int(ctx.params.get("task_id", ctx.target_id))
        poll_interval_seconds = float(ctx.params.get("poll_interval_seconds", 2.0))
        wait_timeout_seconds = float(ctx.params.get("wait_timeout_seconds", 600.0))
        continue_existing = bool(ctx.params.get("continue_existing", False))

        try:
            plan = await ctx.db(
                lambda session: self._service_factory(
                    session, ctx.store
                ).load_execution_plan(
                    batch_task_id,
                    continue_existing=continue_existing,
                )
            )
        except Exception as exc:  # noqa: BLE001 - 工具、规格或快照异常映射为稳定错误码
            error = app_error_from_exception(exc)
            return JobRunOutcome(
                status=JobStatus.FAILED,
                error_code=error.code,
                error_params=dict(error.params),
            )

        if plan.get("skip_status") == GenerationTaskStatus.SUCCEEDED:
            return JobRunOutcome(status=JobStatus.SUCCEEDED)

        ctx.raise_if_cancelled()

        project_id = int(plan["project_id"])
        script_task_id = plan["script_task_id"]
        detached_preset = plan["detached_preset"]
        seed_strategy: SeedStrategy = plan["seed_strategy"]
        candidate_count = int(plan["candidate_count"])
        pages_to_generate: list[dict[str, Any]] = list(plan["pages"])
        already_completed_candidates = int(plan["already_completed_candidates"])
        total_candidates_in_snapshot = int(plan["total_candidates"])
        unresolved_runs = list(plan["unresolved_runs"])
        succeeded_keys = set(plan["succeeded_keys"])
        default_comfy_client = plan["comfy_client"]

        # 续跑前先在无 DB 会话状态下确认全部遗留外部请求，防止对仍运行或已成功的请求重复提交。
        recoveries: dict[tuple[int, int], Any] = {}
        if unresolved_runs:
            try:
                recoveries, confirmed_failed_run_ids = (
                    await image_generation_service_module.ImageGenerationService.inspect_batch_recoveries_async(
                        unresolved_runs=unresolved_runs,
                        succeeded_keys=succeeded_keys,
                        detached_preset=detached_preset,
                        default_comfy_client=default_comfy_client,
                        store=ctx.store,
                        cancel_token=ctx.cancel_token,
                    )
                )
            except JobCancelledError:
                raise
            except AppError as exc:
                return JobRunOutcome(
                    status=JobStatus.FAILED,
                    error_code=exc.code,
                    error_params=dict(exc.params),
                )
            except Exception as exc:  # noqa: BLE001 - 外部探测失败归类为不可恢复
                error = app_error_from_exception(exc)
                return JobRunOutcome(
                    status=JobStatus.FAILED,
                    error_code=error.code,
                    error_params=dict(error.params),
                )
            if confirmed_failed_run_ids:
                await self._mark_confirmed_failed_runs(ctx, confirmed_failed_run_ids)

        ctx.raise_if_cancelled()

        try:
            renderer = image_generation_service_module.backend_for_preset(
                detached_preset,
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

        total_pages = len(pages_to_generate)
        remaining_candidates = sum(len(page["seeds"]) for page in pages_to_generate)
        succeeded_pages = 0
        failed_pages = 0
        completed_candidates = already_completed_candidates
        failure_codes: list[str] = []

        await ctx.progress(
            {
                "stage": "start",
                "task_id": batch_task_id,
                "script_task_id": script_task_id,
                "total": total_pages,
                "completed": 0,
                "succeeded": 0,
                "failed": 0,
                "batch_size": remaining_candidates,
                "total_candidates": total_candidates_in_snapshot,
                "completed_candidates": completed_candidates,
                "seed_strategy": seed_strategy.value,
                "provider": detached_preset.provider.value,
                "prompt_type": detached_preset.prompt_type.value,
            }
        )

        if not pages_to_generate:
            return JobRunOutcome(
                status=JobStatus.SUCCEEDED,
                result=self._result_summary(
                    batch_task_id=batch_task_id,
                    script_task_id=script_task_id,
                    succeeded_pages=0,
                    failed_pages=0,
                    total_pages=0,
                    completed_candidates=completed_candidates,
                    total_candidates=total_candidates_in_snapshot,
                ),
            )

        for page_plan in pages_to_generate:
            # 暂停只阻止后续页面提交，绝不中断已提交到 Provider 的当前请求。
            if ctx.is_cancelled:
                return JobRunOutcome(
                    status=JobStatus.SUSPENDED,
                    result=self._result_summary(
                        batch_task_id=batch_task_id,
                        script_task_id=script_task_id,
                        succeeded_pages=succeeded_pages,
                        failed_pages=failed_pages,
                        total_pages=total_pages,
                        completed_candidates=completed_candidates,
                        total_candidates=total_candidates_in_snapshot,
                    ),
                )

            page_id = int(page_plan["page_id"])
            page_no = int(page_plan["page_no"])
            image_spec_id = int(page_plan["image_spec_id"])
            spec_payload = page_plan["spec"]
            page_seeds: list[tuple[int, int]] = list(page_plan["seeds"])

            page_task_id = await self._create_page_task(
                ctx=ctx,
                project_id=project_id,
                script_task_id=script_task_id,
                batch_task_id=batch_task_id,
                page_id=page_id,
                tool_preset_id=detached_preset.id,
                seed_strategy=seed_strategy,
                candidate_count=candidate_count,
                batch_size=len(page_seeds),
            )
            await ctx.progress(
                {
                    "stage": "page_task",
                    "task_id": batch_task_id,
                    "script_task_id": script_task_id,
                    "page_task_id": page_task_id,
                    "page_id": page_id,
                    "page_no": page_no,
                    "image_spec_id": image_spec_id,
                    "candidate_count": len(page_seeds),
                    "completed": succeeded_pages,
                    "succeeded": succeeded_pages,
                    "failed": failed_pages,
                    "total": total_pages,
                    "completed_candidates": completed_candidates,
                    "total_candidates": total_candidates_in_snapshot,
                }
            )

            page_failed = False
            page_cancelled = False
            page_error_code: str | None = None

            try:
                for candidate_index, seed in page_seeds:
                    if ctx.is_cancelled:
                        page_cancelled = True
                        break

                    spec_degradations = list(spec_payload.get("warnings") or [])
                    recovery = recoveries.get((page_id, candidate_index))
                    if recovery is not None:
                        recovered_run, candidate_renderer, submission = recovery
                        run_id = int(recovered_run["id"])
                        effective_seed = int(recovered_run["seed"])
                    else:
                        run_id = await self._create_candidate_run(
                            ctx=ctx,
                            page_task_id=page_task_id,
                            batch_task_id=batch_task_id,
                            page_id=page_id,
                            image_spec_id=image_spec_id,
                            detached_preset=detached_preset,
                            candidate_index=candidate_index,
                            seed=seed,
                            seed_strategy=seed_strategy,
                            spec_payload=spec_payload,
                        )
                        candidate_renderer = renderer
                        effective_seed = seed
                        submission = None

                    try:
                        if submission is None:
                            submission = await candidate_renderer.submit(
                                spec=spec_payload,
                                seed=effective_seed,
                            )
                        degradations = (
                            submission.degradations
                            if recovery is not None
                            else spec_degradations + submission.degradations
                        )
                        await self._record_candidate_submitted(
                            ctx=ctx,
                            page_task_id=page_task_id,
                            run_id=run_id,
                            submission=submission,
                            degradations=degradations,
                        )
                        await ctx.progress(
                            {
                                "stage": "queued",
                                "task_id": batch_task_id,
                                "script_task_id": script_task_id,
                                "page_task_id": page_task_id,
                                "generation_run_id": run_id,
                                "page_id": page_id,
                                "page_no": page_no,
                                "external_request_id": submission.external_id,
                                "candidate_index": candidate_index,
                                "seed": effective_seed,
                                "seed_applied": submission.seed_applied,
                                "degradations": degradations,
                                "completed": succeeded_pages,
                                "succeeded": succeeded_pages,
                                "failed": failed_pages,
                                "total": total_pages,
                                "completed_candidates": completed_candidates,
                                "total_candidates": total_candidates_in_snapshot,
                            }
                        )
                        artifacts = await candidate_renderer.wait(
                            submission,
                            poll_interval_seconds=poll_interval_seconds,
                            timeout_seconds=wait_timeout_seconds,
                        )
                        image_payloads = await self._complete_candidate_artifacts(
                            ctx=ctx,
                            run_id=run_id,
                            page_id=page_id,
                            page_no=page_no,
                            seed=effective_seed,
                            workflow_name=detached_preset.name,
                            submission=submission,
                            artifacts=artifacts,
                        )
                        completed_candidates += 1
                        for image_payload in image_payloads:
                            await ctx.progress(
                                {
                                    "stage": "image",
                                    "task_id": batch_task_id,
                                    "script_task_id": script_task_id,
                                    "page_task_id": page_task_id,
                                    "generation_run_id": run_id,
                                    "page_id": page_id,
                                    "page_no": page_no,
                                    "image": image_payload,
                                    "completed": succeeded_pages,
                                    "succeeded": succeeded_pages,
                                    "failed": failed_pages,
                                    "total": total_pages,
                                    "completed_candidates": completed_candidates,
                                    "total_candidates": total_candidates_in_snapshot,
                                }
                            )
                    except JobCancelledError:
                        raise
                    except Exception as exc:
                        page_error_code = await self._fail_candidate_run(ctx, run_id, exc)
                        raise
            except JobCancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - 单页失败后继续处理其余页面
                page_failed = True
                if page_error_code is None:
                    page_error_code = app_error_from_exception(exc).code
                failure_codes.append(page_error_code)
                await self._fail_page_task(ctx, page_task_id, page_error_code)
                failed_pages += 1
                await ctx.progress(
                    {
                        "stage": "page_error",
                        "task_id": batch_task_id,
                        "script_task_id": script_task_id,
                        "page_task_id": page_task_id,
                        "page_id": page_id,
                        "page_no": page_no,
                        "error_code": page_error_code,
                        "completed": succeeded_pages,
                        "succeeded": succeeded_pages,
                        "failed": failed_pages,
                        "total": total_pages,
                        "completed_candidates": completed_candidates,
                        "total_candidates": total_candidates_in_snapshot,
                    }
                )
                continue

            if page_cancelled:
                await self._suspend_page_task(ctx, page_task_id)
                return JobRunOutcome(
                    status=JobStatus.SUSPENDED,
                    result=self._result_summary(
                        batch_task_id=batch_task_id,
                        script_task_id=script_task_id,
                        succeeded_pages=succeeded_pages,
                        failed_pages=failed_pages,
                        total_pages=total_pages,
                        completed_candidates=completed_candidates,
                        total_candidates=total_candidates_in_snapshot,
                    ),
                )

            if not page_failed:
                await self._complete_page_task(ctx, page_task_id, page_id)
                succeeded_pages += 1
                await ctx.progress(
                    {
                        "stage": "page_done",
                        "task_id": batch_task_id,
                        "script_task_id": script_task_id,
                        "page_task_id": page_task_id,
                        "page_id": page_id,
                        "page_no": page_no,
                        "completed": succeeded_pages,
                        "succeeded": succeeded_pages,
                        "failed": failed_pages,
                        "total": total_pages,
                        "completed_candidates": completed_candidates,
                        "total_candidates": total_candidates_in_snapshot,
                    }
                )

        result_summary = self._result_summary(
            batch_task_id=batch_task_id,
            script_task_id=script_task_id,
            succeeded_pages=succeeded_pages,
            failed_pages=failed_pages,
            total_pages=total_pages,
            completed_candidates=completed_candidates,
            total_candidates=total_candidates_in_snapshot,
        )
        if failed_pages > 0:
            unique_codes = set(failure_codes)
            batch_error_code = (
                next(iter(unique_codes))
                if succeeded_pages == 0 and len(unique_codes) == 1
                else "image_generation.partial_failure"
            )
            return JobRunOutcome(
                status=JobStatus.FAILED,
                error_code=batch_error_code,
                result=result_summary,
            )

        return JobRunOutcome(
            status=JobStatus.SUCCEEDED,
            result=result_summary,
        )

    async def _fenced_write(
        self,
        ctx: JobContext,
        fn: Callable[[Session], Any],
    ) -> Any:
        def _execute(session: Session) -> Any:
            result = fn(session)
            if not JobRepository(session).has_active_lease(
                ctx.job_id,
                ctx.run_token,
                for_update=True,
            ):
                raise JobCancelledError(f"Job {ctx.job_id} lost its active lease")
            session.commit()
            return result

        return await ctx.db_if_lease_active(_execute)

    async def _mark_confirmed_failed_runs(
        self,
        ctx: JobContext,
        run_ids: list[int],
    ) -> None:
        await self._fenced_write(
            ctx,
            lambda session: self._service_factory(
                session, ctx.store
            ).mark_confirmed_failed_runs(run_ids, commit=False),
        )

    async def _create_page_task(
        self,
        *,
        ctx: JobContext,
        project_id: int,
        script_task_id: int | None,
        batch_task_id: int,
        page_id: int,
        tool_preset_id: int,
        seed_strategy: SeedStrategy,
        candidate_count: int,
        batch_size: int,
    ) -> int:
        return int(
            await self._fenced_write(
                ctx,
                lambda session: self._service_factory(
                    session, ctx.store
                ).create_page_task(
                    project_id=project_id,
                    script_task_id=script_task_id,
                    batch_task_id=batch_task_id,
                    page_id=page_id,
                    tool_preset_id=tool_preset_id,
                    seed_strategy=seed_strategy,
                    candidate_count=candidate_count,
                    batch_size=batch_size,
                    commit=False,
                ),
            )
        )

    async def _create_candidate_run(
        self,
        *,
        ctx: JobContext,
        page_task_id: int,
        batch_task_id: int,
        page_id: int,
        image_spec_id: int,
        detached_preset: Any,
        candidate_index: int,
        seed: int,
        seed_strategy: SeedStrategy,
        spec_payload: dict[str, Any],
    ) -> int:
        return int(
            await self._fenced_write(
                ctx,
                lambda session: self._service_factory(
                    session, ctx.store
                ).create_candidate_run(
                    page_task_id=page_task_id,
                    batch_task_id=batch_task_id,
                    page_id=page_id,
                    image_spec_id=image_spec_id,
                    detached_preset=detached_preset,
                    candidate_index=candidate_index,
                    seed=seed,
                    seed_strategy=seed_strategy,
                    spec_payload=spec_payload,
                    commit=False,
                ),
            )
        )

    async def _record_candidate_submitted(
        self,
        *,
        ctx: JobContext,
        page_task_id: int,
        run_id: int,
        submission: Any,
        degradations: list[Any],
    ) -> None:
        await self._fenced_write(
            ctx,
            lambda session: self._service_factory(
                session, ctx.store
            ).record_candidate_submitted(
                page_task_id=page_task_id,
                run_id=run_id,
                submission=submission,
                degradations=degradations,
                commit=False,
            ),
        )

    async def _complete_candidate_artifacts(
        self,
        *,
        ctx: JobContext,
        run_id: int,
        page_id: int,
        page_no: int,
        seed: int,
        workflow_name: str,
        submission: Any,
        artifacts: list[Any],
    ) -> list[dict[str, Any]]:
        return list(
            await self._fenced_write(
                ctx,
                lambda session: self._service_factory(
                    session, ctx.store
                ).complete_candidate_artifacts(
                    run_id=run_id,
                    page_id=page_id,
                    page_no=page_no,
                    seed=seed,
                    workflow_name=workflow_name,
                    submission=submission,
                    artifacts=artifacts,
                    commit=False,
                ),
            )
        )

    async def _fail_candidate_run(
        self,
        ctx: JobContext,
        run_id: int,
        exc: Exception,
    ) -> str:
        return str(
            await self._fenced_write(
                ctx,
                lambda session: self._service_factory(
                    session, ctx.store
                ).fail_candidate_run(run_id, exc, commit=False),
            )
        )

    async def _complete_page_task(
        self,
        ctx: JobContext,
        page_task_id: int,
        page_id: int,
    ) -> None:
        await self._fenced_write(
            ctx,
            lambda session: self._service_factory(
                session, ctx.store
            ).complete_page_task(
                page_task_id=page_task_id,
                page_id=page_id,
                commit=False,
            ),
        )

    async def _fail_page_task(
        self,
        ctx: JobContext,
        page_task_id: int,
        error_code: str,
    ) -> None:
        await self._fenced_write(
            ctx,
            lambda session: self._service_factory(
                session, ctx.store
            ).fail_page_task(
                page_task_id=page_task_id,
                error_code=error_code,
                commit=False,
            ),
        )

    async def _suspend_page_task(
        self,
        ctx: JobContext,
        page_task_id: int,
    ) -> None:
        await self._fenced_write(
            ctx,
            lambda session: self._service_factory(
                session, ctx.store
            ).suspend_page_task(
                page_task_id=page_task_id,
                commit=False,
            ),
        )

    @staticmethod
    def _result_summary(
        *,
        batch_task_id: int,
        script_task_id: int | None,
        succeeded_pages: int,
        failed_pages: int,
        total_pages: int,
        completed_candidates: int,
        total_candidates: int,
    ) -> dict[str, Any]:
        return {
            "task_id": batch_task_id,
            "script_task_id": script_task_id,
            "total": total_pages,
            "succeeded": succeeded_pages,
            "failed": failed_pages,
            "progress": {
                "completed": succeeded_pages,
                "succeeded": succeeded_pages,
                "failed": failed_pages,
                "total": total_pages,
                "completed_candidates": completed_candidates,
                "total_candidates": total_candidates,
            },
        }
