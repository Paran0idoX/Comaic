"""ImageSpec 编译后台 Job 编排器：并发规划阶段仅使用不可变快照，全部落库经 ctx.db_if_lease_active 短会话完成。"""

from __future__ import annotations

import asyncio
from contextlib import suppress
from typing import Any, Callable

from sqlalchemy.orm import Session

from backend.i18n.errors import app_error_from_exception
from backend.jobs.context import JobCancelledError, JobContext
from backend.jobs.models import BackgroundJob
from backend.jobs.registry import JobRunOutcome
from backend.jobs.repository import JobRepository
from backend.llm_clients.concurrency import (
    AdaptiveConcurrencyController,
    concurrency_controller_scope,
)
from backend.llm_clients.prompt_cache import PrefixCacheWarmupGate, warmup_gate_scope
from backend.llm_clients.resilience import cancel_token_scope
from backend.llm_clients.usage import LLMUsageTracker, llm_usage_scope
from backend.models.enums import (
    CompilationStatus,
    ImagePromptType,
    JobKind,
    JobLane,
    JobStatus,
    ResolvedOutputLanguage,
)
from backend.repositories.image_spec_repository import ImageSpecRepository
import backend.services.image_spec_service as image_spec_service_module
from backend.utils.output_language import coerce_resolved_output_language


def _default_service_factory(session: Session) -> image_spec_service_module.ImageSpecService:
    return image_spec_service_module.ImageSpecService(ImageSpecRepository(session))


