"""参考图批量提示词准备后台 Job 编排器：同主体串行防重复提炼、异主体有界并发、支持协作暂停与租约围栏。"""

from __future__ import annotations

import asyncio
from contextlib import suppress
from typing import Any, Callable

from sqlalchemy.orm import Session

from backend.api.schemas.references import ReferencePromptPreviewRequest
from backend.i18n.errors import app_error_from_exception
from backend.jobs.context import JobCancelledError, JobContext
from backend.jobs.models import BackgroundJob
from backend.jobs.registry import JobRunOutcome
from backend.llm_clients.concurrency import (
    AdaptiveConcurrencyController,
    concurrency_controller_scope,
)
from backend.llm_clients.prompt_cache import (
    PrefixCacheWarmupGate,
    active_warmup_gate,
    warmup_gate_scope,
)
from backend.llm_clients.resilience import cancel_token_scope
from backend.llm_clients.usage import LLMUsageTracker, llm_usage_scope
from backend.models.enums import (
    CompilationStatus,
    JobKind,
    JobLane,
    JobStatus,
    VisualEntityType,
)
from backend.repositories.reference_generation_repository import (
    ReferenceGenerationRepository,
)
from backend.services.references.generation_service import (
    REFERENCE_PROMPT_BATCH_CONCURRENCY,
    ReferenceGenerationService,
)
from backend.services.references.profiles import ReferencePromptCacheService


def _default_service_factory(session: Session) -> ReferenceGenerationService:
    return ReferenceGenerationService(ReferenceGenerationRepository(session))


def _owner_lock_key(item: ReferencePromptPreviewRequest) -> tuple[str, int | None]:
    """同人物多造型共享身份摘要，必须按主体串行；不同主体共享并发配额。"""

    owner_id = (
        item.character_id
        if item.entity_type == VisualEntityType.CHARACTER
        else (
            item.scene_id
            if item.entity_type == VisualEntityType.SCENE
            else item.prop_id
        )
    )
    return (item.entity_type.value, owner_id)


async def _await_cancellable(coro, cancel_token: asyncio.Event, job_id: int):
    """在当前事件循环等待异步模型调用，并在收到暂停/失租信号时立即取消。"""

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


