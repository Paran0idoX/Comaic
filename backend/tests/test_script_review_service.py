import asyncio
from uuid import uuid4

import pytest

from backend.tests.job_test_helpers import review_preview
from backend.i18n.errors import AppError
from backend.models.comic import (
    ComicPage,
    ComicProject,
    ComicScript,
    ConversationSession,
    LLMConfig,
    OutlineVersion,
    ProjectCharacter,
    ProjectScene,
    ScriptSection,
    ScriptSectionCharacter,
)
from backend.models.enums import (
    ComicPageStatus,
    JobStatus,
    LLMProvider,
    OutlineVersionStatus,
    PageScriptReviewStatus,
    ScriptPlanStatus,
    ScriptSectionWritingStatus,
)
from backend.models.time import utc_now
from backend.repositories.comic_repository import ComicRepository
from backend.services.script_writing_service import ScriptWritingService, await_with_cancel
from backend.tests.job_test_helpers import run_script_review_job


def _ensure_active_llm(session) -> None:
    if session.query(LLMConfig).filter(LLMConfig.is_active.is_(True)).first() is None:
        session.add(
            LLMConfig(
                name="review-test-llm",
                provider=LLMProvider.OPENAI_COMPATIBLE,
                base_url="http://127.0.0.1:9999/v1",
                model_names=["mock-model"],
                default_model="mock-model",
                api_key="test-key",
                is_active=True,
            )
        )
        session.flush()


def _seed_review_task(
    session,
    *,
    page_specs: list[tuple[int, PageScriptReviewStatus, str, list[str]]],
    characters: list[tuple[str, str]] | None = None,
):
    """在独立 SQLite 会话中构造已完成的剧本与页面，用于真实复审 Job 回归。"""

    _ensure_active_llm(session)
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
        confirmed_at=utc_now(),
    )
    session.add(outline)
    session.flush()

    scene = ProjectScene(
        project_id=project.id,
        scene_key="room",
        name="房间",
        environment_details="固定书桌",
    )
    session.add(scene)
    session.flush()

    proj_chars: dict[str, ProjectCharacter] = {}
    for key, name in (characters or [("hero", "主角")]):
        proj_char = ProjectCharacter(
            project_id=project.id,
            character_key=key,
            name=name,
            role="出场角色",
            appearance="黑色短发",
        )
        session.add(proj_char)
        session.flush()
        proj_chars[key] = proj_char

    page_nos = [spec[0] for spec in page_specs]
    script = ComicScript(
        project_id=project.id,
        outline_version_id=outline.id,
        title="复审测试剧本",
        total_pages=max(page_nos),
        plan_status=ScriptPlanStatus.CONFIRMED,
        plan_confirmed_at=utc_now(),
    )
    session.add(script)
    session.flush()

    section = ScriptSection(
        script_id=script.id,
        section_no=1,
        page_start=min(page_nos),
        page_end=max(page_nos),
        title="合成分段",
        description="合成分段剧情",
        writing_status=ScriptSectionWritingStatus.COMPLETED,
    )
    section.scenes.append(scene)
    session.add(section)
    session.flush()

    char_map: dict[str, ScriptSectionCharacter] = {}
    for key, proj_char in proj_chars.items():
        char = ScriptSectionCharacter(
            section_id=section.id,
            character_id=proj_char.id,
            section_role="出场角色",
        )
        session.add(char)
        session.flush()
        char_map[key] = char

    pages: list[ComicPage] = []
    for page_no, review_status, chars_text, char_keys in page_specs:
        page = ComicPage(
            project_id=project.id,
            script_id=script.id,
            section_id=section.id,
            planned_scene_id=scene.id,
            scene_id=scene.id,
            page_no=page_no,
            plan_beat=f"第 {page_no} 页剧情",
            plan_version=1,
            script_plan_version=1,
            status=ComicPageStatus.SCRIPT_READY,
            visual_description=f"page {page_no} visual: {chars_text} 穿日常装站在房间中",
            composition="中景",
            temporary_state="",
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
    return script, pages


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
    script, pages = _seed_review_task(
        db_session,
        page_specs=[
            (41, PageScriptReviewStatus.UNREVIEWED, "主角", ["hero"]),
            (42, PageScriptReviewStatus.FAILED, "主角", ["hero"]),
            (43, PageScriptReviewStatus.PASSED, "主角", ["hero"]),
        ],
    )
    repository = ComicRepository(db_session)
    service = ScriptWritingService(repository)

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
        "backend.services.script_writing_service.ScriptSupervisorAgent",
        lambda **kwargs: Supervisor(),
    )

    _script, job = service.submit_review_job(expected_pages=review_preview(service, script.id), script_id=script.id)
    final_job, events = await run_script_review_job(db_session, job.id)

    refreshed = {page.page_no: page for page in repository.list_script_pages(script.id)}
    assert final_job.status == JobStatus.SUCCEEDED
    assert refreshed[41].script_review_status == PageScriptReviewStatus.PASSED
    assert refreshed[42].script_review_status == PageScriptReviewStatus.FAILED
    assert "keep the watch attached" in (refreshed[42].script_review_error or "")
    assert refreshed[43].script_review_status == PageScriptReviewStatus.PASSED
    assert refreshed[41].visual_description == "page 41 visual: 主角 穿日常装站在房间中"
    assert refreshed[42].visual_description == "page 42 visual: 主角 穿日常装站在房间中"

    final_status = [e for e in events if e.type == "status"][-1]
    assert final_status.data["result"]["script_id"] == script.id
    assert final_status.data["result"]["total"] == 2
    assert final_status.data["result"]["passed"] == 1
    assert final_status.data["result"]["failed"] == 1
    assert final_status.data["result"]["failed_page_nos"] == [42]


