import asyncio
from uuid import uuid4

import pytest

from backend.i18n.errors import AppError
from backend.models.comic import (
    ComicPage,
    ComicProject,
    ConversationSession,
    OutlineVersion,
    ScriptCharacter,
    ScriptGenerationTask,
    ScriptScene,
    ScriptSection,
)
from backend.models.enums import (
    JobStatus,
    OutlineVersionStatus,
    PageScriptReviewStatus,
    ScriptGenerationMode,
    ScriptGenerationTaskStatus,
    ScriptSectionStatus,
)
from backend.repositories.comic_repository import ComicRepository
from backend.services.script_service import ScriptService, await_with_cancel
from backend.tests.job_test_helpers import run_script_review_job


def _seed_review_task(
    session,
    *,
    page_specs: list[tuple[int, PageScriptReviewStatus, str, list[str]]],
    characters: list[tuple[str, str]] | None = None,
):
    """在独立 SQLite 会话中构造已完成的脚本任务与页面，用于真实复审 Job 回归。"""

    project = ComicProject(title="复审测试项目")
    session.add(project)
    session.flush()
    outline_session = ConversationSession(
        project_id=project.id,
        thread_id=f"review-thread-{project.id}-{uuid4().hex[:8]}",
    )
    session.add(outline_session)
    session.flush()
    outline = OutlineVersion(
        session_id=outline_session.id,
        project_id=project.id,
        version_no=1,
        content="合成测试大纲",
        status=OutlineVersionStatus.ACTIVE,
    )
    session.add(outline)
    session.flush()

    page_nos = [spec[0] for spec in page_specs]
    task = ScriptGenerationTask(
        project_id=project.id,
        outline_version_id=outline.id,
        mode=ScriptGenerationMode.BATCH,
        status=ScriptGenerationTaskStatus.SUCCEEDED,
        total_pages=max(page_nos),
        section_plan=[
            {
                "section_no": 1,
                "page_start": min(page_nos),
                "page_end": max(page_nos),
                "title": "合成分段",
                "description": "合成分段剧情",
                "scenes": [{"scene_key": "room", "name": "房间", "environment_details": "固定书桌"}],
                "characters": [],
                "page_plan": [
                    {"page_no": pno, "scene_key": "room", "beat": f"第 {pno} 页剧情"}
                    for pno in page_nos
                ],
            }
        ],
    )
    session.add(task)
    session.flush()

    section = ScriptSection(
        task_id=task.id,
        section_no=1,
        page_start=min(page_nos),
        page_end=max(page_nos),
        title="合成分段",
        description="合成分段剧情",
        status=ScriptSectionStatus.COMPLETED,
    )
    session.add(section)
    session.flush()

    scene = ScriptScene(
        task_id=task.id,
        scene_key="room",
        name="房间",
        environment_details="固定书桌",
    )
    session.add(scene)
    session.flush()

    char_map: dict[str, ScriptCharacter] = {}
    for key, name in (characters or [("hero", "主角")]):
        char = ScriptCharacter(
            section_id=section.id,
            character_key=key,
            name=name,
            section_role="出场角色",
        )
        session.add(char)
        session.flush()
        char_map[key] = char

    pages: list[ComicPage] = []
    for page_no, review_status, chars_text, char_keys in page_specs:
        page = ComicPage(
            project_id=project.id,
            section_id=section.id,
            scene_id=scene.id,
            page_no=page_no,
            summary=f"page {page_no} summary",
            characters=chars_text,
            clothing="日常装",
            scene="房间",
            composition="中景",
            character_action="站立",
            dialogue="无",
            scene_conditions={
                "time_of_day": "day",
                "weather": "clear",
                "lighting": "daylight",
                "atmosphere": "quiet",
            },
            script_review_status=review_status,
        )
        page.visual_characters = [char_map[key] for key in char_keys]
        session.add(page)
        session.flush()
        pages.append(page)

    session.commit()
    return task, pages


@pytest.mark.asyncio
async def test_cancelling_parent_worker_closes_pending_agent_call():
    """取消外层 worker 或触发 cancel_token 时必须立即中止在途 Agent 调用。"""

    entered, cancelled = asyncio.Event(), asyncio.Event()

    async def call():
        entered.set()
        try:
            await asyncio.Future()
        finally:
            cancelled.set()

    worker = asyncio.create_task(await_with_cancel(asyncio.Event(), call()))
    await entered.wait()
    worker.cancel()
    with pytest.raises(asyncio.CancelledError):
        await worker
    assert cancelled.is_set()

    # cancel_token 置位时应立即取消底层协程并返回 cancelled=True。
    entered2, cancelled2 = asyncio.Event(), asyncio.Event()
    token = asyncio.Event()

    async def call2():
        entered2.set()
        try:
            await asyncio.Future()
        finally:
            cancelled2.set()

    worker2 = asyncio.create_task(await_with_cancel(token, call2()))
    await entered2.wait()
    token.set()
    is_cancelled, result = await asyncio.wait_for(worker2, 5)
    assert is_cancelled is True
    assert result is None
    assert cancelled2.is_set()