class ReferencePromptBatchHandler:
    """编排 llm 通道上的参考图批量提示词准备任务，不持有长会话，不在请求内执行。"""

    kind = JobKind.REFERENCE_PROMPT_BATCH
    lane = JobLane.LLM

    def __init__(
        self,
        *,
        service_factory: Callable[[Session], ReferenceGenerationService] | None = None,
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

    async def _prepare_single_item(
        self,
        ctx: JobContext,
        *,
        project_id: int,
        item: ReferencePromptPreviewRequest,
    ) -> dict[str, Any]:
        """两阶段短会话准备单条参考图预览：LLM 提炼在事件循环执行，写库前校验租约有效。"""

        payload_kwargs = item.model_dump()
        planned = await ctx.db_if_lease_active(
            lambda session: self._service_factory(session).plan_reference_prompt_preview(
                project_id=project_id,
                **payload_kwargs,
            )
        )
        if planned["done"]:
            return planned["preview"]

        ctx.raise_if_cancelled()
        plan = planned["plan"]
        warmup_gate = active_warmup_gate()
        if warmup_gate is not None:
            async with warmup_gate.enter(ctx.cancel_token):
                generated_prompts = await _await_cancellable(
                    ReferencePromptCacheService.generate_prompts(plan),
                    ctx.cancel_token,
                    ctx.job_id,
                )
        else:
            generated_prompts = await _await_cancellable(
                ReferencePromptCacheService.generate_prompts(plan),
                ctx.cancel_token,
                ctx.job_id,
            )
        ctx.raise_if_cancelled()

        finalize_kwargs = {
            key: value
            for key, value in payload_kwargs.items()
            if key != "refresh_prompts"
        }
        return await ctx.db_if_lease_active(
            lambda session: self._service_factory(session).finalize_reference_prompt_preview(
                project_id=project_id,
                plan=plan,
                generated_prompts=generated_prompts,
                **finalize_kwargs,
            )
        )

    @staticmethod
    def _result_summary(
        *,
        project_id: int,
        total: int,
        completed: int,
        failed: int,
        llm_usage: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return {
            "project_id": project_id,
            "total": total,
            "completed": completed,
            "failed": failed,
            "progress": {
                "completed": completed,
                "failed": failed,
                "total": total,
            },
            **(
                {"llm_usage": llm_usage}
                if isinstance(llm_usage, dict) and llm_usage.get("calls", 0) > 0
                else {}
            ),
        }

    async def run(self, ctx: JobContext) -> JobRunOutcome:
        project_id = int(ctx.params.get("project_id", ctx.target_id))
        raw_items = list(ctx.params.get("items") or [])
        concurrency = max(
            1,
            min(
                int(ctx.params.get("concurrency", REFERENCE_PROMPT_BATCH_CONCURRENCY)),
                REFERENCE_PROMPT_BATCH_CONCURRENCY,
            ),
        )
        items = [ReferencePromptPreviewRequest.model_validate(raw) for raw in raw_items]
        total = len(items)

        ctx.raise_if_cancelled()
        await ctx.progress(
            {
                "kind": "accepted",
                "project_id": project_id,
                "total": total,
                "completed": 0,
                "failed": 0,
                "concurrency": concurrency,
            }
        )
        if total == 0:
            return JobRunOutcome(
                status=JobStatus.SUCCEEDED,
                result=self._result_summary(
                    project_id=project_id,
                    total=0,
                    completed=0,
                    failed=0,
                ),
            )

        usage_tracker = LLMUsageTracker()
        concurrency_controller = AdaptiveConcurrencyController(concurrency)
        warmup_gate = PrefixCacheWarmupGate() if total > 1 else None
        owner_locks: dict[tuple[str, int | None], asyncio.Lock] = {}
        for item in items:
            owner_locks.setdefault(_owner_lock_key(item), asyncio.Lock())

        completed = 0
        failed = 0
        first_error_code: str | None = None
        first_error_params: dict[str, Any] = {}

        async def _run_item(index: int, item: ReferencePromptPreviewRequest) -> None:
            nonlocal completed, failed, first_error_code, first_error_params
            owner_lock = owner_locks[_owner_lock_key(item)]
            # 先按主体加锁再占并发槽，避免同人物多个造型把其它主体的并发槽位占满。
            async with owner_lock:
                ctx.raise_if_cancelled()
                async with concurrency_controller:
                    ctx.raise_if_cancelled()
                    await ctx.progress(
                        {
                            "kind": "item",
                            "project_id": project_id,
                            "index": index,
                            "status": CompilationStatus.RUNNING.value,
                            "completed": completed,
                            "failed": failed,
                            "total": total,
                        }
                    )
                    try:
                        preview = await self._prepare_single_item(
                            ctx,
                            project_id=project_id,
                            item=item,
                        )
                    except (JobCancelledError, asyncio.CancelledError):
                        if ctx.is_cancelled:
                            raise JobCancelledError(f"Job {ctx.job_id} was cancelled") from None
                        raise
                    except Exception as exc:  # noqa: BLE001 - 单项失败隔离，不阻断同批其余对象
                        error = app_error_from_exception(exc)
                        failed += 1
                        if first_error_code is None:
                            first_error_code = error.code
                            first_error_params = dict(error.params)
                        await ctx.progress(
                            {
                                "kind": "item",
                                "project_id": project_id,
                                "index": index,
                                "status": CompilationStatus.FAILED.value,
                                "error_code": error.code,
                                "error_params": dict(error.params),
                                "completed": completed,
                                "failed": failed,
                                "total": total,
                            }
                        )
                        return

                    completed += 1
                    await ctx.progress(
                        {
                            "kind": "item",
                            "project_id": project_id,
                            "index": index,
                            "status": CompilationStatus.SUCCEEDED.value,
                            "preview": preview,
                            "completed": completed,
                            "failed": failed,
                            "total": total,
                        }
                    )

        with (
            llm_usage_scope(usage_tracker),
            concurrency_controller_scope(concurrency_controller),
            cancel_token_scope(ctx.cancel_token),
            warmup_gate_scope(warmup_gate),
        ):
            item_tasks: set[asyncio.Task[None]] = {
                asyncio.create_task(_run_item(index, item))
                for index, item in enumerate(items)
            }
        cancel_watcher = asyncio.create_task(ctx.cancel_token.wait())

        try:
            while item_tasks:
                if ctx.is_cancelled:
                    return JobRunOutcome(
                        status=JobStatus.SUSPENDED,
                        result=self._result_summary(
                            project_id=project_id,
                            total=total,
                            completed=completed,
                            failed=failed,
                        ),
                    )
                done, _ = await asyncio.wait(
                    {*item_tasks, cancel_watcher},
                    return_when=asyncio.FIRST_COMPLETED,
                )
                if cancel_watcher in done or ctx.is_cancelled:
                    return JobRunOutcome(
                        status=JobStatus.SUSPENDED,
                        result=self._result_summary(
                            project_id=project_id,
                            total=total,
                            completed=completed,
                            failed=failed,
                        ),
                    )
                for finished in done:
                    item_tasks.discard(finished)
                    try:
                        finished.result()
                    except JobCancelledError:
                        return JobRunOutcome(
                            status=JobStatus.SUSPENDED,
                            result=self._result_summary(
                                project_id=project_id,
                                total=total,
                                completed=completed,
                                failed=failed,
                            ),
                        )
        finally:
            cancel_watcher.cancel()
            with suppress(asyncio.CancelledError):
                await cancel_watcher
            for task in item_tasks:
                if not task.done():
                    task.cancel()
            if item_tasks:
                await asyncio.gather(*item_tasks, return_exceptions=True)

        if ctx.is_cancelled:
            return JobRunOutcome(
                status=JobStatus.SUSPENDED,
                result=self._result_summary(
                    project_id=project_id,
                    total=total,
                    completed=completed,
                    failed=failed,
                ),
            )

        summary = self._result_summary(
            project_id=project_id,
            total=total,
            completed=completed,
            failed=failed,
            llm_usage=usage_tracker.to_summary(),
        )
        if failed > 0:
            return JobRunOutcome(
                status=JobStatus.FAILED,
                error_code=first_error_code or "reference.profile_extraction_failed",
                error_params=first_error_params,
                result=summary,
            )
        return JobRunOutcome(
            status=JobStatus.SUCCEEDED,
            result=summary,
        )
