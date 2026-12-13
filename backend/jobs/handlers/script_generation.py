"""分页脚本生成后台 Job 编排器：支持批量与单页生成、续跑、原子规划落库与人工编辑保护。"""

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
from backend.models.enums import (
    JobKind,
    JobLane,
    JobStatus,
    PageScriptReviewStatus,
    ScriptGenerationMode,
    ScriptGenerationTaskStatus,
)
from backend.repositories.comic_repository import ComicRepository
import backend.services.script_service as script_service_module
from backend.services.script_service import (
    ScriptConcurrency,
    ScriptService,
    SectionGenerationError,
    SectionSnapshot,
    await_with_cancel,
)


logger = logging.getLogger(__name__)


def _default_service_factory(session: Session) -> ScriptService:
    return ScriptService(ComicRepository(session))


class ScriptGenerationHandler:
    """编排 llm 通道上的脚本生成任务（批量与单页共用），严格使用短会话与租约校验。"""

    kind = JobKind.SCRIPT_GENERATION
    lane = JobLane.LLM

    def __init__(
        self,
        *,
        service_factory: Callable[[Session], ScriptService] | None = None,
    ) -> None:
        self._service_factory = service_factory or _default_service_factory

    def on_start(self, session: Session, job: BackgroundJob) -> None:
        service = self._service_factory(session)
        existing = service.repository.get_script_task(job.target_id)
        if existing is None or existing.status == ScriptGenerationTaskStatus.SUCCEEDED:
            return
        service.sync_task_status_from_job(
            job.target_id,
            status=ScriptGenerationTaskStatus.RUNNING,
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
            JobStatus.SUCCEEDED: ScriptGenerationTaskStatus.SUCCEEDED,
            JobStatus.FAILED: ScriptGenerationTaskStatus.FAILED,
            JobStatus.SUSPENDED: ScriptGenerationTaskStatus.SUSPENDED,
        }[status]
        service = self._service_factory(session)
        service.sync_task_status_from_job(
            job.target_id,
            status=task_status,
            error_code=error_code if status != JobStatus.SUCCEEDED else None,
            reset_reviewing_pages=True,
            reset_generating_sections=(status == JobStatus.FAILED),
            commit=False,
        )

    def reconcile_interrupted(self, session: Session, job: BackgroundJob) -> None:
        service = self._service_factory(session)
        service.reconcile_interrupted_generation(job.target_id, commit=False)

    async def run(self, ctx: JobContext) -> JobRunOutcome:
        task_id = int(ctx.params.get("task_id", ctx.target_id))
        llm_config_id = ctx.params.get("llm_config_id")
        section_max_concurrency = max(1, min(20, int(ctx.params.get("section_max_concurrency", 3))))
        user_requirement = str(ctx.params.get("user_requirement") or "")
        is_continue = bool(ctx.params.get("is_continue", False))

        project_id = ctx.project_id
        expected_total = 0
        passed_page_ids: set[int] = set()

        def _progress_fields() -> dict[str, Any]:
            return {
                "task_id": task_id,
                "project_id": project_id,
                "completed": len(passed_page_ids),
                "failed": 0,
                "total": expected_total,
            }

        def _result_summary() -> dict[str, Any]:
            return {
                "task_id": task_id,
                "project_id": project_id,
                "progress": {
                    "completed": len(passed_page_ids),
                    "failed": 0,
                    "total": expected_total,
                },
            }

        try:
            context = await ctx.db(
                lambda session: self._service_factory(session).load_generation_context(
                    task_id,
                    llm_config_id=llm_config_id,
                    params=ctx.params,
                )
            )
            project_id = int(context["project_id"])
            outline_version_id = int(context["outline_version_id"])
            outline_content = str(context["outline_content"])
            outline_characters = list(context["outline_characters"])
            scene_catalog = list(context["scene_catalog"])
            mode = context["mode"]
            total_pages = int(context["total_pages"])
            target_page_no = context["target_page_no"]
            expected_total = 1 if mode == ScriptGenerationMode.SINGLE else total_pages
            passed_page_ids = set(context["passed_page_ids"])
            persisted_section_payloads = list(context["persisted_sections"])
            rules_snapshot = context["rules_snapshot"]
            llm_config = context["llm_config"]
            jev_config = context["jev_config"]
            output_language = context["output_language"]

            if context["status"] == ScriptGenerationTaskStatus.SUCCEEDED:
                return JobRunOutcome(status=JobStatus.SUCCEEDED, result=_result_summary())

            ctx.raise_if_cancelled()

            await ctx.progress(
                {
                    **_progress_fields(),
                    "kind": "phase",
                    "code": "script.continue.started" if is_continue else "script.planning.started",
                }
            )

            # 无已落库分段时，在内存完成规划校验并单事务原子落库，绝不留下半截分段。
            if not persisted_section_payloads:
                normalized_sections = await self._run_planning(
                    ctx=ctx,
                    mode=mode,
                    total_pages=total_pages,
                    target_page_no=target_page_no,
                    outline_content=outline_content,
                    outline_characters=outline_characters,
                    scene_catalog=scene_catalog,
                    user_requirement=user_requirement,
                    llm_config=llm_config,
                    output_language=output_language,
                    progress_fields=_progress_fields,
                )
                if normalized_sections is None:
                    return JobRunOutcome(status=JobStatus.SUSPENDED, result=_result_summary())

                ctx.raise_if_cancelled()
                persisted_section_payloads = await self._persist_section_plan(
                    ctx=ctx,
                    task_id=task_id,
                    outline_version_id=outline_version_id,
                    normalized_sections=normalized_sections,
                )

            ctx.raise_if_cancelled()
            drafts_payload = await ctx.db_if_lease_active(
                lambda session: self._service_factory(session)
                ._ensure_task_visual_settings_drafts(task_id)
                .event_payload()
            )
            await ctx.progress(
                {
                    **_progress_fields(),
                    "kind": "section_plan",
                    "sections": persisted_section_payloads,
                }
            )
            section_payloads_by_id: dict[int, dict[str, Any]] = {}
            for section_payload in persisted_section_payloads:
                section_payloads_by_id[int(section_payload["id"])] = section_payload
                await ctx.progress(
                    {
                        **_progress_fields(),
                        "kind": "section",
                        "section": section_payload,
                    }
                )
            await ctx.progress(
                {
                    **_progress_fields(),
                    "kind": "phase",
                    "code": "script.visual_settings.drafts_ready",
                    **drafts_payload,
                }
            )
            await ctx.progress(
                {
                    **_progress_fields(),
                    "kind": "phase",
                    "code": "script.planning.locked",
                }
            )

            ctx.raise_if_cancelled()
            works, prep_events, passed_page_ids = await self._prepare_section_works(
                ctx=ctx,
                task_id=task_id,
                outline_version_id=outline_version_id,
            )
            for prep_event in prep_events:
                if prep_event["kind"] == "section":
                    section_payloads_by_id[int(prep_event["section"]["id"])] = prep_event["section"]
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
                        script_service_module.PageScriptWriterAgent(
                            llm_config=llm_config,
                            rules_snapshot=rules_snapshot,
                            output_language=output_language,
                        ),
                        script_service_module.ScriptSupervisorAgent(
                            llm_config=llm_config if rules_snapshot.enabled else None,
                            jev_config=jev_config,
                            rules_snapshot=rules_snapshot,
                            decision_slots=slots.decision,
                            llm_slots=slots.llm,
                            output_language=output_language,
                        ),
                    )
                    for _ in works
                ]

            agents = await asyncio.to_thread(_build_agents)
            ctx.raise_if_cancelled()

            event_queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
            workers = [
                asyncio.create_task(
                    ScriptService.run_section_generation_worker(
                        worker_no=worker_no,
                        work=work,
                        event_queue=event_queue,
                        cancel_token=ctx.cancel_token,
                        outline=outline_content,
                        total_pages=total_pages,
                        outline_characters=outline_characters,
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
                        return JobRunOutcome(status=JobStatus.SUSPENDED, result=_result_summary())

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
                        return JobRunOutcome(status=JobStatus.SUSPENDED, result=_result_summary())

                    message = get_task.result()
                    get_task = None
                    message_type = message.get("type")

                    if message_type == "worker_done":
                        completed_workers += 1
                        continue

                    if message_type == "suspended":
                        return JobRunOutcome(status=JobStatus.SUSPENDED, result=_result_summary())

                    if message_type == "worker_error":
                        exc = message["error"]
                        if isinstance(exc, JobCancelledError) or ctx.is_cancelled:
                            return JobRunOutcome(status=JobStatus.SUSPENDED, result=_result_summary())
                        failed_section = message.get("section")
                        if isinstance(failed_section, SectionSnapshot):
                            failed_page_nos = (
                                list(message.get("target_page_nos") or [])
                                if isinstance(exc, SectionGenerationError)
                                else None
                            )
                            section_payload, failed_page_payloads = await self._mark_section_failed(
                                ctx=ctx,
                                project_id=project_id,
                                section_id=failed_section.id,
                                error_message=str(exc),
                                failed_page_nos=failed_page_nos,
                            )
                            section_payloads_by_id[failed_section.id] = section_payload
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
                                    "section": section_payload,
                                }
                            )
                        error = (
                            AppError(
                                code=exc.code,
                                status_code=422,
                                debug_message=str(exc),
                            )
                            if isinstance(exc, SectionGenerationError)
                            else app_error_from_exception(exc)
                        )
                        logger.warning(
                            "Script generation worker failed job_id=%s task_id=%s code=%s: %s",
                            ctx.job_id,
                            task_id,
                            error.code,
                            exc,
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
                            project_id=project_id,
                            task_id=task_id,
                            section_id=section.id,
                            outline_version_id=outline_version_id,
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
                                "action": "updated" if message.get("is_revision") else "created",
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
                            section_id=section.id,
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
                            task_id=task_id,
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
                            saved_by_no[page_no] for page_no in sorted(saved_by_no)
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
        except Exception as exc:  # noqa: BLE001 - 统一转换为稳定 error_code 落库
            logger.exception(
                "Script generation job failed job_id=%s task_id=%s",
                ctx.job_id,
                task_id,
            )
            error = app_error_from_exception(exc)
            return JobRunOutcome(
                status=JobStatus.FAILED,
                error_code=error.code,
                error_params=dict(error.params),
                result=_result_summary(),
            )

    async def _run_planning(
        self,
        *,
        ctx: JobContext,
        mode: ScriptGenerationMode,
        total_pages: int,
        target_page_no: int | None,
        outline_content: str,
        outline_characters: list[dict],
        scene_catalog: list[dict],
        user_requirement: str,
        llm_config: Any,
        output_language: Any,
        progress_fields: Callable[[], dict[str, Any]],
    ) -> list[dict] | None:
        planning_agent = await asyncio.to_thread(
            script_service_module.ScriptPlanningAgent,
            llm_config=llm_config,
            output_language=output_language,
        )
        planning_feedback = ""
        for attempt in range(1, 4):
            if ctx.is_cancelled:
                return None
            if attempt > 1:
                await ctx.progress(
                    {
                        **progress_fields(),
                        "kind": "phase",
                        "code": "script.planning.retry",
                        "attempt": attempt,
                    }
                )
            plan_kwargs: dict[str, Any] = {
                "outline": outline_content,
                "total_pages": total_pages,
                "outline_characters": outline_characters,
                "user_requirement": user_requirement,
                "feedback": planning_feedback,
                "scene_catalog": scene_catalog,
            }
            if mode == ScriptGenerationMode.SINGLE:
                plan_kwargs["target_page_no"] = target_page_no
            cancelled, raw_sections = await await_with_cancel(
                ctx.cancel_token,
                planning_agent.generate_section_plan(**plan_kwargs),
            )
            if cancelled:
                return None
            try:
                if mode == ScriptGenerationMode.SINGLE:
                    normalized_sections = ScriptService._normalize_single_page_section_plan(
                        sections=raw_sections,
                        page_no=int(target_page_no or 0),
                    )
                else:
                    normalized_sections = ScriptService._normalize_section_plan(
                        sections=raw_sections,
                        total_pages=total_pages,
                    )
                ScriptService.validate_neutral_scene_plan_with_catalog(
                    normalized_sections,
                    scene_catalog=scene_catalog,
                    require_page_plan=True,
                )
                return normalized_sections
            except ValueError as exc:
                planning_feedback = str(exc)
                if attempt >= 3:
                    raise ValueError(f"分段计划连续 3 次校验失败：{planning_feedback}") from exc
        raise ValueError("分段计划生成失败。")

    async def _persist_section_plan(
        self,
        *,
        ctx: JobContext,
        task_id: int,
        outline_version_id: int,
        normalized_sections: list[dict],
    ) -> list[dict[str, Any]]:
        def _write(session: Session) -> list[dict[str, Any]]:
            service = self._service_factory(session)
            payloads = service.persist_section_plan_payloads(
                task_id=task_id,
                outline_version_id=outline_version_id,
                normalized_sections=normalized_sections,
                commit=False,
            )
            if not JobRepository(session).has_active_lease(
                ctx.job_id,
                ctx.run_token,
                for_update=True,
            ):
                raise JobCancelledError(f"Job {ctx.job_id} lost its active lease")
            session.commit()
            return payloads

        return await ctx.db_if_lease_active(_write)

    async def _prepare_section_works(
        self,
        *,
        ctx: JobContext,
        task_id: int,
        outline_version_id: int,
    ):
        def _write(session: Session):
            service = self._service_factory(session)
            result = service.prepare_section_generation_works(
                task_id,
                outline_version_id=outline_version_id,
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

    async def _persist_generated_page(
        self,
        *,
        ctx: JobContext,
        project_id: int,
        task_id: int,
        section_id: int,
        outline_version_id: int,
        page_payload: dict[str, Any],
    ) -> dict[str, Any]:
        def _write(session: Session) -> dict[str, Any]:
            service = self._service_factory(session)
            saved = service.persist_generated_page(
                project_id=project_id,
                task_id=task_id,
                section_id=section_id,
                outline_version_id=outline_version_id,
                page_payload=page_payload,
                script_review_status=PageScriptReviewStatus.REVIEWING,
                commit=False,
            )
            if not JobRepository(session).has_active_lease(
                ctx.job_id,
                ctx.run_token,
                for_update=True,
            ):
                raise JobCancelledError(f"Job {ctx.job_id} lost its active lease")
            session.commit()
            return saved

        return await ctx.db_if_lease_active(_write)

    async def _mark_pages_reviewing(
        self,
        *,
        ctx: JobContext,
        section_id: int,
        page_nos: list[int],
    ) -> list[dict[str, Any]]:
        def _write(session: Session) -> list[dict[str, Any]]:
            service = self._service_factory(session)
            updated = service.mark_pages_reviewing_in_section(
                section_id=section_id,
                page_nos=page_nos,
                commit=False,
            )
            if not JobRepository(session).has_active_lease(
                ctx.job_id,
                ctx.run_token,
                for_update=True,
            ):
                raise JobCancelledError(f"Job {ctx.job_id} lost its active lease")
            session.commit()
            return updated

        return await ctx.db_if_lease_active(_write)

    async def _persist_page_review(
        self,
        *,
        ctx: JobContext,
        section_id: int,
        review: dict[str, Any],
        rules_snapshot: Any | None = None,
    ) -> dict[str, Any]:
        def _write(session: Session) -> dict[str, Any]:
            service = self._service_factory(session)
            updated = service.persist_page_review_outcome(
                section_id=section_id,
                review=review,
                rules_snapshot=rules_snapshot,
                commit=False,
            )
            if not JobRepository(session).has_active_lease(
                ctx.job_id,
                ctx.run_token,
                for_update=True,
            ):
                raise JobCancelledError(f"Job {ctx.job_id} lost its active lease")
            session.commit()
            return updated

        return await ctx.db_if_lease_active(_write)

    async def _complete_section(
        self,
        *,
        ctx: JobContext,
        task_id: int,
        section_id: int,
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        def _write(session: Session) -> tuple[dict[str, Any], list[dict[str, Any]]]:
            service = self._service_factory(session)
            result = service.complete_section_after_review(
                task_id=task_id,
                section_id=section_id,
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

    async def _mark_section_failed(
        self,
        *,
        ctx: JobContext,
        project_id: int,
        section_id: int,
        error_message: str,
        failed_page_nos: list[int] | None,
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        def _write(session: Session) -> tuple[dict[str, Any], list[dict[str, Any]]]:
            service = self._service_factory(session)
            result = service.mark_section_failed(
                project_id=project_id,
                section_id=section_id,
                error_message=error_message,
                failed_page_nos=failed_page_nos,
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
