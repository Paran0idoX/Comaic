"""分页脚本复审后台 Job 编排器：仅复审已落库脚本，绝不调用 Writer。"""

from __future__ import annotations

import asyncio
from contextlib import suppress
import logging
from typing import Any, Callable

from sqlalchemy.orm import Session

from backend.api.serializers.scripts import serialize_script_page
from backend.i18n.errors import app_error_from_exception
from backend.jobs.context import JobCancelledError, JobContext
from backend.jobs.models import BackgroundJob
from backend.jobs.registry import JobRunOutcome
from backend.jobs.repository import JobRepository
from backend.llm_clients.concurrency import concurrency_controller_scope
from backend.llm_clients.resilience import cancel_token_scope
from backend.llm_clients.usage import LLMUsageTracker, llm_usage_scope
from backend.models.enums import (
    JobKind,
    JobLane,
    JobStatus,
    PageScriptReviewStatus,
)
from backend.repositories.comic_repository import ComicRepository
import backend.services.script_writing_service as script_writing_module
from backend.services.script_writing_service import (
    ScriptConcurrency,
    ScriptWritingService,
)


logger = logging.getLogger(__name__)


def _default_service_factory(session: Session) -> ScriptWritingService:
    return ScriptWritingService(ComicRepository(session))


class ScriptReviewHandler:
    """编排 llm 通道上的已有脚本复审任务；与规划/写稿共享 comic_script 互斥锁。"""

    kind = JobKind.SCRIPT_REVIEW
    lane = JobLane.LLM

    def __init__(
        self,
        *,
        service_factory: Callable[[Session], ScriptWritingService] | None = None,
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
        del status, error_code, error_params
        self._service_factory(session).reconcile_in_flight(
            job.target_id, reset_writing_sections=False, commit=False
        )

    def reconcile_interrupted(self, session: Session, job: BackgroundJob) -> None:
        self._service_factory(session).reconcile_in_flight(
            job.target_id, reset_writing_sections=False, commit=False
        )

    async def run(self, ctx: JobContext) -> JobRunOutcome:
        script_id = int(ctx.params.get("script_id", ctx.target_id))
        llm_config_id = ctx.params.get("llm_config_id")
        section_max_concurrency = max(
            1, min(20, int(ctx.params.get("section_max_concurrency", 3)))
        )
        raw_page_nos = ctx.params.get("page_nos")
        page_nos = (
            [int(item) for item in raw_page_nos]
            if isinstance(raw_page_nos, list)
            else None
        )

        project_id = ctx.project_id
        total = 0
        passed_count = 0
        failed_count = 0
        failed_page_nos: list[int] = []
        usage_tracker = LLMUsageTracker()

        def _progress_fields() -> dict[str, Any]:
            return {
                "script_id": script_id,
                "project_id": project_id,
                "completed": passed_count,
                "failed": failed_count,
                "total": total,
            }

        def _result_summary() -> dict[str, Any]:
            usage_summary = usage_tracker.to_summary()
            return {
                "script_id": script_id,
                "project_id": project_id,
                "total": total,
                "passed": passed_count,
                "failed": failed_count,
                "failed_page_nos": sorted(failed_page_nos),
                "progress": {
                    "completed": passed_count,
                    "failed": failed_count,
                    "total": total,
                },
                **({"llm_usage": usage_summary} if usage_summary["calls"] > 0 else {}),
            }

        try:
            plan = await ctx.db(
                lambda session: self._service_factory(session).load_review_execution_plan(
                    script_id,
                    page_nos=page_nos,
                    params=ctx.params,
                    llm_config_id=llm_config_id,
                )
            )
            project_id = int(plan["project_id"])
            outline_content = str(plan["outline_content"])
            project_characters = list(plan["project_characters"])
            page_id_by_no: dict[int, int] = dict(plan["page_id_by_no"])
            target_page_nos: list[int] = list(plan["target_page_nos"])
            works = list(plan["works"])
            rules_snapshot = plan["rules_snapshot"]
            llm_config = plan["llm_config"]
            jev_config = plan["jev_config"]
            output_language = plan["output_language"]
            total = len(target_page_nos)

            ctx.raise_if_cancelled()
            await ctx.progress(
                {
                    **_progress_fields(),
                    "kind": "phase",
                    "code": "script.review_existing.started",
                    "count": total,
                    "page_nos": target_page_nos,
                }
            )

            reviewing_pages = await self._mark_target_pages_reviewing(
                ctx=ctx,
                page_ids=[page_id_by_no[pno] for pno in target_page_nos],
            )
            for page_payload in reviewing_pages:
                await ctx.progress(
                    {
                        **_progress_fields(),
                        "kind": "page",
                        "action": "updated",
                        "page": page_payload,
                        "page_no": page_payload["page_no"],
                        "revision_note": "",
                    }
                )

            if not works:
                return JobRunOutcome(status=JobStatus.SUCCEEDED, result=_result_summary())

            slots = ScriptConcurrency.create(min(len(works), section_max_concurrency))

            def _build_supervisors():
                return [
                    script_writing_module.ScriptSupervisorAgent(
                        llm_config=llm_config if rules_snapshot.enabled else None,
                        jev_config=jev_config,
                        rules_snapshot=rules_snapshot,
                        decision_slots=slots.decision,
                        llm_slots=slots.llm,
                        output_language=output_language,
                        prefix_cache_warmup=True,
                    )
                    for _ in works
                ]

            supervisors = await asyncio.to_thread(_build_supervisors)
            ctx.raise_if_cancelled()

            event_queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
            with (
                llm_usage_scope(usage_tracker),
                concurrency_controller_scope(slots.llm),
                cancel_token_scope(ctx.cancel_token),
            ):
                workers = [
                    asyncio.create_task(
                        ScriptWritingService.run_section_review_worker(
                            work=work,
                            event_queue=event_queue,
                            cancel_token=ctx.cancel_token,
                            outline=outline_content,
                            project_characters=project_characters,
                            supervisor_agent=supervisor,
                            slots=slots,
                        )
                    )
                    for work, supervisor in zip(works, supervisors)
                ]

            cancel_watcher = asyncio.create_task(ctx.cancel_token.wait())
            get_task: asyncio.Task[dict[str, Any]] | None = None
            completed_workers = 0

            try:
                while completed_workers < len(workers):
                    if ctx.is_cancelled:
                        return JobRunOutcome(
                            status=JobStatus.SUSPENDED, result=_result_summary()
                        )
                    get_task = asyncio.create_task(event_queue.get())
                    done, _ = await asyncio.wait(
                        {get_task, cancel_watcher},
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                    if cancel_watcher in done or ctx.is_cancelled:
                        if not get_task.done():
                            get_task.cancel()
                            with suppress(asyncio.CancelledError):
                                await get_task
                        get_task = None
                        return JobRunOutcome(
                            status=JobStatus.SUSPENDED, result=_result_summary()
                        )

                    message = get_task.result()
                    get_task = None
                    message_type = message.get("type")

                    if message_type == "worker_done":
                        completed_workers += 1
                        continue
                    if message_type == "suspended":
                        return JobRunOutcome(
                            status=JobStatus.SUSPENDED, result=_result_summary()
                        )
                    if message_type == "worker_error":
                        exc = message["error"]
                        if isinstance(exc, JobCancelledError) or ctx.is_cancelled:
                            return JobRunOutcome(
                                status=JobStatus.SUSPENDED, result=_result_summary()
                            )
                        error = app_error_from_exception(exc)
                        return JobRunOutcome(
                            status=JobStatus.FAILED,
                            error_code=error.code,
                            error_params=dict(error.params),
                            result=_result_summary(),
                        )
                    if message_type == "event":
                        await ctx.progress(
                            {
                                **_progress_fields(),
                                "kind": message["event"],
                                **message["payload"],
                            }
                        )
                        continue
                    if message_type == "page_review":
                        section = message["section"]
                        review = message["review"]
                        page_no = int(review["page_no"])
                        page_id = page_id_by_no[page_no]
                        updated_payload = await self._persist_page_review(
                            ctx=ctx,
                            page_id=page_id,
                            review=review,
                            rules_snapshot=rules_snapshot,
                        )
                        if bool(review["passed"]):
                            passed_count += 1
                        else:
                            failed_count += 1
                            failed_page_nos.append(page_no)
                        await ctx.progress(
                            {
                                **_progress_fields(),
                                "kind": "review",
                                "section_no": section.section_no,
                                **review,
                            }
                        )
                        await ctx.progress(
                            {
                                **_progress_fields(),
                                "kind": "page",
                                "action": "updated",
                                "page": updated_payload,
                                "page_no": updated_payload["page_no"],
                                "revision_note": "",
                            }
                        )
            finally:
                cancel_watcher.cancel()
                with suppress(asyncio.CancelledError):
                    await cancel_watcher
                if get_task is not None and not get_task.done():
                    get_task.cancel()
                    with suppress(asyncio.CancelledError):
                        await get_task
                for worker in workers:
                    if not worker.done():
                        worker.cancel()
                if workers:
                    await asyncio.gather(*workers, return_exceptions=True)

            if ctx.is_cancelled:
                return JobRunOutcome(status=JobStatus.SUSPENDED, result=_result_summary())
            return JobRunOutcome(status=JobStatus.SUCCEEDED, result=_result_summary())
        except JobCancelledError:
            return JobRunOutcome(status=JobStatus.SUSPENDED, result=_result_summary())
        except Exception as exc:  # noqa: BLE001
            logger.exception(
                "Script review job failed job_id=%s script_id=%s",
                ctx.job_id,
                script_id,
            )
            error = app_error_from_exception(exc)
            return JobRunOutcome(
                status=JobStatus.FAILED,
                error_code=error.code,
                error_params=dict(error.params),
                result=_result_summary(),
            )

    async def _mark_target_pages_reviewing(
        self, *, ctx: JobContext, page_ids: list[int]
    ) -> list[dict[str, Any]]:
        def _write(session: Session) -> list[dict[str, Any]]:
            service = self._service_factory(session)
            updated: list[dict[str, Any]] = []
            for page_id in page_ids:
                page = service.repository.update_page_script_review_status(
                    page_id=page_id,
                    status=PageScriptReviewStatus.REVIEWING,
                    error_message=None,
                    commit=False,
                )
                updated.append(serialize_script_page(page))
            if not JobRepository(session).has_active_lease(
                ctx.job_id, ctx.run_token, for_update=True
            ):
                raise JobCancelledError(f"Job {ctx.job_id} lost its active lease")
            session.commit()
            return updated

        return await ctx.db_if_lease_active(_write)

    async def _persist_page_review(
        self,
        *,
        ctx: JobContext,
        page_id: int,
        review: dict[str, Any],
        rules_snapshot: Any | None = None,
    ) -> dict[str, Any]:
        def _write(session: Session) -> dict[str, Any]:
            service = self._service_factory(session)
            updated = service.persist_page_review_outcome(
                page_id=page_id,
                review=review,
                rules_snapshot=rules_snapshot,
                commit=False,
            )
            if not JobRepository(session).has_active_lease(
                ctx.job_id, ctx.run_token, for_update=True
            ):
                raise JobCancelledError(f"Job {ctx.job_id} lost its active lease")
            session.commit()
            return updated

        return await ctx.db_if_lease_active(_write)