class ImageSpecCompileHandler:
    """编排 llm 通道上的 ImageSpec 编译任务，支持并发镜头规划与即时协作取消。"""

    kind = JobKind.IMAGE_SPEC_COMPILE
    lane = JobLane.LLM

    def __init__(
        self,
        *,
        service_factory: Callable[[Session], image_spec_service_module.ImageSpecService] | None = None,
    ) -> None:
        self._service_factory = service_factory or _default_service_factory

    def on_start(self, session: Session, job: BackgroundJob) -> None:
        service = self._service_factory(session)
        existing = service.repository.get_image_spec_compilation(job.target_id)
        if existing is None or existing.status == CompilationStatus.SUCCEEDED:
            return
        service.sync_compilation_status_from_job(
            job.target_id,
            status=CompilationStatus.RUNNING,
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
        compilation_status = {
            JobStatus.SUCCEEDED: CompilationStatus.SUCCEEDED,
            JobStatus.FAILED: CompilationStatus.FAILED,
            JobStatus.SUSPENDED: CompilationStatus.SUSPENDED,
        }[status]
        service = self._service_factory(session)
        service.sync_compilation_status_from_job(
            job.target_id,
            status=compilation_status,
            error_code=error_code if status != JobStatus.SUCCEEDED else None,
            commit=False,
        )

    def reconcile_interrupted(self, session: Session, job: BackgroundJob) -> None:
        service = self._service_factory(session)
        service.sync_compilation_status_from_job(
            job.target_id,
            status=CompilationStatus.SUSPENDED,
            error_code="image_spec.compilation_interrupted",
            commit=False,
        )

    async def run(self, ctx: JobContext) -> JobRunOutcome:
        compilation_id = int(ctx.params.get("compilation_id", ctx.target_id))
        script_id = int(ctx.params["script_id"])
        prompt_type = ImagePromptType(
            ctx.params.get("prompt_type") or ImagePromptType.NATURAL_LANGUAGE.value
        )
        total_pages = int(ctx.params.get("total_pages", 0))
        total_specs = int(ctx.params.get("total_specs", total_pages))
        completed_pages = int(ctx.params.get("initial_completed_pages", 0))
        completed_specs = int(ctx.params.get("initial_completed_specs", 0))
        reused_page_nos = [int(item) for item in ctx.params.get("reused_page_nos", [])]
        pending_pages = list(ctx.params.get("pending_pages") or [])
        propose_manual = bool(ctx.params["propose_manual"])
        concurrency = max(1, min(int(ctx.params.get("concurrency", 8)), 20))
        output_language = coerce_resolved_output_language(
            ctx.params["output_language"],
            default=ResolvedOutputLanguage.CHINESE,
        )
        planner_preset_snapshot = ctx.params.get("planner_preset_snapshot")
        planner_system_prompt = str(ctx.params.get("planner_system_prompt", ""))
        global_system_prompt_hash = str(ctx.params.get("global_system_prompt_hash", ""))
        llm_config_id = ctx.params.get("llm_config_id")
        llm_model = ctx.params.get("llm_model")

        already_terminal = await ctx.db(
            lambda session: self._check_already_terminal(session, compilation_id)
        )
        if already_terminal == CompilationStatus.SUCCEEDED:
            return JobRunOutcome(status=JobStatus.SUCCEEDED)

        ctx.raise_if_cancelled()

        failed_pages: list[dict[str, Any]] = []
        await ctx.progress(
            {
                "kind": "resume" if reused_page_nos else "start",
                "script_id": script_id,
                "compilation_id": compilation_id,
                "prompt_type": prompt_type.value,
                "total_pages": total_pages,
                "completed_pages": completed_pages,
                "completed": completed_specs,
                "total": total_specs,
                "completed_specs": completed_specs,
                "total_specs": total_specs,
                "reused_page_nos": reused_page_nos,
                "failed_pages": [],
                "output_language": output_language.value,
                "prompt_language": output_language.value,
            }
        )

        if not pending_pages:
            return JobRunOutcome(
                status=JobStatus.SUCCEEDED,
                result=self._result_summary(
                    compilation_id=compilation_id,
                    script_id=script_id,
                    completed_pages=total_pages,
                    total_pages=total_pages,
                    completed_specs=total_specs,
                    total_specs=total_specs,
                    failed_pages=[],
                ),
            )

        planner = None
        needs_planner = any(
            page_snapshot.get("reusable_shot_plan") is None
            for page_snapshot in pending_pages
        )
        if needs_planner:
            try:
                llm_config = await ctx.db(
                    lambda session: self._service_factory(
                        session
                    ).load_llm_config_for_compilation(llm_config_id)
                )
                planner = await asyncio.to_thread(
                    image_spec_service_module.ShotPlannerAgent,
                    llm_config=llm_config,
                    system_prompt=planner_system_prompt,
                    output_language=output_language,
                    prompt_type=prompt_type,
                )
            except Exception as exc:  # noqa: BLE001 - 模型初始化异常映射为稳定错误码
                error = app_error_from_exception(exc)
                return JobRunOutcome(
                    status=JobStatus.FAILED,
                    error_code=error.code,
                    error_params=dict(error.params),
                )

        ctx.raise_if_cancelled()

        usage_tracker = LLMUsageTracker()
        concurrency_controller = AdaptiveConcurrencyController(concurrency)
        llm_pending_count = sum(
            1
            for page_snapshot in pending_pages
            if page_snapshot.get("reusable_shot_plan") is None
        )
        warmup_gate = PrefixCacheWarmupGate() if llm_pending_count > 1 else None

        async def _plan_one(
            page_snapshot: dict[str, Any],
        ) -> tuple[
            dict[str, Any],
            dict[str, Any] | None,
            dict[str, Any] | None,
            Exception | None,
        ]:
            # 并发 worker 只接触不可变页面快照，绝不访问 SQLAlchemy Session 或 ORM 实例。
            try:
                async with concurrency_controller:
                    if ctx.is_cancelled:
                        raise JobCancelledError(f"Job {ctx.job_id} was cancelled")
                    plan_data, reusable_plan = (
                        await image_spec_service_module.ImageSpecService.plan_page_from_snapshot(
                            page_snapshot,
                            planner=planner,
                            prompt_type=prompt_type,
                        )
                    )
                return page_snapshot, plan_data, reusable_plan, None
            except asyncio.CancelledError:
                if ctx.is_cancelled:
                    raise JobCancelledError(f"Job {ctx.job_id} was cancelled") from None
                raise
            except JobCancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - 单页模型失败不取消其余页面
                return page_snapshot, None, None, exc

        with (
            llm_usage_scope(usage_tracker),
            concurrency_controller_scope(concurrency_controller),
            cancel_token_scope(ctx.cancel_token),
            warmup_gate_scope(warmup_gate),
        ):
            planning_tasks: set[asyncio.Task[Any]] = {
                asyncio.create_task(_plan_one(page_snapshot))
                for page_snapshot in pending_pages
            }
        cancel_watcher = asyncio.create_task(ctx.cancel_token.wait())

        try:
            while planning_tasks:
                if ctx.is_cancelled:
                    return JobRunOutcome(
                        status=JobStatus.SUSPENDED,
                        result=self._result_summary(
                            compilation_id=compilation_id,
                            script_id=script_id,
                            completed_pages=completed_pages,
                            total_pages=total_pages,
                            completed_specs=completed_specs,
                            total_specs=total_specs,
                            failed_pages=failed_pages,
                        ),
                    )
                done, _ = await asyncio.wait(
                    {*planning_tasks, cancel_watcher},
                    return_when=asyncio.FIRST_COMPLETED,
                )
                if cancel_watcher in done or ctx.is_cancelled:
                    return JobRunOutcome(
                        status=JobStatus.SUSPENDED,
                        result=self._result_summary(
                            compilation_id=compilation_id,
                            script_id=script_id,
                            completed_pages=completed_pages,
                            total_pages=total_pages,
                            completed_specs=completed_specs,
                            total_specs=total_specs,
                            failed_pages=failed_pages,
                        ),
                    )

                for finished_task in done:
                    planning_tasks.discard(finished_task)
                    try:
                        page_snapshot, plan_data, reusable_plan, plan_error = (
                            finished_task.result()
                        )
                    except JobCancelledError:
                        return JobRunOutcome(
                            status=JobStatus.SUSPENDED,
                            result=self._result_summary(
                                compilation_id=compilation_id,
                                script_id=script_id,
                                completed_pages=completed_pages,
                                total_pages=total_pages,
                                completed_specs=completed_specs,
                                total_specs=total_specs,
                                failed_pages=failed_pages,
                            ),
                        )

                    if ctx.is_cancelled:
                        return JobRunOutcome(
                            status=JobStatus.SUSPENDED,
                            result=self._result_summary(
                                compilation_id=compilation_id,
                                script_id=script_id,
                                completed_pages=completed_pages,
                                total_pages=total_pages,
                                completed_specs=completed_specs,
                                total_specs=total_specs,
                                failed_pages=failed_pages,
                            ),
                        )

                    page_id = int(page_snapshot["page_id"])
                    page_no = int(page_snapshot["page_no"])
                    if plan_error is not None or plan_data is None:
                        failure = image_spec_service_module.ImageSpecService.build_page_failure(
                            page_id=page_id,
                            page_no=page_no,
                            exc=plan_error or RuntimeError("ShotPlanner returned no plan."),
                            default_code="image_spec.shot_plan_invalid",
                        )
                        failed_pages.append(failure)
                        await self._persist_failure(
                            ctx=ctx,
                            compilation_id=compilation_id,
                            completed_pages=completed_pages,
                            completed_specs=completed_specs,
                            failed_pages=failed_pages,
                        )
                        await ctx.progress(
                            {
                                "kind": "page_error",
                                "script_id": script_id,
                                "compilation_id": compilation_id,
                                "page_id": page_id,
                                "page_no": page_no,
                                "error_code": failure["code"],
                                "total_pages": total_pages,
                                "completed_pages": completed_pages,
                                "completed": completed_specs,
                                "total": total_specs,
                                "completed_specs": completed_specs,
                                "total_specs": total_specs,
                                "failed_pages": list(failed_pages),
                            }
                        )
                        continue

                    next_completed_pages = completed_pages + 1
                    next_completed_specs = completed_specs + 1
                    try:
                        persisted = await self._persist_page(
                            ctx=ctx,
                            compilation_id=compilation_id,
                            prompt_type=prompt_type,
                            page_snapshot=page_snapshot,
                            plan_data=plan_data,
                            reusable_shot_plan=reusable_plan,
                            planner_preset_snapshot=planner_preset_snapshot,
                            planner_system_prompt=planner_system_prompt,
                            global_system_prompt_hash=global_system_prompt_hash,
                            llm_model=llm_model,
                            output_language=output_language,
                            completed_pages=next_completed_pages,
                            completed_specs=next_completed_specs,
                            failed_pages=failed_pages,
                            propose_manual=propose_manual,
                        )
                        completed_pages = next_completed_pages
                        completed_specs = next_completed_specs
                        await ctx.progress(
                            {
                                "kind": "page_done",
                                "script_id": script_id,
                                "compilation_id": compilation_id,
                                "page_id": page_id,
                                "page_no": page_no,
                                "shot_plan_id": persisted["shot_plan_id"],
                                "shot_plan_reused": persisted["shot_plan_reused"],
                                "total_pages": total_pages,
                                "completed_pages": completed_pages,
                                "completed": completed_specs,
                                "total": total_specs,
                                "completed_specs": completed_specs,
                                "total_specs": total_specs,
                                "failed_pages": list(failed_pages),
                            }
                        )
                    except JobCancelledError:
                        raise
                    except Exception as exc:  # noqa: BLE001 - 单页编译落库异常不阻断其余页面
                        failure = image_spec_service_module.ImageSpecService.build_page_failure(
                            page_id=page_id,
                            page_no=page_no,
                            exc=exc,
                        )
                        failed_pages.append(failure)
                        await self._persist_failure(
                            ctx=ctx,
                            compilation_id=compilation_id,
                            completed_pages=completed_pages,
                            completed_specs=completed_specs,
                            failed_pages=failed_pages,
                        )
                        await ctx.progress(
                            {
                                "kind": "page_error",
                                "script_id": script_id,
                                "compilation_id": compilation_id,
                                "page_id": page_id,
                                "page_no": page_no,
                                "error_code": failure["code"],
                                "total_pages": total_pages,
                                "completed_pages": completed_pages,
                                "completed": completed_specs,
                                "total": total_specs,
                                "completed_specs": completed_specs,
                                "total_specs": total_specs,
                                "failed_pages": list(failed_pages),
                            }
                        )
        finally:
            cancel_watcher.cancel()
            with suppress(asyncio.CancelledError):
                await cancel_watcher
            for task in planning_tasks:
                if not task.done():
                    task.cancel()
            if planning_tasks:
                await asyncio.gather(*planning_tasks, return_exceptions=True)

        if ctx.is_cancelled:
            return JobRunOutcome(
                status=JobStatus.SUSPENDED,
                result=self._result_summary(
                    compilation_id=compilation_id,
                    script_id=script_id,
                    completed_pages=completed_pages,
                    total_pages=total_pages,
                    completed_specs=completed_specs,
                    total_specs=total_specs,
                    failed_pages=failed_pages,
                ),
            )

        if failed_pages:
            batch_error_code = image_spec_service_module.ImageSpecService.resolve_batch_failure_code(
                failed_pages
            )
            return JobRunOutcome(
                status=JobStatus.FAILED,
                error_code=batch_error_code,
                error_params={"count": len(failed_pages)},
                result=self._result_summary(
                    compilation_id=compilation_id,
                    script_id=script_id,
                    completed_pages=completed_pages,
                    total_pages=total_pages,
                    completed_specs=completed_specs,
                    total_specs=total_specs,
                    failed_pages=failed_pages,
                ),
            )

        return JobRunOutcome(
            status=JobStatus.SUCCEEDED,
            result=self._result_summary(
                compilation_id=compilation_id,
                script_id=script_id,
                completed_pages=total_pages,
                total_pages=total_pages,
                completed_specs=total_specs,
                total_specs=total_specs,
                failed_pages=[],
                llm_usage=usage_tracker.to_summary(),
            ),
        )

    def _check_already_terminal(
        self,
        session: Session,
        compilation_id: int,
    ) -> CompilationStatus | None:
        item = self._service_factory(session).repository.get_image_spec_compilation(compilation_id)
        return item.status if item is not None else None

    async def _persist_page(
        self,
        *,
        ctx: JobContext,
        compilation_id: int,
        prompt_type: ImagePromptType,
        page_snapshot: dict[str, Any],
        plan_data: dict[str, Any],
        reusable_shot_plan: dict[str, Any] | None,
        planner_preset_snapshot: dict[str, Any] | None,
        planner_system_prompt: str,
        global_system_prompt_hash: str,
        llm_model: str | None,
        output_language: ResolvedOutputLanguage,
        completed_pages: int,
        completed_specs: int,
        failed_pages: list[dict[str, Any]],
        propose_manual: bool = False,
    ) -> dict[str, Any]:
        def _write(session: Session) -> dict[str, Any]:
            service = self._service_factory(session)
            result = service.persist_page_result(
                compilation_id,
                page_snapshot,
                prompt_type=prompt_type,
                plan_data=plan_data,
                reusable_shot_plan=reusable_shot_plan,
                planner_preset_snapshot=planner_preset_snapshot,
                planner_system_prompt=planner_system_prompt,
                global_system_prompt_hash=global_system_prompt_hash,
                llm_model=llm_model,
                output_language=output_language,
                completed_pages=completed_pages,
                completed_specs=completed_specs,
                failed_pages=failed_pages,
                propose_manual=propose_manual,
                commit=False,
            )
            if not JobRepository(session).has_active_lease(
                ctx.job_id,
                ctx.run_token,
                for_update=True,
            ):
                raise JobCancelledError(f"Job {ctx.job_id} lost its active lease")
            session.commit()
            return result

        return await ctx.db_if_lease_active(_write)

    async def _persist_failure(
        self,
        *,
        ctx: JobContext,
        compilation_id: int,
        completed_pages: int,
        completed_specs: int,
        failed_pages: list[dict[str, Any]],
    ) -> None:
        def _write(session: Session) -> None:
            service = self._service_factory(session)
            service.record_page_failure(
                compilation_id,
                completed_pages=completed_pages,
                completed_specs=completed_specs,
                failed_pages=failed_pages,
                commit=False,
            )
            if not JobRepository(session).has_active_lease(
                ctx.job_id,
                ctx.run_token,
                for_update=True,
            ):
                raise JobCancelledError(f"Job {ctx.job_id} lost its active lease")
            session.commit()

        await ctx.db_if_lease_active(_write)

    @staticmethod
    def _result_summary(
        *,
        compilation_id: int,
        script_id: int,
        completed_pages: int,
        total_pages: int,
        completed_specs: int,
        total_specs: int,
        failed_pages: list[dict[str, Any]],
        llm_usage: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return {
            "compilation_id": compilation_id,
            "script_id": script_id,
            "progress": {
                "completed": completed_specs,
                "total": total_specs,
                "completed_specs": completed_specs,
                "total_specs": total_specs,
                "completed_pages": completed_pages,
                "total_pages": total_pages,
                "failed_pages": list(failed_pages),
            },
            **(
                {"llm_usage": llm_usage}
                if isinstance(llm_usage, dict) and llm_usage.get("calls", 0) > 0
                else {}
            ),
        }