@pytest.mark.asyncio
async def test_existing_page_missing_scene_binding_cannot_pass_supervisor(
    db_session, monkeypatch
) -> None:
    """缺少合法场景绑定的页面在结构硬校验阶段即被拦下，不会跳过校验直接通过。"""

    script, pages = _seed_review_task(
        db_session,
        page_specs=[
            (1, PageScriptReviewStatus.UNREVIEWED, "林澄走进门", ["lin_cheng"]),
        ],
        characters=[("lin_cheng", "林澄"), ("chen_yan", "陈砚")],
    )
    pages[0].scene_id = None
    db_session.commit()

    repository = ComicRepository(db_session)
    service = ScriptWritingService(repository)
    supervisor_called = False

    class Supervisor:
        async def review_section_pages(self, **_kwargs):
            nonlocal supervisor_called
            supervisor_called = True
            return {"reviews": [{"page_no": 1, "passed": True, "summary": "ok"}]}

    monkeypatch.setattr(
        "backend.services.script_writing_service.ScriptSupervisorAgent",
        lambda **kwargs: Supervisor(),
    )

    _script, job = service.submit_review_job(expected_pages=review_preview(service, script.id), script_id=script.id)
    final_job, events = await run_script_review_job(db_session, job.id)

    refreshed = repository.get_page(pages[0].id)
    assert final_job.status == JobStatus.SUCCEEDED
    assert supervisor_called is False
    assert refreshed is not None
    assert refreshed.script_review_status == PageScriptReviewStatus.FAILED
    assert "scene_key" in (refreshed.script_review_error or "")
    final_status = [e for e in events if e.type == "status"][-1]
    assert final_status.data["result"]["failed_page_nos"] == [1]
    assert final_status.data["result"]["passed"] == 0


@pytest.mark.asyncio
async def test_review_existing_pages_failure_does_not_leave_reviewing(
    db_session, monkeypatch
) -> None:
    script, pages = _seed_review_task(
        db_session,
        page_specs=[(41, PageScriptReviewStatus.UNREVIEWED, "主角", ["hero"])],
    )
    section_id = pages[0].section_id
    repository = ComicRepository(db_session)
    service = ScriptWritingService(repository)

    class Supervisor:
        async def review_section_pages(self, **_kwargs):
            raise RuntimeError("provider failed")

    monkeypatch.setattr(
        "backend.services.script_writing_service.ScriptSupervisorAgent",
        lambda **kwargs: Supervisor(),
    )

    _script, job = service.submit_review_job(expected_pages=review_preview(service, script.id), script_id=script.id)
    final_job, _events = await run_script_review_job(db_session, job.id)

    refreshed_page = repository.get_page(pages[0].id)
    refreshed_section = repository.get_script_section(section_id)
    assert final_job.status == JobStatus.FAILED
    assert refreshed_page is not None
    assert refreshed_page.script_review_status == PageScriptReviewStatus.UNREVIEWED
    assert refreshed_page.script_review_error is None
    assert refreshed_section is not None
    assert refreshed_section.writing_status == ScriptSectionWritingStatus.COMPLETED


def test_review_existing_pages_rejects_when_every_page_passed(db_session) -> None:
    script, _pages = _seed_review_task(
        db_session,
        page_specs=[(41, PageScriptReviewStatus.PASSED, "主角", ["hero"])],
    )
    service = ScriptWritingService(ComicRepository(db_session))

    with pytest.raises(AppError) as exc_info:
        service.submit_review_job(expected_pages=review_preview(service, script.id), script_id=script.id)

    assert exc_info.value.code == "common.validation_error"
    assert exc_info.value.status_code == 422


def test_review_existing_pages_rejects_invalid_page_numbers_before_agent(db_session) -> None:
    script, _pages = _seed_review_task(
        db_session,
        page_specs=[(41, PageScriptReviewStatus.UNREVIEWED, "主角", ["hero"])],
    )
    service = ScriptWritingService(ComicRepository(db_session))

    with pytest.raises(AppError) as exc_info:
        service.submit_review_job(expected_pages=review_preview(service, script.id, []), script_id=script.id)

    assert exc_info.value.code == "common.validation_error"
    assert exc_info.value.status_code == 422


def test_review_rejects_changed_page_identity_before_start(db_session) -> None:
    script, pages = _seed_review_task(
        db_session, page_specs=[(1, PageScriptReviewStatus.UNREVIEWED, "主角", ["hero"])],
    )
    service = ScriptWritingService(ComicRepository(db_session))
    page = pages[0]
    for target in [(page.id + 1, page.plan_version), (page.id, page.plan_version + 1)]:
        with pytest.raises(AppError) as exc:
            service.submit_review_job(
                script_id=script.id, expected_pages={1: target},
            )
        assert exc.value.code == "script.review_pages_changed"
        assert exc.value.status_code == 409
