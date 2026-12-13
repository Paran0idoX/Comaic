"""大纲角色显式提取后台 Job 编排器：提取角色并落库为待审 Diff 草案，不直接覆写角色表。"""

from __future__ import annotations

import asyncio
from contextlib import suppress
from typing import Any, Callable

from sqlalchemy.orm import Session

from backend.api.serializers.outline import build_character_extraction_proposal_response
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


class CharacterExtractionHandler:
    """编排 llm 通道上的显式角色提取任务，结果写入待人工确认的 Diff 草案表。"""

    kind = JobKind.CHARACTER_EXTRACTION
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
        project_id = int(ctx.params.get("project_id", ctx.target_id))
        outline_version_id = ctx.params.get("outline_version_id")
        outline = str(ctx.params.get("outline", ""))
        llm_config_id = ctx.params.get("llm_config_id")
        output_language = coerce_resolved_output_language(ctx.params.get("output_language"))

        ctx.raise_if_cancelled()
        await ctx.progress(
            {
                "kind": "extracting_characters",
                "project_id": project_id,
                "outline_version_id": outline_version_id,
            }
        )

        try:
            inputs = await ctx.db(
                lambda session: self._service_factory(session).load_extraction_inputs(
                    project_id=project_id,
                    llm_config_id=llm_config_id,
                )
            )
        except Exception as exc:  # noqa: BLE001
            error = app_error_from_exception(exc)
            return JobRunOutcome(
                status=JobStatus.FAILED,
                error_code=error.code,
                error_params=dict(error.params),
            )

        ctx.raise_if_cancelled()

        try:
            extracted_characters = await _await_cancellable(
                OutlineService.extract_characters_from_outline(
                    outline=outline,
                    existing_characters=inputs["existing_characters"],
                    llm_config=inputs["llm_config"],
                    output_language=output_language,
                ),
                ctx.cancel_token,
                ctx.job_id,
            )
        except JobCancelledError:
            return JobRunOutcome(status=JobStatus.SUSPENDED)
        except Exception as exc:  # noqa: BLE001
            error = app_error_from_exception(exc)
            return JobRunOutcome(
                status=JobStatus.FAILED,
                error_code=error.code,
                error_params=dict(error.params),
            )

        ctx.raise_if_cancelled()

        def _persist(session: Session) -> dict[str, Any]:
            service = self._service_factory(session)
            proposal = service.save_extraction_proposal(
                project_id=project_id,
                outline_version_id=(
                    int(outline_version_id) if outline_version_id is not None else None
                ),
                job_id=ctx.job_id,
                extracted_characters=extracted_characters,
                commit=True,
            )
            current_characters = service.list_project_characters(project_id=project_id)
            return build_character_extraction_proposal_response(
                proposal, current_characters
            ).model_dump(mode="json")

        try:
            proposal_payload = await ctx.db_if_lease_active(_persist)
        except JobCancelledError:
            return JobRunOutcome(status=JobStatus.SUSPENDED)
        except Exception as exc:  # noqa: BLE001
            error = app_error_from_exception(exc)
            return JobRunOutcome(
                status=JobStatus.FAILED,
                error_code=error.code,
                error_params=dict(error.params),
            )

        await ctx.progress(
            {
                "kind": "extraction_ready",
                "project_id": project_id,
                "proposal": proposal_payload,
            }
        )
        return JobRunOutcome(
            status=JobStatus.SUCCEEDED,
            result={
                "project_id": project_id,
                "proposal_id": proposal_payload["id"],
                "proposal": proposal_payload,
            },
        )
