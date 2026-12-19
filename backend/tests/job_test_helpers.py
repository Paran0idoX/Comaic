"""测试用后台 Job 执行辅助：复用真实 JobRepository 与 Handler，在独立短会话中执行已提交的 Job。"""

from __future__ import annotations

import asyncio
from typing import Any

from sqlalchemy.orm import Session, sessionmaker

from backend.i18n.errors import app_error_from_exception
from backend.jobs.context import JobCancelledError, JobContext
from backend.jobs.handlers.character_extraction import CharacterExtractionHandler
from backend.jobs.handlers.image_generation import ImageGenerationHandler
from backend.jobs.handlers.image_spec_compile import ImageSpecCompileHandler
from backend.jobs.handlers.script_planning import ScriptPlanningHandler
from backend.jobs.handlers.script_review import ScriptReviewHandler
from backend.jobs.handlers.script_writing import ScriptWritingHandler
from backend.jobs.models import BackgroundJob, JobEvent
from backend.jobs.notifier import InMemoryEventNotifier
from backend.jobs.registry import JobHandler, JobRunOutcome
from backend.jobs.repository import JobRepository
from backend.models.enums import JobStatus
from backend.repositories.comic_repository import ComicRepository
from backend.services.image_generation_service import ImageGenerationService
from backend.storage import ObjectStore, get_object_store


def make_image_generation_handler(comfy_client: Any) -> ImageGenerationHandler:
    """构造绑定测试用模拟 ComfyUIClient 的 ImageGenerationHandler。"""

    return ImageGenerationHandler(
        service_factory=lambda session, store=None: ImageGenerationService(
            ComicRepository(session),
            comfy_client=comfy_client,
            store=store,
        )
    )


async def run_submitted_job(
    session: Session,
    job_id: int,
    handler: JobHandler,
    *,
    store: ObjectStore | None = None,
    cancel_token: asyncio.Event | None = None,
) -> tuple[BackgroundJob, list[JobEvent]]:
    """按真实 LaneRunner 状态机认领并执行指定 Job，返回终态 Job 与完整持久化事件流。"""

    factory = sessionmaker(bind=session.get_bind(), future=True)
    notifier = InMemoryEventNotifier()
    token = cancel_token or asyncio.Event()
    resolved_store = store or get_object_store()

    with factory() as claim_session:
        repo = JobRepository(claim_session)
        job = repo.get_job(job_id)
        assert job is not None
        claimed = repo.claim_next(
            job.lane,
            owner_id="test-runner",
            lease_seconds=30.0,
        )
        assert claimed is not None and claimed.id == job_id
        run_token = str(claimed.run_token or "")
        snapshot = {
            "id": claimed.id,
            "kind": claimed.kind,
            "lane": claimed.lane,
            "project_id": claimed.project_id,
            "target_type": claimed.target_type,
            "target_id": claimed.target_id,
            "params": dict(claimed.params or {}),
            "run_token": run_token,
            "attempt": claimed.attempt,
        }
        handler.on_start(claim_session, claimed)
        repo.append_event(
            claimed.id,
            event_type="status",
            data={"status": JobStatus.RUNNING.value, "attempt": claimed.attempt},
            commit=False,
            expected_run_token=run_token,
        )
        claim_session.commit()

    ctx = JobContext(
        job_id=snapshot["id"],
        kind=snapshot["kind"],
        lane=snapshot["lane"],
        project_id=snapshot["project_id"],
        target_type=snapshot["target_type"],
        target_id=snapshot["target_id"],
        params=snapshot["params"],
        run_token=run_token,
        cancel_token=token,
        session_factory=factory,
        notifier=notifier,
        store=resolved_store,
    )

    outcome: JobRunOutcome
    try:
        raw_outcome = await handler.run(ctx)
        if raw_outcome is None:
            outcome = JobRunOutcome(
                status=JobStatus.SUSPENDED if token.is_set() else JobStatus.SUCCEEDED
            )
        else:
            outcome = raw_outcome
    except JobCancelledError:
        outcome = JobRunOutcome(status=JobStatus.SUSPENDED)
    except Exception as exc:  # noqa: BLE001 - 与 LaneRunner 终态兜底保持一致
        error = app_error_from_exception(exc)
        outcome = JobRunOutcome(
            status=JobStatus.FAILED,
            error_code=error.code,
            error_params=dict(error.params),
        )

    with factory() as finish_session:
        repo = JobRepository(finish_session)
        updated = repo.finish_job(
            job_id,
            run_token=run_token,
            status=outcome.status,
            error_code=outcome.error_code,
            error_params=outcome.error_params,
            commit=False,
        )
        if updated:
            finished_job = repo.get_job(job_id)
            assert finished_job is not None
            handler.on_finish(
                finish_session,
                finished_job,
                outcome.status,
                error_code=outcome.error_code,
                error_params=outcome.error_params,
            )
            if outcome.status == JobStatus.FAILED and outcome.error_code:
                repo.append_event(
                    job_id,
                    event_type="error",
                    data={
                        "error_code": outcome.error_code,
                        "error_params": dict(outcome.error_params or {}),
                    },
                    commit=False,
                )
            status_payload: dict[str, Any] = {
                "status": outcome.status.value,
                "error_code": outcome.error_code,
                "error_params": dict(outcome.error_params or {}),
            }
            if outcome.result:
                status_payload["result"] = dict(outcome.result)
            repo.append_event(
                job_id,
                event_type="status",
                data=status_payload,
                commit=False,
            )
            finish_session.commit()

    session.expire_all()
    repo = JobRepository(session)
    final_job = repo.get_job(job_id)
    assert final_job is not None
    events = repo.list_events(job_id, after_seq=0, limit=500)
    return final_job, events


