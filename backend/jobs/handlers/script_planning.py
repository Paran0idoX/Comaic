"""Step 1 分段规划后台 Job 编排器：仅负责 AI 规划与关系表原子落库，不直接写页面脚本。"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Callable

from sqlalchemy.orm import Session

from backend.api.serializers.scripts import (
    serialize_comic_script,
    serialize_script_section,
)
from backend.i18n.errors import app_error_from_exception
from backend.jobs.context import JobCancelledError, JobContext
from backend.jobs.models import BackgroundJob
from backend.jobs.registry import JobRunOutcome
from backend.jobs.repository import JobRepository
from backend.models.enums import JobKind, JobLane, JobStatus
from backend.repositories.comic_repository import ComicRepository
from backend.services.script_plan_service import ScriptPlanService
from backend.services.script_writing_service import await_with_cancel


logger = logging.getLogger(__name__)


def _default_service_factory(session: Session) -> ScriptPlanService:
    return ScriptPlanService(ComicRepository(session))


class ScriptPlanningHandler:
    """编排 llm 通道上的分段规划任务；落库后 plan_status=draft 等待人工审阅编辑与确认。"""

    kind = JobKind.SCRIPT_PLANNING
    lane = JobLane.LLM

    def __init__(
        self,
        *,
        service_factory: Callable[[Session], ScriptPlanService] | None = None,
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
        script_id = int(ctx.params.get("script_id", ctx.target_id))
        llm_config_id = ctx.params.get("llm_config_id")
        user_requirement = str(ctx.params.get("user_requirement") or "")
        project_id = ctx.project_id

        try:
            context = await ctx.db(
                lambda session: self._service_factory(session).load_planning_context(
                    script_id,
                    llm_config_id=llm_config_id,
                    params=ctx.params,
                )
            )
            project_id = int(context["project_id"])
            total_pages = int(context["total_pages"])
            outline_content = str(context["outline_content"])
            project_characters = list(context["project_characters"])
            scene_catalog = list(context["scene_catalog"])
            llm_config = context["llm_config"]
            output_language = context["output_language"]

            ctx.raise_if_cancelled()
            await ctx.progress(
                {
                    "script_id": script_id,
                    "project_id": project_id,
                    "kind": "phase",
                    "code": "script.planning.started",
                }
            )

            planning_agent = await asyncio.to_thread(
                ScriptPlanService.build_planning_agent,
                llm_config=llm_config,
                output_language=output_language,
            )

            planning_feedback = ""
            normalized_sections: list[dict[str, Any]] | None = None
            for attempt in range(1, 4):
                if ctx.is_cancelled:
                    return JobRunOutcome(status=JobStatus.SUSPENDED)
                if attempt > 1:
                    await ctx.progress(
                        {
                            "script_id": script_id,
                            "project_id": project_id,
                            "kind": "phase",
                            "code": "script.planning.retry",
                            "attempt": attempt,
                        }
                    )
                cancelled, raw_sections = await await_with_cancel(
                    ctx.cancel_token,
                    planning_agent.generate_section_plan(
                        outline=outline_content,
                        total_pages=total_pages,
                        outline_characters=project_characters,
                        user_requirement=user_requirement,
                        feedback=planning_feedback,
                        scene_catalog=scene_catalog,
                    ),
                )
                if cancelled:
                    return JobRunOutcome(status=JobStatus.SUSPENDED)
                try:
                    normalized_sections = ScriptPlanService.normalize_and_validate_ai_plan(
                        raw_sections=raw_sections,
                        total_pages=total_pages,
                        project_characters=project_characters,
                        scene_catalog=scene_catalog,
                    )
                    break
                except ValueError as exc:
                    planning_feedback = str(exc)
                    if attempt >= 3:
                        raise ValueError(
                            f"Section plan validation failed 3 times: {planning_feedback}"
                        ) from exc

            if normalized_sections is None:
                raise ValueError("Section plan generation failed.")

            ctx.raise_if_cancelled()

            def _persist(session: Session) -> dict[str, Any]:
                service = self._service_factory(session)
                saved_script, saved_sections = service.persist_ai_section_plan(
                    script_id=script_id,
                    normalized_sections=normalized_sections,
                    commit=False,
                )
                if not JobRepository(session).has_active_lease(
                    ctx.job_id, ctx.run_token, for_update=True
                ):
                    raise JobCancelledError(f"Job {ctx.job_id} lost its active lease")
                session.commit()
                refreshed_script = service.get_script(script_id)
                refreshed_sections = service.repository.list_script_sections(
                    script_id, include_pages=True
                )
                return {
                    "script": serialize_comic_script(refreshed_script),
                    "sections": [
                        serialize_script_section(sec, include_pages=True)
                        for sec in refreshed_sections
                    ],
                }

            persisted = await ctx.db_if_lease_active(_persist)
            await ctx.progress(
                {
                    "script_id": script_id,
                    "project_id": project_id,
                    "kind": "plan_ready",
                    "script": persisted["script"],
                    "sections": persisted["sections"],
                }
            )
            return JobRunOutcome(
                status=JobStatus.SUCCEEDED,
                result={
                    "script_id": script_id,
                    "project_id": project_id,
                    "section_count": len(persisted["sections"]),
                },
            )
        except JobCancelledError:
            return JobRunOutcome(status=JobStatus.SUSPENDED)
        except Exception as exc:  # noqa: BLE001
            logger.exception(
                "Script planning job failed job_id=%s script_id=%s",
                ctx.job_id,
                script_id,
            )
            error = app_error_from_exception(exc)
            return JobRunOutcome(
                status=JobStatus.FAILED,
                error_code=error.code,
                error_params=dict(error.params),
            )
