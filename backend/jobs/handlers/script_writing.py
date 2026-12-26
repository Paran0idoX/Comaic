"""Step 2 页面脚本并发写作与监督后台 Job 编排器：严格消费已确认规划，不触碰规划阶段。"""

from __future__ import annotations

import asyncio
from contextlib import suppress
import logging
from typing import Any, Callable

from sqlalchemy.orm import Session

from backend.i18n.errors import AppError, app_error_from_exception
from backend.jobs.context import JobCancelledError, JobContext
from backend.jobs.models import BackgroundJob
from backend.jobs.registry import JobRunOutcome
from backend.jobs.repository import JobRepository
from backend.llm_clients.concurrency import concurrency_controller_scope
from backend.llm_clients.prompt_cache import PrefixCacheWarmupGate, warmup_gate_scope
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
    SectionGenerationError,
    SectionSnapshot,
)


logger = logging.getLogger(__name__)


def _default_service_factory(session: Session) -> ScriptWritingService:
    return ScriptWritingService(ComicRepository(session))


class ScriptWritingHandler:
    """编排 llm 通道上的页面脚本并发写作与监督任务。"""

    kind = JobKind.SCRIPT_WRITING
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
        del error_code, error_params
        service = self._service_factory(session)
        service.reconcile_in_flight(
            job.target_id,
            reset_writing_sections=(status != JobStatus.SUCCEEDED),
            commit=False,
        )

    def reconcile_interrupted(self, session: Session, job: BackgroundJob) -> None:
        service = self._service_factory(session)
        service.reconcile_in_flight(
            job.target_id,
            reset_writing_sections=True,
            commit=False,
        )

    async def run(self, ctx: JobContext) -> JobRunOutcome:
        script_id = int(ctx.params.get("script_id", ctx.target_id))
        llm_config_id = ctx.params.get("llm_config_id")
        section_max_concurrency = max(
            1, min(20, int(ctx.params.get("section_max_concurrency", 3)))
        )
        user_requirement = str(ctx.params.get("user_requirement") or "")
        section_ids = ctx.params.get("section_ids")
        page_nos = ctx.params.get("page_nos")
        overwrite_passed = bool(ctx.params.get("overwrite_passed", False))

        project_id = ctx.project_id
        expected_total = 0
        passed_page_ids: set[int] = set()
        usage_tracker = LLMUsageTracker()

        def _progress_fields() -> dict[str, Any]:
            return {
                "script_id": script_id,
                "project_id": project_id,
                "completed": len(passed_page_ids),
                "failed": 0,
                "total": expected_total,
            }

        def _result_summary() -> dict[str, Any]:
            usage_summary = usage_tracker.to_summary()
            return {
                "script_id": script_id,
                "project_id": project_id,
                "progress": {
                    "completed": len(passed_page_ids),
                    "failed": 0,
                    "total": expected_total,
                },
                **({"llm_usage": usage_summary} if usage_summary["calls"] > 0 else {}),
            }

        try:
            context = await ctx.db(
                lambda session: self._service_factory(session).load_writing_context(
                    script_id,
                    llm_config_id=llm_config_id,
                    params=ctx.params,
                )
            )
            project_id = int(context["project_id"])
            total_pages = int(context["total_pages"])
            outline_content = str(context["outline_content"])
            project_characters = list(context["project_characters"])
            passed_page_ids = set(context["passed_page_ids"])
            rules_snapshot = context["rules_snapshot"]
            llm_config = context["llm_config"]
            jev_config = context["jev_config"]
            output_language = context["output_language"]
            expected_total = total_pages

            ctx.raise_if_cancelled()

            works, prep_events, passed_page_ids = await self._prepare_section_works(
                ctx=ctx,
                script_id=script_id,
                section_ids=section_ids,
                page_nos=page_nos,
                overwrite_passed=overwrite_passed,
            )
            section_payloads_by_id: dict[int, dict[str, Any]] = {}
            for prep_event in prep_events:
                if prep_event["kind"] == "section":
                    section_payloads_by_id[int(prep_event["section"]["id"])] = prep_event[
                        "section"
                    ]
                await ctx.progress({**_progress_fields(), **prep_event})

            if not works:
                return JobRunOutcome(status=JobStatus.SUCCEEDED, result=_result_summary())

            worker_count = min(len(works), section_max_concurrency)
            await ctx.progress(
                {
                    **_progress_fields(),
                    "kind": "phase",
                    "code": "script.sections.concurrent_started",
                    "count": len(works),
                    "section_count": len(works),
                    "worker_count": worker_count,
                    "review_worker_count": worker_count,
                }
            )

            slots = ScriptConcurrency.create(worker_count)

            def _build_agents():
                return [
                    (
                        script_writing_module.PageScriptWriterAgent(
                            llm_config=llm_config,
                            rules_snapshot=rules_snapshot,
                            output_language=output_language,
                        ),
                        script_writing_module.ScriptSupervisorAgent(
                            llm_config=llm_config if rules_snapshot.enabled else None,
                            jev_config=jev_config,
                            rules_snapshot=rules_snapshot,
                            decision_slots=slots.decision,
                            llm_slots=slots.llm,
                            output_language=output_language,
                            prefix_cache_warmup=True,
                        ),
                    )
                    for _ in works
                ]

            agents = await asyncio.to_thread(_build_agents)
            ctx.raise_if_cancelled()

            event_queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
            writer_warmup_gate = PrefixCacheWarmupGate() if len(works) > 1 else None
            with (
                llm_usage_scope(usage_tracker),
                concurrency_controller_scope(slots.llm),
                cancel_token_scope(ctx.cancel_token),
                warmup_gate_scope(writer_warmup_gate),
            ):
                workers = [
                    asyncio.create_task(
                        ScriptWritingService.run_section_writing_worker(
                            worker_no=worker_no,
                            work=work,
                            event_queue=event_queue,
                            cancel_token=ctx.cancel_token,
                            outline=outline_content,
                            total_pages=total_pages,
                            project_characters=project_characters,
                            user_requirement=user_requirement,
                            writer_agent=writer_agent,
                            supervisor_agent=supervisor_agent,
                            slots=slots,
                        )
                    )
                    for worker_no, (work, (writer_agent, supervisor_agent)) in enumerate(
                        zip(works, agents), start=1
                    )
                ]

            cancel_watcher = asyncio.create_task(ctx.cancel_token.wait())
            get_task: asyncio.Task[dict[str, Any]] | None = None
            completed_workers = 0
            saved_pages_by_section: dict[int, dict[int, dict[str, Any]]] = {}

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
                        error = (
                            AppError(
                                code=exc.code, status_code=422, debug_message=str(exc)
                            )
                            if isinstance(exc, SectionGenerationError)
                            else app_error_from_exception(exc)
                        )
                        failed_section = message.get("section")
                        if isinstance(failed_section, SectionSnapshot):
                            failed_page_nos = (
                                list(message.get("target_page_nos") or [])
                                if isinstance(exc, SectionGenerationError)
                                else None
                            )
                            sec_payload, failed_page_payloads = (
                                await self._mark_section_failed(
                                    ctx=ctx,
                                    section_id=failed_section.id,
                                    error_code=error.code,
                                    error_message=str(exc),
                                    failed_page_nos=failed_page_nos,
                                )
                            )
                            section_payloads_by_id[failed_section.id] = sec_payload
                            for page_payload in failed_page_payloads:
                                passed_page_ids.discard(int(page_payload["id"]))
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
                            await ctx.progress(
                                {
                                    **_progress_fields(),
                                    "kind": "section",
                                    "section": sec_payload,
                                }
                            )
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

                    if message_type == "page_review_pending":
                        section = message["section"]
                        updated_pages = await self._mark_pages_reviewing(
                            ctx=ctx,
                            section_id=section.id,
                            page_nos=list(message["page_nos"]),
                        )
                        for page_payload in updated_pages:
                            passed_page_ids.discard(int(page_payload["id"]))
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
                        continue

                    if message_type == "page_save":
                        section = message["section"]
                        page_payload = message["page_payload"]
                        saved_payload = await self._persist_generated_page(
                            ctx=ctx,
                            script_id=script_id,
                            section_id=section.id,
                            page_payload=page_payload,
                        )
                        passed_page_ids.discard(int(saved_payload["id"]))
                        saved_pages_by_section.setdefault(section.id, {})[
                            int(saved_payload["page_no"])
                        ] = saved_payload
                        await ctx.progress(
                            {
                                **_progress_fields(),
                                "kind": "page",
                                "action": (
                                    "updated" if message.get("is_revision") else "created"
                                ),
                                "page": saved_payload,
                                "page_no": saved_payload["page_no"],
                                "revision_note": page_payload.get("revision_note", ""),
                            }
                        )
                        await ctx.progress(
                            {
                                **_progress_fields(),
                                "kind": "phase",
                                "code": "script.page.saved",
                                "section_no": section.section_no,
                                "page_no": saved_payload["page_no"],
                            }
                        )
                        continue

                    if message_type == "page_review":
                        section = message["section"]
                        review = message["review"]
                        updated_payload = await self._persist_page_review(
                            ctx=ctx,
                            script_id=script_id,
                            review=review,
                            rules_snapshot=rules_snapshot,
                        )
                        if bool(review["passed"]):
                            passed_page_ids.add(int(updated_payload["id"]))
                        else:
                            passed_page_ids.discard(int(updated_payload["id"]))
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
                        continue

                    if message_type == "section_review_passed":
                        section = message["section"]
                        completed_section, section_pages = await self._complete_section(
                            ctx=ctx,
                            script_id=script_id,
                            section_id=section.id,
                        )
                        section_payloads_by_id[section.id] = completed_section
                        await ctx.progress(
                            {
                                **_progress_fields(),
                                "kind": "section",
                                "section": completed_section,
                            }
                        )
                        await ctx.progress(
                            {
                                **_progress_fields(),
                                "kind": "section_pages",
                                "section": completed_section,
                                "pages": section_pages,
                                "reviews": message.get("reviews", []),
                            }
                        )
                        continue

                    if message_type == "section_pages":
                        section = message["section"]
                        saved_by_no = saved_pages_by_section.get(section.id, {})
                        section_saved_pages = [
                            saved_by_no[pno] for pno in sorted(saved_by_no)
                        ]
                        section_payload = section_payloads_by_id.get(
                            section.id, section.to_agent_payload()
                        )
                        await ctx.progress(
                            {
                                **_progress_fields(),
                                "kind": "section_pages",
                                "section": section_payload,
                                "pages": section_saved_pages,
                                "reviews": message.get("reviews", []),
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
                "Script writing job failed job_id=%s script_id=%s",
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

    async def _prepare_section_works(
        self,
        *,
        ctx: JobContext,
        script_id: int,
        section_ids: list[int] | None,
        page_nos: list[int] | None,
        overwrite_passed: bool,
    ):
        def _write(session: Session):
            service = self._service_factory(session)
            result = service.prepare_section_writing_works(
                script_id,
                section_ids=section_ids,
                page_nos=page_nos,
                overwrite_passed=overwrite_passed,
                commit=False,
            )
            if not JobRepository(session).has_active_lease(
                ctx.job_id, ctx.run_token, for_update=True
            ):
                raise JobCancelledError(f"Job {ctx.job_id} lost its active lease")
            session.commit()
            return result

        return await ctx.db_if_lease_active(_write)

    async def _persist_generated_page(
        self,
        *,
        ctx: JobContext,
        script_id: int,
        section_id: int,
        page_payload: dict[str, Any],
    ) -> dict[str, Any]:
        def _write(session: Session) -> dict[str, Any]:
            service = self._service_factory(session)
            saved = service.persist_generated_page(
                script_id=script_id,
                section_id=section_id,
                page_payload=page_payload,
                script_review_status=PageScriptReviewStatus.REVIEWING,
                commit=False,
            )
            if not JobRepository(session).has_active_lease(
                ctx.job_id, ctx.run_token, for_update=True
            ):
                raise JobCancelledError(f"Job {ctx.job_id} lost its active lease")
            session.commit()
            return saved

        return await ctx.db_if_lease_active(_write)

    async def _mark_pages_reviewing(
        self, *, ctx: JobContext, section_id: int, page_nos: list[int]
    ) -> list[dict[str, Any]]:
        def _write(session: Session) -> list[dict[str, Any]]:
            service = self._service_factory(session)
            updated = service.mark_pages_reviewing_in_section(
                section_id=section_id, page_nos=page_nos, commit=False
            )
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
        script_id: int,
        review: dict[str, Any],
        rules_snapshot: Any | None = None,
    ) -> dict[str, Any]:
        def _write(session: Session) -> dict[str, Any]:
            service = self._service_factory(session)
            updated = service.persist_page_review_outcome(
                script_id=script_id,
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

    async def _complete_section(
        self, *, ctx: JobContext, script_id: int, section_id: int
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        def _write(session: Session) -> tuple[dict[str, Any], list[dict[str, Any]]]:
            service = self._service_factory(session)
            result = service.complete_section_after_review(
                script_id=script_id, section_id=section_id, commit=False
            )
            if not JobRepository(session).has_active_lease(
                ctx.job_id, ctx.run_token, for_update=True
            ):
                raise JobCancelledError(f"Job {ctx.job_id} lost its active lease")
            session.commit()
            return result

        return await ctx.db_if_lease_active(_write)

    async def _mark_section_failed(
        self,
        *,
        ctx: JobContext,
        section_id: int,
        error_code: str,
        error_message: str,
        failed_page_nos: list[int] | None,
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        def _write(session: Session) -> tuple[dict[str, Any], list[dict[str, Any]]]:
            service = self._service_factory(session)
            result = service.mark_section_failed(
                section_id=section_id,
                error_code=error_code,
                error_message=error_message,
                failed_page_nos=failed_page_nos,
                commit=False,
            )
            if not JobRepository(session).has_active_lease(
                ctx.job_id, ctx.run_token, for_update=True
            ):
                raise JobCancelledError(f"Job {ctx.job_id} lost its active lease")
            session.commit()
            return result

        return await ctx.db_if_lease_active(_write)
