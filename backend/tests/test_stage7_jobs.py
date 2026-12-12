"""Stage 7 回归测试：脚本生成/复审后台 Job、人工编辑保护、原子分段计划、租约隔离与中断对账。"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from backend.api.jobs import router as jobs_router
from backend.api.schemas.script import ScriptPageResponse, ScriptSectionResponse
from backend.api.scripts import project_pages_router, router as scripts_router
from backend.i18n.errors import AppError
from backend.jobs.handlers.script_generation import ScriptGenerationHandler
from backend.jobs.handlers.script_review import ScriptReviewHandler
from backend.jobs.repository import JobRepository
from backend.jobs.runner import get_job_runtime
from backend.models.comic import (
    ComicPage,
    ComicProject,
    ConversationSession,
    LLMConfig,
    OutlineVersion,
    ScriptCharacter,
    ScriptGenerationTask,
    ScriptScene,
    ScriptSection,
)
from backend.models.enums import (
    JobKind,
    JobLane,
    JobStatus,
    JobTargetType,
    LLMProvider,
    OutlineVersionStatus,
    PageScriptReviewStatus,
    PageScriptSource,
    ScriptGenerationMode,
    ScriptGenerationTaskStatus,
    ScriptSectionStatus,
)
from backend.repositories.comic_repository import ComicRepository
from backend.services.script_service import ScriptService
from backend.tests.job_test_helpers import (
    run_script_generation_job,
    run_script_review_job,
)


def _seed_project_with_outline(session, *, title: str = "Stage7测试项目"):
    project = ComicProject(title=title)
    session.add(project)
    session.flush()
    outline_session = ConversationSession(
        project_id=project.id,
        thread_id=f"stage7-thread-{project.id}-{uuid4().hex[:8]}",
    )
    session.add(outline_session)
    session.flush()
    outline = OutlineVersion(
        session_id=outline_session.id,
        project_id=project.id,
        version_no=1,
        content="一段结构清晰的双页漫画故事大纲。",
        status=OutlineVersionStatus.ACTIVE,
        confirmed_at=datetime.now(timezone.utc),
    )
    session.add(outline)
    session.flush()
    session.commit()
    return project, outline


def _sample_section_plan(*, section_no: int = 1, page_start: int = 1, page_end: int = 2) -> dict[str, Any]:
    return {
        "section_no": section_no,
        "page_start": page_start,
        "page_end": page_end,
        "title": f"第 {section_no} 段",
        "description": "测试分段剧情",
        "scenes": [
            {
                "scene_key": "room_a",
                "name": "书房",
                "environment_details": "固定木桌与书架",
                "reference_subject_key": None,
            }
        ],
        "characters": [
            {
                "character_key": "alice",
                "name": "Alice",
                "section_role": "主角",
                "current_hairstyle": "短发",
                "current_clothing": "风衣",
                "current_accessories": "无",
                "current_state": "警觉",
                "emotion": "专注",
                "temporary_changes": "无",
                "negative_constraints": "不要改变发型",
            }
        ],
        "page_plan": [
            {
                "page_no": pno,
                "scene_key": "room_a",
                "beat": f"第 {pno} 页核心节拍",
            }
            for pno in range(page_start, page_end + 1)
        ],
    }


def _sample_writer_page(*, section_no: int = 1, page_no: int = 1, summary: str | None = None) -> dict[str, Any]:
    return {
        "section_no": section_no,
        "page_no": page_no,
        "scene_key": "room_a",
        "character_keys": ["alice"],
        "scene_conditions": {
            "time_of_day": "day",
            "weather": "clear",
            "lighting": "daylight",
            "atmosphere": "calm",
        },
        "summary": summary or f"AI 生成第 {page_no} 页摘要",
        "characters": "Alice",
        "clothing": "风衣",
        "scene": "书房",
        "composition": "中景",
        "character_action": "翻阅笔记本",
        "dialogue": f"第 {page_no} 页对白",
    }


def _seed_locked_two_page_task(
    session,
    *,
    status: ScriptGenerationTaskStatus = ScriptGenerationTaskStatus.SUSPENDED,
    seed_pages: bool = False,
):
    project, outline = _seed_project_with_outline(session)
    plan = [_sample_section_plan(section_no=1, page_start=1, page_end=2)]
    task = ScriptGenerationTask(
        project_id=project.id,
        outline_version_id=outline.id,
        mode=ScriptGenerationMode.BATCH,
        status=status,
        total_pages=2,
        section_plan=plan,
    )
    session.add(task)
    session.flush()
    section = ScriptSection(
        task_id=task.id,
        section_no=1,
        page_start=1,
        page_end=2,
        title="第 1 段",
        description="测试分段剧情",
        status=(
            ScriptSectionStatus.COMPLETED
            if status == ScriptGenerationTaskStatus.SUCCEEDED
            else ScriptSectionStatus.GENERATING
        ),
    )
    session.add(section)
    session.flush()
    scene = ScriptScene(
        task_id=task.id,
        scene_key="room_a",
        name="书房",
        environment_details="固定木桌与书架",
    )
    session.add(scene)
    session.flush()
    character = ScriptCharacter(
        section_id=section.id,
        character_key="alice",
        name="Alice",
        section_role="主角",
    )
    session.add(character)
    session.flush()
    pages: list[ComicPage] = []
    if seed_pages:
        for pno in (1, 2):
            page = ComicPage(
                project_id=project.id,
                section_id=section.id,
                scene_id=scene.id,
                page_no=pno,
                summary=f"初始第 {pno} 页摘要",
                characters="Alice",
                clothing="风衣",
                scene="书房",
                composition="中景",
                character_action="站立",
                dialogue="无",
                scene_conditions={
                    "time_of_day": "day",
                    "weather": "clear",
                    "lighting": "daylight",
                    "atmosphere": "calm",
                },
                script_source=PageScriptSource.GENERATED,
                script_review_status=PageScriptReviewStatus.UNREVIEWED,
            )
            page.visual_characters = [character]
            session.add(page)
            session.flush()
            pages.append(page)
    session.commit()
    return project, outline, task, section, scene, character, pages


@pytest.fixture
def api_client(db_session, monkeypatch):
    """构造挂载测试数据库的 FastAPI Client；禁用后台自跑以便精确断言提交与排队态。"""

    from backend.db.session import get_session

    app = FastAPI()
    app.include_router(scripts_router)
    app.include_router(project_pages_router)
    app.include_router(jobs_router)

    class NoopRuntime:
        def wake_lane(self, lane):
            self.woken = getattr(self, "woken", []) + [lane]

    runtime = NoopRuntime()
    app.dependency_overrides[get_session] = lambda: db_session
    app.dependency_overrides[get_job_runtime] = lambda: runtime
    with TestClient(app) as client:
        yield client, runtime
    app.dependency_overrides.clear()


def test_http_202_contracts_legacy_routes_removed_and_params_secret_free(db_session, api_client):
    client, runtime = api_client
    secret_key = "sk-stage7-must-never-leak-into-job-params"
    db_session.add(
        LLMConfig(
            name="stage7-test-llm",
            provider=LLMProvider.OPENAI_COMPATIBLE,
            api_key=secret_key,
            base_url="https://example.invalid/v1",
            default_model="synthetic-model",
            is_active=True,
        )
    )
    db_session.commit()
    project, outline = _seed_project_with_outline(db_session)

    # 1. 批量提交返回 202 { job, task }
    res_batch = client.post(
        "/api/scripts/batch",
        json={
            "project_id": project.id,
            "total_pages": 2,
            "outline_version_id": outline.id,
            "user_requirement": "紧凑节奏",
        },
    )
    assert res_batch.status_code == 202
    batch_body = res_batch.json()
    assert batch_body["job"]["kind"] == JobKind.SCRIPT_GENERATION.value
    assert batch_body["job"]["lane"] == JobLane.LLM.value
    assert batch_body["job"]["target_type"] == JobTargetType.SCRIPT_GENERATION_TASK.value
    assert batch_body["job"]["target_id"] == batch_body["task"]["id"]
    assert batch_body["task"]["status"] == ScriptGenerationTaskStatus.PENDING.value
    assert JobLane.LLM in runtime.woken

    # 2. job.params 不含任何 API Key
    job_row = JobRepository(db_session).get_job(batch_body["job"]["id"])
    assert job_row is not None
    assert secret_key not in str(job_row.params)

    # 3. 单页提交同样返回 202 { job, task }
    res_single = client.post(
        "/api/scripts/pages/generate",
        json={
            "project_id": project.id,
            "page_no": 2,
            "total_pages": 5,
            "outline_version_id": outline.id,
        },
    )
    assert res_single.status_code == 202
    single_body = res_single.json()
    assert single_body["task"]["mode"] == ScriptGenerationMode.SINGLE.value
    assert single_body["task"]["target_page_no"] == 2
    assert single_body["job"]["kind"] == JobKind.SCRIPT_GENERATION.value

    # 4. 旧 SSE 流式接口与独立 /suspend 入口均已移除
    task_id = batch_body["task"]["id"]
    assert client.post("/api/scripts/batch/stream", json={}).status_code in {404, 405}
    assert client.post(f"/api/scripts/tasks/{task_id}/continue/stream", json={}).status_code in {404, 405}
    assert client.post(f"/api/scripts/tasks/{task_id}/review/stream", json={}).status_code in {404, 405}
    assert client.post(f"/api/scripts/tasks/{task_id}/suspend").status_code in {404, 405}


def test_generation_and_review_active_key_mutual_exclusion_returns_409(db_session, api_client):
    client, _runtime = api_client
    _project, _outline, task, _sec, _scene, _char, _pages = _seed_locked_two_page_task(
        db_session, status=ScriptGenerationTaskStatus.SUSPENDED, seed_pages=True
    )

    # 提交续跑（active generation job 处于 queued）
    res1 = client.post(f"/api/scripts/tasks/{task.id}/continue", json={})
    assert res1.status_code == 202
    gen_job_id = res1.json()["job"]["id"]

    # 再次续跑或尝试发起复审，均被同一 target active_key 拦截为 409 job.already_active
    res_dup_gen = client.post(f"/api/scripts/tasks/{task.id}/continue", json={})
    assert res_dup_gen.status_code == 409
    assert res_dup_gen.json()["detail"]["code"] == "job.already_active"

    res_conflict_rev = client.post(f"/api/scripts/tasks/{task.id}/review", json={})
    assert res_conflict_rev.status_code == 409
    assert res_conflict_rev.json()["detail"]["code"] == "job.already_active"

    # 标记生成结束并把任务改为 succeeded，再提交复审；二次复审同样返回 409 job.already_active
    JobRepository(db_session).request_suspend(gen_job_id)
    ComicRepository(db_session).update_script_task(
        task_id=task.id, status=ScriptGenerationTaskStatus.SUCCEEDED
    )
    res_rev = client.post(f"/api/scripts/tasks/{task.id}/review", json={})
    assert res_rev.status_code == 202
    res_rev2 = client.post(f"/api/scripts/tasks/{task.id}/review", json={})
    assert res_rev2.status_code == 409
    assert res_rev2.json()["detail"]["code"] == "job.already_active"


@pytest.mark.parametrize("job_kind", [JobKind.SCRIPT_GENERATION, JobKind.SCRIPT_REVIEW])
@pytest.mark.parametrize("job_status", [JobStatus.QUEUED, JobStatus.RUNNING])
def test_active_job_edit_lock_rejects_all_manual_mutations_with_409(
    db_session, api_client, job_kind, job_status
):
    client, _runtime = api_client
    task_status = (
        ScriptGenerationTaskStatus.SUCCEEDED
        if job_kind == JobKind.SCRIPT_REVIEW
        else ScriptGenerationTaskStatus.SUSPENDED
    )
    project, _outline, task, _sec, scene, character, _pages = _seed_locked_two_page_task(
        db_session, status=task_status, seed_pages=True
    )
    job = JobRepository(db_session).create_job(
        kind=job_kind,
        lane=JobLane.LLM,
        project_id=project.id,
        target_type=JobTargetType.SCRIPT_GENERATION_TASK.value,
        target_id=task.id,
        params={"task_id": task.id},
    )
    if job_status == JobStatus.RUNNING:
        JobRepository(db_session).claim_next(JobLane.LLM, owner_id="test", lease_seconds=30.0)

    manual_body = {
        "task_id": task.id,
        "scene_id": scene.id,
        "character_ids": [character.id],
        "scene_conditions": {
            "time_of_day": "night",
            "weather": "rain",
            "lighting": "dim",
            "atmosphere": "tense",
        },
        "summary": "人工尝试修改摘要",
        "characters": "Alice",
        "clothing": "风衣",
        "scene": "书房",
        "composition": "特写",
        "character_action": "回头",
        "dialogue": "有人来了。",
    }

    r_create = client.post(
        f"/api/projects/{project.id}/pages/scripts",
        json={"page_no": 1, **manual_body},
    )
    r_update = client.put(
        f"/api/projects/{project.id}/pages/1/script",
        json=manual_body,
    )
    r_clear = client.delete(
        f"/api/projects/{project.id}/pages/1/script",
        params={"task_id": task.id},
    )
    r_del_pages = client.delete(f"/api/projects/{project.id}/pages")
    r_del_sections = client.delete(f"/api/scripts/tasks/{task.id}/sections")

    for response in (r_create, r_update, r_clear, r_del_pages, r_del_sections):
        assert response.status_code == 409, response.text
        assert response.json()["detail"]["code"] == "script.edit_running"

    # 释放活跃任务后即可正常编辑
    if job_status == JobStatus.QUEUED:
        JobRepository(db_session).request_suspend(job.id)
    else:
        db_session.expire_all()
        running_job = JobRepository(db_session).get_job(job.id)
        assert running_job is not None
        JobRepository(db_session).finish_job(
            job.id, run_token=running_job.run_token, status=JobStatus.SUSPENDED
        )
    r_ok = client.put(f"/api/projects/{project.id}/pages/1/script", json=manual_body)
    assert r_ok.status_code == 200
    assert r_ok.json()["script_source"] == PageScriptSource.MANUAL.value


@pytest.mark.asyncio
async def test_manual_page_is_preserved_and_only_reviewed_on_continue(db_session, monkeypatch):
    """继续生成时，有内容的 manual 页只送审绝不被 Writer 覆盖；另一页由 Writer 正常生成。"""

    project, _outline, task, _sec, scene, character, _pages = _seed_locked_two_page_task(
        db_session, status=ScriptGenerationTaskStatus.SUSPENDED, seed_pages=False
    )
    repository = ComicRepository(db_session)
    service = ScriptService(repository)

    # 人工编辑第 1 页（未通过审查，有正文）
    manual_page = service.upsert_manual_page_script(
        project_id=project.id,
        task_id=task.id,
        page_no=1,
        scene_id=scene.id,
        character_ids=[character.id],
        scene_conditions={
            "time_of_day": "night",
            "weather": "rain",
            "lighting": "lamp",
            "atmosphere": "quiet",
        },
        summary="用户亲手撰写的第 1 页剧情",
        characters="Alice",
        clothing="蓝色雨衣",
        scene="书房",
        composition="特写",
        character_action="合上日记本",
        dialogue="绝不能覆盖这句台词。",
    )
    assert manual_page.script_source == PageScriptSource.MANUAL
    assert manual_page.script_review_status == PageScriptReviewStatus.UNREVIEWED

    written_page_nos: list[int] = []
    reviewed_page_nos: list[int] = []

    class Writer:
        async def generate_page(self, *, target_page_no, **kwargs):
            written_page_nos.append(target_page_no)
            return [_sample_writer_page(section_no=1, page_no=target_page_no)]

    class Supervisor:
        @staticmethod
        def review_input_fingerprint(**kwargs):
            return f"fp-{kwargs['page']['page_no']}-{kwargs['page']['summary']}"

        async def review_section_pages(self, *, pages, **kwargs):
            for p in pages:
                reviewed_page_nos.append(p["page_no"])
            return {
                "passed": True,
                "reviews": [
                    {"page_no": p["page_no"], "passed": True, "summary": "ok"}
                    for p in pages
                ],
            }

    monkeypatch.setattr("backend.services.script_service.PageScriptWriterAgent", lambda **kwargs: Writer())
    monkeypatch.setattr("backend.services.script_service.ScriptSupervisorAgent", lambda **kwargs: Supervisor())

    _task, job = service.submit_continue_script_task(task_id=task.id)
    final_job, _events = await run_script_generation_job(db_session, job.id)

    db_session.expire_all()
    pages_by_no = {p.page_no: p for p in repository.list_script_task_pages(task.id)}
    refreshed_task = repository.get_script_task(task.id)

    assert final_job.status == JobStatus.SUCCEEDED
    assert refreshed_task is not None and refreshed_task.status == ScriptGenerationTaskStatus.SUCCEEDED
    # Writer 绝不能被调用到 manual 第 1 页，只生成缺失的第 2 页
    assert written_page_nos == [2]
    # Supervisor 同时审查了第 1 页（manual）和第 2 页（generated）
    assert sorted(reviewed_page_nos) == [1, 2]
    assert pages_by_no[1].summary == "用户亲手撰写的第 1 页剧情"
    assert pages_by_no[1].dialogue == "绝不能覆盖这句台词。"
    assert pages_by_no[1].script_source == PageScriptSource.MANUAL
    assert pages_by_no[1].script_review_status == PageScriptReviewStatus.PASSED
    assert pages_by_no[2].script_source == PageScriptSource.GENERATED
    assert pages_by_no[2].script_review_status == PageScriptReviewStatus.PASSED


@pytest.mark.asyncio
async def test_manual_page_review_failure_never_triggers_writer_revision(db_session, monkeypatch):
    """manual 页审查未通过时：只修订同段 AI 页，绝不重写 manual 页，并保留其正文与失败意见。"""

    project, _outline, task, section, scene, character, _pages = _seed_locked_two_page_task(
        db_session, status=ScriptGenerationTaskStatus.SUSPENDED, seed_pages=False
    )
    repository = ComicRepository(db_session)
    service = ScriptService(repository)
    service.upsert_manual_page_script(
        project_id=project.id,
        task_id=task.id,
        page_no=1,
        scene_id=scene.id,
        character_ids=[character.id],
        scene_conditions={"time_of_day": "day", "weather": "", "lighting": "", "atmosphere": ""},
        summary="人工第 1 页正文",
        characters="Alice",
        clothing="风衣",
        scene="书房",
        composition="中景",
        character_action="推门",
        dialogue="人工对白",
    )

    written_page_nos: list[int] = []
    page2_reviews = 0

    class Writer:
        async def generate_page(self, *, target_page_no, is_revision, **kwargs):
            written_page_nos.append(target_page_no)
            return [
                _sample_writer_page(
                    section_no=1,
                    page_no=target_page_no,
                    summary="第 2 页修订版" if is_revision else "第 2 页初稿",
                )
            ]

    class Supervisor:
        @staticmethod
        def review_input_fingerprint(**kwargs):
            return f"fp-{kwargs['page']['page_no']}-{kwargs['page']['summary']}"

        async def review_section_pages(self, *, pages, **kwargs):
            nonlocal page2_reviews
            reviews = []
            for p in pages:
                if p["page_no"] == 1:
                    reviews.append(
                        {
                            "page_no": 1,
                            "passed": False,
                            "summary": "人工页需人工调整",
                            "revision_suggestions": ["请人工补充细节"],
                        }
                    )
                else:
                    page2_reviews += 1
                    passed = page2_reviews >= 2
                    reviews.append(
                        {
                            "page_no": 2,
                            "passed": passed,
                            "summary": "ok" if passed else "AI页需修订",
                            "revision_suggestions": [] if passed else ["优化构图"],
                        }
                    )
            return {"passed": all(r["passed"] for r in reviews), "reviews": reviews}

    monkeypatch.setattr("backend.services.script_service.PageScriptWriterAgent", lambda **kwargs: Writer())
    monkeypatch.setattr("backend.services.script_service.ScriptSupervisorAgent", lambda **kwargs: Supervisor())

    _task, job = service.submit_continue_script_task(task_id=task.id)
    final_job, _events = await run_script_generation_job(db_session, job.id)

    db_session.expire_all()
    pages_by_no = {p.page_no: p for p in repository.list_script_task_pages(task.id)}
    assert final_job.status == JobStatus.FAILED
    # Writer 只写了第 2 页初稿与第 2 页修订，从未碰过第 1 页
    assert written_page_nos == [2, 2]
    assert pages_by_no[1].summary == "人工第 1 页正文"
    assert pages_by_no[1].script_source == PageScriptSource.MANUAL
    assert pages_by_no[1].script_review_status == PageScriptReviewStatus.FAILED
    assert pages_by_no[2].script_review_status == PageScriptReviewStatus.PASSED

    # 防御性落库守卫：直接调用 persist_generated_page 覆盖 manual 页也必须被 409 拒绝
    with pytest.raises(AppError) as exc_info:
        service.persist_generated_page(
            project_id=project.id,
            task_id=task.id,
            section_id=section.id,
            outline_version_id=task.outline_version_id,
            page_payload=_sample_writer_page(section_no=1, page_no=1),
            commit=True,
        )
    assert exc_info.value.code == "script.manual_page_protected"
    assert exc_info.value.status_code == 409

    # 清空人工脚本后 script_source 回到 generated，允许后续重新生成
    cleared = service.clear_page_script(project_id=project.id, page_no=1, task_id=task.id)
    assert cleared.script_source == PageScriptSource.GENERATED
    assert cleared.summary is None


def test_atomic_section_plan_rollback_and_continue_coverage_checks(db_session):
    """分段计划落库任一步失败必须整批回滚；继续前必须严格校验分段覆盖与 section_plan 一致。"""

    project, outline = _seed_project_with_outline(db_session)
    repository = ComicRepository(db_session)
    service = ScriptService(repository)
    task = repository.create_script_task(
        project_id=project.id,
        outline_version_id=outline.id,
        mode=ScriptGenerationMode.BATCH,
        status=ScriptGenerationTaskStatus.SUSPENDED,
        total_pages=4,
    )

    sec1 = _sample_section_plan(section_no=1, page_start=1, page_end=2)
    sec2 = _sample_section_plan(section_no=2, page_start=3, page_end=4)
    # 故意在第二段注入不存在的目录绑定，触发中段失败
    sec2["scenes"][0]["reference_subject_key"] = "nonexistent_scene_subject"

    with pytest.raises(AppError) as exc_info:
        service._persist_section_plan(
            task_id=task.id,
            outline_version_id=outline.id,
            normalized_sections=[sec1, sec2],
            commit=True,
        )
    assert exc_info.value.code == "script.scene_binding_invalid"

    # 回滚后不得留下任何半截 section_plan、分段、场景或角色
    db_session.expire_all()
    refreshed_task = repository.get_script_task(task.id)
    assert refreshed_task is not None
    assert refreshed_task.section_plan is None
    assert repository.list_script_sections(task.id) == []
    assert repository.list_script_scenes(task.id) == []
    assert repository.list_script_characters(task.id) == []

    # 校验 Case A: 有 section_plan 却没有落库分段 -> 409 script.section_plan_invalid
    repository.update_script_task(task_id=task.id, section_plan=[sec1])
    with pytest.raises(AppError) as err_a:
        service.submit_continue_script_task(task_id=task.id)
    assert err_a.value.code == "script.section_plan_invalid" and err_a.value.status_code == 409

    # 校验 Case B: 落库分段缺少第 3-4 页，与 section_plan 不一致 -> 409 script.section_plan_invalid
    sec2_valid = _sample_section_plan(section_no=2, page_start=3, page_end=4)
    repository.update_script_task(task_id=task.id, section_plan=[sec1, sec2_valid])
    repository.upsert_script_section(
        task_id=task.id, section_no=1, page_start=1, page_end=2, title="段1", description=""
    )
    with pytest.raises(AppError) as err_b:
        service.submit_continue_script_task(task_id=task.id)
    assert err_b.value.code == "script.section_plan_invalid" and err_b.value.status_code == 409

    # 校验 Case C: 落库分段与 section_plan 同步但未覆盖 1..total_pages -> 409
    repository.update_script_task(task_id=task.id, section_plan=[sec1])
    with pytest.raises(AppError) as err_c:
        service.submit_continue_script_task(task_id=task.id)
    assert err_c.value.code == "script.section_plan_invalid" and err_c.value.status_code == 409


@pytest.mark.asyncio
async def test_single_page_task_supports_suspend_and_continue(db_session, monkeypatch):
    """单页模式走后台 Job 且支持暂停后续跑，续跑复用已锁定的单页分段不再重复规划。"""

    project, outline = _seed_project_with_outline(db_session)
    repository = ComicRepository(db_session)
    service = ScriptService(repository)
    planning_calls = 0
    writer_entered = asyncio.Event()
    writer_release = asyncio.Event()

    class Planner:
        async def generate_section_plan(self, **kwargs):
            nonlocal planning_calls
            planning_calls += 1
            assert kwargs["target_page_no"] == 3
            return [_sample_section_plan(section_no=1, page_start=3, page_end=3)]

    class Writer:
        async def generate_page(self, *, target_page_no, **kwargs):
            if planning_calls == 1 and not writer_release.is_set():
                writer_entered.set()
                await writer_release.wait()
            return [_sample_writer_page(section_no=1, page_no=target_page_no)]

    class Supervisor:
        @staticmethod
        def review_input_fingerprint(**kwargs):
            return f"fp-{kwargs['page']['page_no']}"

        async def review_section_pages(self, *, pages, **kwargs):
            return {
                "passed": True,
                "reviews": [{"page_no": p["page_no"], "passed": True, "summary": "ok"} for p in pages],
            }

    monkeypatch.setattr("backend.services.script_service.ScriptPlanningAgent", lambda **kwargs: Planner())
    monkeypatch.setattr("backend.services.script_service.PageScriptWriterAgent", lambda **kwargs: Writer())
    monkeypatch.setattr("backend.services.script_service.ScriptSupervisorAgent", lambda **kwargs: Supervisor())

    task, first_job = service.submit_single_page_script_task(
        project_id=project.id,
        page_no=3,
        total_pages=5,
        outline_version_id=outline.id,
    )
    cancel_token = asyncio.Event()
    first_run = asyncio.create_task(
        run_script_generation_job(db_session, first_job.id, cancel_token=cancel_token)
    )
    await asyncio.wait_for(writer_entered.wait(), 5)
    cancel_token.set()
    final_first, _events1 = await asyncio.wait_for(first_run, 5)
    assert final_first.status == JobStatus.SUSPENDED

    db_session.expire_all()
    suspended_task = repository.get_script_task(task.id)
    assert suspended_task is not None and suspended_task.status == ScriptGenerationTaskStatus.SUSPENDED
    assert len(repository.list_script_sections(task.id)) == 1
    assert planning_calls == 1

    # 续跑单页任务：不再调用 Planner，直接生成并审查第 3 页
    writer_release.set()
    _task2, second_job = service.submit_continue_script_task(task_id=task.id)
    final_second, _events2 = await run_script_generation_job(db_session, second_job.id)
    db_session.expire_all()
    completed_task = repository.get_script_task(task.id)
    saved_pages = repository.list_script_task_pages(task.id)

    assert final_second.status == JobStatus.SUCCEEDED
    assert completed_task is not None and completed_task.status == ScriptGenerationTaskStatus.SUCCEEDED
    assert planning_calls == 1
    assert [p.page_no for p in saved_pages] == [3]
    assert saved_pages[0].script_review_status == PageScriptReviewStatus.PASSED


@pytest.mark.asyncio
async def test_lease_fencing_blocks_stale_worker_writes_after_lease_loss(db_session, monkeypatch):
    """失租后旧 worker 经 ctx.db_if_lease_active 写库必须被拦下，不得写入过期页面。"""

    _project, _outline, task, _sec, _scene, _char, _pages = _seed_locked_two_page_task(
        db_session, status=ScriptGenerationTaskStatus.SUSPENDED, seed_pages=False
    )
    repository = ComicRepository(db_session)
    service = ScriptService(repository)
    writer_entered = asyncio.Event()
    writer_release = asyncio.Event()

    class Writer:
        async def generate_page(self, *, target_page_no, **kwargs):
            writer_entered.set()
            await writer_release.wait()
            return [_sample_writer_page(section_no=1, page_no=target_page_no)]

    class Supervisor:
        @staticmethod
        def review_input_fingerprint(**kwargs):
            return "fp"

        async def review_section_pages(self, **kwargs):
            raise AssertionError("Stale worker must not reach Supervisor after lease loss")

    monkeypatch.setattr("backend.services.script_service.PageScriptWriterAgent", lambda **kwargs: Writer())
    monkeypatch.setattr("backend.services.script_service.ScriptSupervisorAgent", lambda **kwargs: Supervisor())

    _task, job = service.submit_continue_script_task(task_id=task.id)
    run_task = asyncio.create_task(run_script_generation_job(db_session, job.id))
    await asyncio.wait_for(writer_entered.wait(), 5)

    # 模拟 watchdog 回收租约（将 job 置为 suspended 且清空 run_token）
    db_session.expire_all()
    running_job = JobRepository(db_session).get_job(job.id)
    assert running_job is not None and running_job.run_token
    JobRepository(db_session).reconcile_expired_job(
        job.id,
        expected_run_token=running_job.run_token,
        now=datetime(2099, 1, 1, tzinfo=timezone.utc),
        on_interrupted=ScriptGenerationHandler().reconcile_interrupted,
    )
    writer_release.set()
    final_job, _events = await asyncio.wait_for(run_task, 5)

    db_session.expire_all()
    assert final_job.status == JobStatus.SUSPENDED
    assert final_job.error_code == "job.interrupted"
    # 失租后旧 worker 不得把任何页面写入数据库
    assert repository.list_script_task_pages(task.id) == []


def test_reconcile_interrupted_resets_in_flight_states_for_generation_and_review(db_session):
    """中断对账：生成任务转 suspended(job.interrupted)、generating 分段转 failed、reviewing 页回退 unreviewed；复审任务只回退 reviewing 页且保持 task succeeded。"""

    # 1. 生成任务中断对账
    project1, _outline1, gen_task, gen_sec, _scene1, _char1, gen_pages = _seed_locked_two_page_task(
        db_session, status=ScriptGenerationTaskStatus.RUNNING, seed_pages=True
    )
    repo = ComicRepository(db_session)
    repo.update_page_script_review_status(
        page_id=gen_pages[0].id, status=PageScriptReviewStatus.PASSED
    )
    repo.update_page_script_review_status(
        page_id=gen_pages[1].id, status=PageScriptReviewStatus.REVIEWING
    )
    gen_job = JobRepository(db_session).create_job(
        kind=JobKind.SCRIPT_GENERATION,
        lane=JobLane.LLM,
        project_id=project1.id,
        target_type=JobTargetType.SCRIPT_GENERATION_TASK.value,
        target_id=gen_task.id,
        params={"task_id": gen_task.id},
    )

    ScriptGenerationHandler().reconcile_interrupted(db_session, gen_job)
    db_session.commit()
    db_session.expire_all()

    refreshed_gen_task = repo.get_script_task(gen_task.id)
    refreshed_gen_sec = repo.get_script_section(gen_sec.id)
    refreshed_gen_pages = {p.page_no: p for p in repo.list_script_task_pages(gen_task.id)}
    assert refreshed_gen_task is not None
    assert refreshed_gen_task.status == ScriptGenerationTaskStatus.SUSPENDED
    assert refreshed_gen_task.error_code == "job.interrupted"
    assert refreshed_gen_sec is not None and refreshed_gen_sec.status == ScriptSectionStatus.FAILED
    assert refreshed_gen_pages[1].script_review_status == PageScriptReviewStatus.PASSED
    assert refreshed_gen_pages[2].script_review_status == PageScriptReviewStatus.UNREVIEWED

    # 2. 复审任务中断对账
    project2, _outline2, rev_task, rev_sec, _scene2, _char2, rev_pages = _seed_locked_two_page_task(
        db_session, status=ScriptGenerationTaskStatus.SUCCEEDED, seed_pages=True
    )
    repo.update_page_script_review_status(
        page_id=rev_pages[0].id, status=PageScriptReviewStatus.PASSED
    )
    repo.update_page_script_review_status(
        page_id=rev_pages[1].id, status=PageScriptReviewStatus.REVIEWING
    )
    rev_job = JobRepository(db_session).create_job(
        kind=JobKind.SCRIPT_REVIEW,
        lane=JobLane.LLM,
        project_id=project2.id,
        target_type=JobTargetType.SCRIPT_GENERATION_TASK.value,
        target_id=rev_task.id,
        params={"task_id": rev_task.id},
    )

    ScriptReviewHandler().reconcile_interrupted(db_session, rev_job)
    db_session.commit()
    db_session.expire_all()

    refreshed_rev_task = repo.get_script_task(rev_task.id)
    refreshed_rev_sec = repo.get_script_section(rev_sec.id)
    refreshed_rev_pages = {p.page_no: p for p in repo.list_script_task_pages(rev_task.id)}
    assert refreshed_rev_task is not None and refreshed_rev_task.status == ScriptGenerationTaskStatus.SUCCEEDED
    assert refreshed_rev_sec is not None and refreshed_rev_sec.status == ScriptSectionStatus.COMPLETED
    assert refreshed_rev_pages[1].script_review_status == PageScriptReviewStatus.PASSED
    assert refreshed_rev_pages[2].script_review_status == PageScriptReviewStatus.UNREVIEWED


@pytest.mark.asyncio
async def test_http_and_job_event_dto_field_parity(db_session, api_client, monkeypatch):
    """HTTP 接口返回的页面/分段 DTO 与 job_event 进度事件中的载荷字段完全一致。"""

    client, _runtime = api_client
    project, outline = _seed_project_with_outline(db_session)

    class Planner:
        async def generate_section_plan(self, **kwargs):
            return [_sample_section_plan(section_no=1, page_start=1, page_end=2)]

    class Writer:
        async def generate_page(self, *, target_page_no, **kwargs):
            return [_sample_writer_page(section_no=1, page_no=target_page_no)]

    class Supervisor:
        @staticmethod
        def review_input_fingerprint(**kwargs):
            return f"fp-{kwargs['page']['page_no']}"

        async def review_section_pages(self, *, pages, **kwargs):
            return {
                "passed": True,
                "reviews": [{"page_no": p["page_no"], "passed": True, "summary": "ok"} for p in pages],
            }

    monkeypatch.setattr("backend.services.script_service.ScriptPlanningAgent", lambda **kwargs: Planner())
    monkeypatch.setattr("backend.services.script_service.PageScriptWriterAgent", lambda **kwargs: Writer())
    monkeypatch.setattr("backend.services.script_service.ScriptSupervisorAgent", lambda **kwargs: Supervisor())

    res = client.post(
        "/api/scripts/batch",
        json={"project_id": project.id, "total_pages": 2, "outline_version_id": outline.id},
    )
    assert res.status_code == 202
    task_id = res.json()["task"]["id"]
    job_id = res.json()["job"]["id"]

    final_job, events = await run_script_generation_job(db_session, job_id)
    assert final_job.status == JobStatus.SUCCEEDED

    http_pages = client.get(f"/api/scripts/tasks/{task_id}/pages").json()["items"]
    http_sections = client.get(f"/api/scripts/tasks/{task_id}/sections").json()["items"]

    event_pages = [
        e.data["page"]
        for e in events
        if e.type == "progress" and e.data.get("kind") == "page"
    ]
    event_sections = [
        e.data["section"]
        for e in events
        if e.type == "progress" and e.data.get("kind") == "section"
    ]
    assert event_pages and event_sections
    assert set(event_pages[-1].keys()) == set(http_pages[0].keys())
    assert set(event_sections[-1].keys()) == set(http_sections[0].keys())
    # 验证两者均可直接通过 Pydantic 响应模型校验
    ScriptPageResponse.model_validate(event_pages[-1])
    ScriptSectionResponse.model_validate(event_sections[-1])


@pytest.mark.asyncio
async def test_frozen_rules_snapshot_is_honored_when_rules_change_while_queued(
    db_session, monkeypatch
):
    """提交时冻结在 job.params['rules_snapshot'] 的规则列表，在排队期间改库后仍必须按原快照执行。"""

    from backend.repositories.script_review_rule_repository import ScriptReviewRuleRepository
    from backend.utils.script_review_rule_loader import default_script_review_rules

    rule_repo = ScriptReviewRuleRepository(db_session)
    all_enabled = list(default_script_review_rules().rules)
    all_disabled = [
        rule.model_copy(update={"enabled": False}) for rule in all_enabled
    ]
    rule_repo.save([rule.model_dump(mode="json") for rule in all_enabled])

    # 1. 脚本生成 Job：提交时 8 条规则全开，排队期间把数据库规则全关，执行时仍须使用冻结的 8 条启用规则。
    _project1, _outline1, gen_task, _sec1, _scene1, _char1, _pages1 = _seed_locked_two_page_task(
        db_session, status=ScriptGenerationTaskStatus.SUSPENDED, seed_pages=False
    )
    service = ScriptService(ComicRepository(db_session))
    _t1, gen_job = service.submit_continue_script_task(task_id=gen_task.id)
    assert isinstance(gen_job.params.get("rules_snapshot"), list)
    assert len(gen_job.params["rules_snapshot"]) == len(all_enabled)

    # 排队期间篡改数据库规则为全部关闭
    rule_repo.save([rule.model_dump(mode="json") for rule in all_disabled])

    observed_gen_enabled_counts: list[int] = []

    class GenWriter:
        def __init__(self, *, rules_snapshot, **kwargs):
            observed_gen_enabled_counts.append(len(rules_snapshot.enabled))

        async def generate_page(self, *, target_page_no, **kwargs):
            return [_sample_writer_page(section_no=1, page_no=target_page_no)]

    class GenSupervisor:
        def __init__(self, *, rules_snapshot, **kwargs):
            observed_gen_enabled_counts.append(len(rules_snapshot.enabled))

        @staticmethod
        def review_input_fingerprint(**kwargs):
            return f"fp-{kwargs['page']['page_no']}"

        async def review_section_pages(self, *, pages, **kwargs):
            return {
                "passed": True,
                "reviews": [
                    {"page_no": p["page_no"], "passed": True, "summary": "ok"}
                    for p in pages
                ],
            }

    monkeypatch.setattr("backend.services.script_service.PageScriptWriterAgent", GenWriter)
    monkeypatch.setattr("backend.services.script_service.ScriptSupervisorAgent", GenSupervisor)

    final_gen_job, _ = await run_script_generation_job(db_session, gen_job.id)
    assert final_gen_job.status == JobStatus.SUCCEEDED
    assert observed_gen_enabled_counts == [len(all_enabled), len(all_enabled)]

    # 2. 脚本复审 Job：提交时全开，排队期间全关，复审时仍须收到冻结的 8 条启用规则。
    rule_repo.save([rule.model_dump(mode="json") for rule in all_enabled])
    _project2, _outline2, rev_task, _sec2, _scene2, _char2, _pages2 = _seed_locked_two_page_task(
        db_session, status=ScriptGenerationTaskStatus.SUCCEEDED, seed_pages=True
    )
    _t2, rev_job = service.submit_review_script_pages(task_id=rev_task.id, page_nos=[1])
    rule_repo.save([rule.model_dump(mode="json") for rule in all_disabled])

    observed_rev_enabled_counts: list[int] = []

    class RevSupervisor:
        def __init__(self, *, rules_snapshot, **kwargs):
            observed_rev_enabled_counts.append(len(rules_snapshot.enabled))

        async def review_section_pages(self, *, pages, **kwargs):
            return {
                "passed": True,
                "reviews": [
                    {"page_no": p["page_no"], "passed": True, "summary": "ok"}
                    for p in pages
                ],
            }

    monkeypatch.setattr("backend.services.script_service.ScriptSupervisorAgent", RevSupervisor)
    final_rev_job, _ = await run_script_review_job(db_session, rev_job.id)
    assert final_rev_job.status == JobStatus.SUCCEEDED
    assert observed_rev_enabled_counts == [len(all_enabled)]


@pytest.mark.asyncio
async def test_delete_sections_clears_scenes_and_allows_clean_replan_without_cross_task_leak(
    db_session, monkeypatch
):
    """删除 suspended 任务全部分段会同步清理旧锁定场景，续跑可干净重规划且不影响同项目其它任务。"""

    project, outline, task1, _sec1, _scene1, _char1, pages1 = _seed_locked_two_page_task(
        db_session, status=ScriptGenerationTaskStatus.SUCCEEDED, seed_pages=True
    )
    repo = ComicRepository(db_session)
    service = ScriptService(repo)
    for p in pages1:
        repo.update_page_script_review_status(page_id=p.id, status=PageScriptReviewStatus.PASSED)

    # 同项目下另建一个暂停的批量任务，已落库旧分段与旧场景
    task2 = repo.create_script_task(
        project_id=project.id,
        outline_version_id=outline.id,
        mode=ScriptGenerationMode.BATCH,
        status=ScriptGenerationTaskStatus.SUSPENDED,
        total_pages=2,
    )
    old_plan = [_sample_section_plan(section_no=1, page_start=1, page_end=2)]
    old_plan[0]["scenes"][0]["name"] = "旧书房名称"
    old_plan[0]["scenes"][0]["environment_details"] = "旧环境细节"
    service._persist_section_plan(
        task_id=task2.id,
        outline_version_id=outline.id,
        normalized_sections=old_plan,
        commit=True,
    )
    assert len(repo.list_script_scenes(task2.id)) == 1

    # 删除 task2 全部分段：必须一并清空 section_plan、sections、characters 与 scenes
    service.delete_script_task_sections(task_id=task2.id)
    db_session.expire_all()
    assert repo.list_script_sections(task2.id) == []
    assert repo.list_script_scenes(task2.id) == []
    assert repo.list_script_characters(task2.id) == []
    assert repo.get_script_task(task2.id).section_plan is None
    # 同项目 task1 的页面与场景必须完好无损
    assert [p.page_no for p in repo.list_script_task_pages(task1.id)] == [1, 2]
    assert len(repo.list_script_scenes(task1.id)) == 1

    # 续跑 task2：重新规划使用同 scene_key 但不同名称，不应被旧场景污染
    new_plan = [_sample_section_plan(section_no=1, page_start=1, page_end=2)]
    new_plan[0]["scenes"][0]["name"] = "全新书房名称"
    new_plan[0]["scenes"][0]["environment_details"] = "全新环境细节"

    class Planner:
        async def generate_section_plan(self, **kwargs):
            return new_plan

    class Writer:
        async def generate_page(self, *, target_page_no, **kwargs):
            return [_sample_writer_page(section_no=1, page_no=target_page_no)]

    class Supervisor:
        @staticmethod
        def review_input_fingerprint(**kwargs):
            return f"fp-{kwargs['page']['page_no']}"

        async def review_section_pages(self, *, pages, **kwargs):
            return {
                "passed": True,
                "reviews": [{"page_no": p["page_no"], "passed": True, "summary": "ok"} for p in pages],
            }

    monkeypatch.setattr("backend.services.script_service.ScriptPlanningAgent", lambda **kwargs: Planner())
    monkeypatch.setattr("backend.services.script_service.PageScriptWriterAgent", lambda **kwargs: Writer())
    monkeypatch.setattr("backend.services.script_service.ScriptSupervisorAgent", lambda **kwargs: Supervisor())

    _task2_ref, job2 = service.submit_continue_script_task(task_id=task2.id)
    final_job, _events = await run_script_generation_job(db_session, job2.id)
    db_session.expire_all()

    assert final_job.status == JobStatus.SUCCEEDED
    scenes2 = repo.list_script_scenes(task2.id)
    assert len(scenes2) == 1
    assert scenes2[0].name == "全新书房名称"
    assert scenes2[0].environment_details == "全新环境细节"
    assert [p.page_no for p in repo.list_script_task_pages(task2.id)] == [1, 2]
    assert [p.page_no for p in repo.list_script_task_pages(task1.id)] == [1, 2]


@pytest.mark.asyncio
async def test_single_page_manual_edit_preservation_and_out_of_target_rejection(
    db_session, monkeypatch
):
    """单页任务拒绝编辑非目标页码；人工编辑目标页后续跑只复审不重写，失败时写入业务错误码。"""

    project, outline = _seed_project_with_outline(db_session)
    repo = ComicRepository(db_session)
    service = ScriptService(repo)
    task = repo.create_script_task(
        project_id=project.id,
        outline_version_id=outline.id,
        mode=ScriptGenerationMode.SINGLE,
        status=ScriptGenerationTaskStatus.SUSPENDED,
        total_pages=5,
        target_page_no=3,
    )
    single_plan = [_sample_section_plan(section_no=1, page_start=3, page_end=3)]
    service._persist_section_plan(
        task_id=task.id,
        outline_version_id=outline.id,
        normalized_sections=single_plan,
        commit=True,
    )
    scene = repo.list_script_scenes(task.id)[0]
    character = repo.list_script_characters(task.id)[0]

    # 1. 单页任务禁止手动创建非目标页（否则会多出分段破坏 section_plan 覆盖）
    with pytest.raises(ValueError, match="page_no must be between 1 and task.total_pages"):
        service.upsert_manual_page_script(
            project_id=project.id,
            task_id=task.id,
            page_no=1,
            scene_id=scene.id,
            character_ids=[character.id],
            scene_conditions={"time_of_day": "day", "weather": "", "lighting": "", "atmosphere": ""},
            summary="错误页码",
            characters="Alice",
            clothing="风衣",
            scene="书房",
            composition="中景",
            character_action="站立",
            dialogue="无",
        )
    assert len(repo.list_script_sections(task.id)) == 1

    # 2. 人工编辑目标第 3 页 -> script_source=manual
    service.upsert_manual_page_script(
        project_id=project.id,
        task_id=task.id,
        page_no=3,
        scene_id=scene.id,
        character_ids=[character.id],
        scene_conditions={"time_of_day": "night", "weather": "clear", "lighting": "lamp", "atmosphere": "calm"},
        summary="单页人工正文",
        characters="Alice",
        clothing="风衣",
        scene="书房",
        composition="特写",
        character_action="推开抽屉",
        dialogue="单页人工台词",
    )

    written: list[int] = []
    should_pass = False

    class Writer:
        async def generate_page(self, *, target_page_no, **kwargs):
            written.append(target_page_no)
            return [_sample_writer_page(section_no=1, page_no=target_page_no)]

    class Supervisor:
        @staticmethod
        def review_input_fingerprint(**kwargs):
            return f"fp-{kwargs['page']['page_no']}-{should_pass}"

        async def review_section_pages(self, *, pages, **kwargs):
            return {
                "passed": should_pass,
                "reviews": [
                    {
                        "page_no": p["page_no"],
                        "passed": should_pass,
                        "summary": "ok" if should_pass else "需人工微调",
                        "revision_suggestions": [] if should_pass else ["补充细节"],
                    }
                    for p in pages
                ],
            }

    monkeypatch.setattr("backend.services.script_service.PageScriptWriterAgent", lambda **kwargs: Writer())
    monkeypatch.setattr("backend.services.script_service.ScriptSupervisorAgent", lambda **kwargs: Supervisor())

    # 3. 首次续跑：人工页未通过审查 -> 绝不调用 Writer，且 error_code 为业务错误码而非 common.internal_error
    _t_fail, fail_job = service.submit_continue_script_task(task_id=task.id)
    final_fail, _ = await run_script_generation_job(db_session, fail_job.id)
    db_session.expire_all()
    assert final_fail.status == JobStatus.FAILED
    assert final_fail.error_code == "script.section_pages_invalid"
    assert written == []
    failed_page = repo.get_script_task_page(task_id=task.id, page_no=3)
    assert failed_page is not None
    assert failed_page.summary == "单页人工正文"
    assert failed_page.script_source == PageScriptSource.MANUAL
    assert failed_page.script_review_status == PageScriptReviewStatus.FAILED

    # 4. 再次续跑：人工页通过审查 -> 进度 1/1、正文与 manual 来源保持不变
    should_pass = True
    _t_ok, ok_job = service.submit_continue_script_task(task_id=task.id)
    final_ok, events_ok = await run_script_generation_job(db_session, ok_job.id)
    db_session.expire_all()
    assert final_ok.status == JobStatus.SUCCEEDED
    assert written == []
    passed_page = repo.get_script_task_page(task_id=task.id, page_no=3)
    assert passed_page is not None
    assert passed_page.summary == "单页人工正文"
    assert passed_page.dialogue == "单页人工台词"
    assert passed_page.script_source == PageScriptSource.MANUAL
    assert passed_page.script_review_status == PageScriptReviewStatus.PASSED
    done_status_events = [e for e in events_ok if e.type == "status" and e.data.get("status") == "succeeded"]
    assert done_status_events[-1].data["result"]["progress"] == {"completed": 1, "failed": 0, "total": 1}


def test_active_job_edit_lock_beats_missing_scene_and_review_revalidates_pages(
    db_session, api_client, monkeypatch
):
    """活跃 Job 存在时即使缺少 scene_id 也应优先返回 409 编辑锁；复审提交在锁内复核待审页。"""

    client, _runtime = api_client
    project, _outline, task, _sec, _scene, _char, _pages = _seed_locked_two_page_task(
        db_session, status=ScriptGenerationTaskStatus.SUSPENDED, seed_pages=False
    )
    JobRepository(db_session).create_job(
        kind=JobKind.SCRIPT_GENERATION,
        lane=JobLane.LLM,
        project_id=project.id,
        target_type=JobTargetType.SCRIPT_GENERATION_TASK.value,
        target_id=task.id,
        params={"task_id": task.id},
    )
    # 不传 scene_id 尝试创建页面，应直接被 409 script.edit_running 拦下而非 422 script.scene_required
    resp = client.post(
        f"/api/projects/{project.id}/pages/scripts",
        json={
            "page_no": 1,
            "task_id": task.id,
            "summary": "尝试越过编辑锁",
            "characters": "Alice",
            "clothing": "风衣",
            "scene": "书房",
            "composition": "中景",
            "character_action": "回头",
            "dialogue": "无",
        },
    )
    assert resp.status_code == 409
    assert resp.json()["detail"]["code"] == "script.edit_running"

    # 复审提交在抢占 active_key 后复核待审页：若期间页面被并发清空，必须回滚且不残留活跃 Job
    _project2, _outline2, task2, _sec2, _scene2, _char2, pages2 = _seed_locked_two_page_task(
        db_session, status=ScriptGenerationTaskStatus.SUCCEEDED, seed_pages=True
    )
    service = ScriptService(ComicRepository(db_session))
    original_create_job = JobRepository.create_job

    def _create_job_and_simulate_concurrent_clear(self, *args, **kwargs):
        created = original_create_job(self, *args, **kwargs)
        # 模拟另一事务在抢占 active_key 前瞬间清空了全部页面正文
        for p in pages2:
            p.summary = None
        db_session.flush()
        return created

    monkeypatch.setattr(JobRepository, "create_job", _create_job_and_simulate_concurrent_clear)
    with pytest.raises(AppError) as exc_info:
        service.submit_review_script_pages(task_id=task2.id)
    assert exc_info.value.code == "script.pages_review_not_needed"
    assert JobRepository(db_session).get_active_job(
        JobTargetType.SCRIPT_GENERATION_TASK.value, task2.id
    ) is None


def test_real_job_runtime_lane_thread_batch_suspend_and_continue_sse(
    tmp_path, monkeypatch
):
    """使用真实 JobRuntime 后台线程与 TestClient 端到端验证 202 提交、SSE 推送、暂停中断与续跑完成。"""

    import threading
    from sqlalchemy.orm import sessionmaker
    from backend.db.engine import create_db_engine
    from backend.db.base import Base
    from backend.db.session import get_session, get_session_factory
    from backend.jobs.runner import JobRuntime, build_default_registry
    from backend.storage.memory import InMemoryObjectStore

    db_file = tmp_path / "stage7_real_runtime.sqlite3"
    engine = create_db_engine(f"sqlite:///{db_file.as_posix()}")
    Base.metadata.create_all(engine)
    session_factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

    with session_factory() as seed_db:
        project, outline = _seed_project_with_outline(seed_db, title="RealRuntime测试")
        project_id, outline_id = project.id, outline.id

    writer_entered = threading.Event()
    slow_writer = {"enabled": True}

    class Planner:
        async def generate_section_plan(self, **kwargs):
            return [_sample_section_plan(section_no=1, page_start=1, page_end=2)]

    class Writer:
        async def generate_page(self, *, target_page_no, **kwargs):
            if slow_writer["enabled"]:
                writer_entered.set()
                await asyncio.Future()
            return [_sample_writer_page(section_no=1, page_no=target_page_no)]

    class Supervisor:
        @staticmethod
        def review_input_fingerprint(**kwargs):
            return f"fp-{kwargs['page']['page_no']}"

        async def review_section_pages(self, *, pages, **kwargs):
            return {
                "passed": True,
                "reviews": [{"page_no": p["page_no"], "passed": True, "summary": "ok"} for p in pages],
            }

    monkeypatch.setattr("backend.services.script_service.ScriptPlanningAgent", lambda **kwargs: Planner())
    monkeypatch.setattr("backend.services.script_service.PageScriptWriterAgent", lambda **kwargs: Writer())
    monkeypatch.setattr("backend.services.script_service.ScriptSupervisorAgent", lambda **kwargs: Supervisor())

    store = InMemoryObjectStore()
    runtime = JobRuntime(
        session_factory=session_factory,
        registry=build_default_registry(),
        store_factory=lambda: store,
        lane_concurrencies={JobLane.LLM: 2, JobLane.RENDER: 1, JobLane.EVAL: 1},
        poll_interval_seconds=0.05,
        reconcile_interval_seconds=60.0,
    )
    runtime.start()

    app = FastAPI()
    app.include_router(scripts_router)
    app.include_router(project_pages_router)
    app.include_router(jobs_router)

    def _override_session():
        with session_factory() as s:
            yield s

    app.dependency_overrides[get_session] = _override_session
    app.dependency_overrides[get_session_factory] = lambda: session_factory
    app.dependency_overrides[get_job_runtime] = lambda: runtime

    def _parse_sse(raw: str) -> list[tuple[str, dict[str, Any]]]:
        import json as _json
        events: list[tuple[str, dict[str, Any]]] = []
        for block in raw.replace("\r\n", "\n").split("\n\n"):
            ev = data_line = None
            for line in block.split("\n"):
                if line.startswith("event: "):
                    ev = line[7:].strip()
                elif line.startswith("data: "):
                    data_line = line[6:]
            if ev and data_line:
                events.append((ev, _json.loads(data_line)))
        return events

    try:
        with TestClient(app) as client:
            r_batch = client.post(
                "/api/scripts/batch",
                json={"project_id": project_id, "total_pages": 2, "outline_version_id": outline_id},
            )
            assert r_batch.status_code == 202
            task_id = r_batch.json()["task"]["id"]
            job1_id = r_batch.json()["job"]["id"]

            assert writer_entered.wait(timeout=5.0), "LaneRunner thread did not reach Writer in time"
            r_suspend = client.post(f"/api/jobs/{job1_id}/suspend")
            assert r_suspend.status_code == 200

            r_sse1 = client.get(f"/api/jobs/{job1_id}/events")
            assert r_sse1.status_code == 200
            sse1 = _parse_sse(r_sse1.text)
            assert sse1[-1][0] == "done"
            assert sse1[-1][1]["status"] == "suspended"

            # 续跑完成全部 2 页
            slow_writer["enabled"] = False
            r_cont = client.post(f"/api/scripts/tasks/{task_id}/continue", json={})
            assert r_cont.status_code == 202
            job2_id = r_cont.json()["job"]["id"]

            r_sse2 = client.get(f"/api/jobs/{job2_id}/events")
            assert r_sse2.status_code == 200
            sse2 = _parse_sse(r_sse2.text)
            assert sse2[-1][0] == "done"
            assert sse2[-1][1]["status"] == "succeeded"

            r_task = client.get(f"/api/scripts/tasks/{task_id}")
            assert r_task.status_code == 200
            assert r_task.json()["status"] == "succeeded"
            r_pages = client.get(f"/api/scripts/tasks/{task_id}/pages")
            assert [p["page_no"] for p in r_pages.json()["items"]] == [1, 2]
            assert all(p["script_review_status"] == "passed" for p in r_pages.json()["items"])
    finally:
        runtime.stop()
        engine.dispose()