@pytest.mark.asyncio
async def test_review_existing_pages_updates_each_result_without_rewriting(
    db_session, monkeypatch
) -> None:
    task, pages = _seed_review_task(
        db_session,
        page_specs=[
            (41, PageScriptReviewStatus.UNREVIEWED, "主角", ["hero"]),
            (42, PageScriptReviewStatus.FAILED, "主角", ["hero"]),
            (43, PageScriptReviewStatus.PASSED, "主角", ["hero"]),
        ],
    )
    repository = ComicRepository(db_session)
    service = ScriptService(repository)

    class Supervisor:
        async def review_section_pages(self, **kwargs):
            assert [item["page_no"] for item in kwargs["pages"]] == [41, 42]
            return {
                "passed": False,
                "reviews": [
                    {"page_no": 41, "passed": True, "summary": "ok"},
                    {
                        "page_no": 42,
                        "passed": False,
                        "summary": "conflict",
                        "revision_suggestions": ["keep the watch attached"],
                    },
                ],
            }

    monkeypatch.setattr(
        "backend.services.script_service.ScriptSupervisorAgent", lambda **kwargs: Supervisor()
    )

    _task, job = service.submit_review_script_pages(task_id=task.id)
    final_job, events = await run_script_review_job(db_session, job.id)

    refreshed = {page.page_no: page for page in repository.list_script_task_pages(task.id)}
    assert final_job.status == JobStatus.SUCCEEDED
    assert refreshed[41].script_review_status == PageScriptReviewStatus.PASSED
    assert refreshed[42].script_review_status == PageScriptReviewStatus.FAILED
    assert "keep the watch attached" in (refreshed[42].script_review_error or "")
    assert refreshed[43].script_review_status == PageScriptReviewStatus.PASSED
    assert refreshed[41].summary == "page 41 summary"
    assert refreshed[42].summary == "page 42 summary"

    final_status = [e for e in events if e.type == "status"][-1]
    assert final_status.data["result"]["task_id"] == task.id
    assert final_status.data["result"]["total"] == 2
    assert final_status.data["result"]["passed"] == 1
    assert final_status.data["result"]["failed"] == 1
    assert final_status.data["result"]["failed_page_nos"] == [42]


@pytest.mark.asyncio
async def test_existing_page_missing_visible_binding_cannot_pass_supervisor(
    db_session, monkeypatch
) -> None:
    task, pages = _seed_review_task(
        db_session,
        page_specs=[
            (1, PageScriptReviewStatus.UNREVIEWED, "林澄走进门；陈砚从书架前转身。", ["lin_cheng"]),
        ],
        characters=[("lin_cheng", "林澄"), ("chen_yan", "陈砚")],
    )
    repository = ComicRepository(db_session)
    service = ScriptService(repository)

    class Supervisor:
        async def review_section_pages(self, **_kwargs):
            return {"reviews": [{"page_no": 1, "passed": True, "summary": "ok"}]}

    monkeypatch.setattr(
        "backend.services.script_service.ScriptSupervisorAgent", lambda **kwargs: Supervisor()
    )

    _task, job = service.submit_review_script_pages(task_id=task.id)
    final_job, events = await run_script_review_job(db_session, job.id)

    refreshed = repository.get_page(pages[0].id)
    assert final_job.status == JobStatus.SUCCEEDED
    assert refreshed is not None
    assert refreshed.script_review_status == PageScriptReviewStatus.FAILED
    assert "chen_yan" in (refreshed.script_review_error or "")
    final_status = [e for e in events if e.type == "status"][-1]
    assert final_status.data["result"]["failed_page_nos"] == [1]
    assert final_status.data["result"]["passed"] == 0


@pytest.mark.asyncio
async def test_review_existing_pages_failure_does_not_leave_reviewing(
    db_session, monkeypatch
) -> None:
    task, pages = _seed_review_task(
        db_session,
        page_specs=[(41, PageScriptReviewStatus.UNREVIEWED, "主角", ["hero"])],
    )
    repository = ComicRepository(db_session)
    service = ScriptService(repository)

    class Supervisor:
        async def review_section_pages(self, **_kwargs):
            raise RuntimeError("provider failed")

    monkeypatch.setattr(
        "backend.services.script_service.ScriptSupervisorAgent", lambda **kwargs: Supervisor()
    )

    _task, job = service.submit_review_script_pages(task_id=task.id)
    final_job, _events = await run_script_review_job(db_session, job.id)

    refreshed_page = repository.get_page(pages[0].id)
    refreshed_task = repository.get_script_task(task.id)
    assert final_job.status == JobStatus.FAILED
    assert refreshed_page is not None
    assert refreshed_page.script_review_status == PageScriptReviewStatus.UNREVIEWED
    assert refreshed_page.script_review_error is None
    assert refreshed_task is not None
    assert refreshed_task.status == ScriptGenerationTaskStatus.SUCCEEDED


def test_review_existing_pages_rejects_when_every_page_passed(db_session) -> None:
    task, _pages = _seed_review_task(
        db_session,
        page_specs=[(41, PageScriptReviewStatus.PASSED, "主角", ["hero"])],
    )
    service = ScriptService(ComicRepository(db_session))

    with pytest.raises(AppError) as exc_info:
        service.submit_review_script_pages(task_id=task.id)

    assert exc_info.value.code == "script.pages_review_not_needed"
    assert exc_info.value.status_code == 409


def test_review_existing_pages_rejects_invalid_page_numbers_before_agent(db_session) -> None:
    task, _pages = _seed_review_task(
        db_session,
        page_specs=[(41, PageScriptReviewStatus.UNREVIEWED, "主角", ["hero"])],
    )
    service = ScriptService(ComicRepository(db_session))

    with pytest.raises(AppError) as exc_info:
        service.submit_review_script_pages(task_id=task.id, page_nos=[])

    assert exc_info.value.code == "common.validation_error"
    assert exc_info.value.status_code == 422