async def compile_specs_via_job(
    service: Any,
    **kwargs: Any,
) -> tuple[Any, BackgroundJob, list[JobEvent]]:
    """通过 submit_compile_task + ImageSpecCompileHandler 执行完整编译。"""

    compilation, job = service.submit_compile_task(**kwargs)
    final_job, events = await run_submitted_job(
        service.repository.session,
        job.id,
        ImageSpecCompileHandler(),
    )
    service.repository.session.expire_all()
    refreshed = service.repository.get_image_spec_compilation(compilation.id)
    return refreshed, final_job, events


async def run_character_extraction_job(
    session: Session,
    job_id: int,
    *,
    cancel_token: asyncio.Event | None = None,
) -> tuple[BackgroundJob, list[JobEvent]]:
    """通过真实 CharacterExtractionHandler 执行已提交的角色提取 Job。"""

    return await run_submitted_job(
        session,
        job_id,
        CharacterExtractionHandler(),
        cancel_token=cancel_token,
    )


async def run_script_planning_job(
    session: Session,
    job_id: int,
    *,
    cancel_token: asyncio.Event | None = None,
) -> tuple[BackgroundJob, list[JobEvent]]:
    """通过真实 ScriptPlanningHandler 执行已提交的分段规划 Job。"""

    return await run_submitted_job(
        session,
        job_id,
        ScriptPlanningHandler(),
        cancel_token=cancel_token,
    )


async def run_script_writing_job(
    session: Session,
    job_id: int,
    *,
    cancel_token: asyncio.Event | None = None,
) -> tuple[BackgroundJob, list[JobEvent]]:
    """通过真实 ScriptWritingHandler 执行已提交的页面脚本写作 Job。"""

    return await run_submitted_job(
        session,
        job_id,
        ScriptWritingHandler(),
        cancel_token=cancel_token,
    )


async def run_script_review_job(
    session: Session,
    job_id: int,
    *,
    cancel_token: asyncio.Event | None = None,
) -> tuple[BackgroundJob, list[JobEvent]]:
    """通过真实 ScriptReviewHandler 执行已提交的脚本复审 Job。"""

    return await run_submitted_job(
        session,
        job_id,
        ScriptReviewHandler(),
        cancel_token=cancel_token,
    )


def preview_generation(service, preset_id, *, script_id=None, page_id=None, page_ids=None):
    """测试与客户端一样先读取目标页面修订，保留无效 ID 以验证拒绝路径。"""
    from backend.api.image_generation import page_to_response
    repo = service.repository
    tool = repo.get_image_generation_tool_preset(preset_id)
    if page_id is not None:
        ids = [page_id]
    elif page_ids is not None:
        ids = page_ids
    else:
        ids = [page.id for page in repo.list_script_pages(script_id)]
    expected = {}
    for identity in ids:
        page = repo.get_page(identity)
        expected[identity] = (
            page_to_response(page, repo, prompt_type=tool.prompt_type).scope_revision
            if page and tool else "unavailable"
        )
    return {"expected_scope": expected, **({"page_ids": ids} if page_id is None else {})}


def review_preview(service, script_id, numbers=None):
    """按当前可复审清单回传 ID 与规划修订。"""
    return {
        p.page_no: (p.id, p.plan_version)
        for p in service.repository.list_script_pages(script_id)
        if (p.page_no in numbers if numbers is not None else
            (p.visual_description or "").strip() and p.script_review_status.value != "passed")
    }


def isolated_resource_router(app):
    """仅供单路由的资源单测使用。版本依赖本身由完整应用及绘制版集成测试覆盖。"""
    from backend.api.drawings import require_drawing

    app.dependency_overrides[require_drawing] = lambda: None


def generation_input(client, script_id, preset_id, page_id=None):
    """集成测试必须先取真实页面修订，再按同一范围提交。"""
    resp = client.get(f"/api/image-generation/scripts/{script_id}/pages")
    assert resp.status_code == 200, resp.text
    revisions = {p["page_id"]: p["scope_revision"] for p in resp.json()["items"]
                 if page_id is None or p["page_id"] == page_id}
    assert revisions
    return {"tool_preset_id": preset_id, "candidates_per_page": 1, "expected_scope": revisions,
            **({"page_ids": list(revisions)} if page_id is None else {})}
