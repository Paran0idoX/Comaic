"""Stage 7 回归测试：两步剧本工作流（规划/确认/解锁/写稿/复审）、人工页保护、租约隔离与中断对账。"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import json as _json
import threading
from typing import Any
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from backend.api.jobs import router as jobs_router
from backend.api.schemas.script import ScriptPageResponse, ScriptSectionResponse
from backend.api.scripts import project_pages_router, router as scripts_router
from backend.db.base import Base
from backend.db.engine import create_db_engine
from backend.db.session import get_session, get_session_factory
from backend.i18n.errors import AppError
from backend.jobs.handlers.script_planning import ScriptPlanningHandler
from backend.jobs.handlers.script_review import ScriptReviewHandler
from backend.jobs.handlers.script_writing import ScriptWritingHandler
from backend.jobs.repository import JobRepository
from backend.jobs.runner import JobRuntime, build_default_registry, get_job_runtime
from backend.models.comic import (
    ComicPage,
    ComicProject,
    ComicScript,
    ConversationSession,
    LLMConfig,
    OutfitVariant,
    OutlineVersion,
    ProjectCharacter,
    ProjectScene,
    ScriptSection,
    ScriptSectionCharacter,
)
from backend.models.enums import (
    ApprovalStatus,
    ComicPageStatus,
    JobKind,
    JobLane,
    JobStatus,
    JobTargetType,
    LLMProvider,
    OutlineVersionStatus,
    PageScriptReviewStatus,
    PageScriptSource,
    ScriptPlanStatus,
    ScriptSectionWritingStatus,
)
from backend.repositories.comic_repository import ComicRepository
from backend.services.script_plan_service import ScriptPlanService
from backend.services.script_writing_service import ScriptWritingService
from backend.storage.memory import InMemoryObjectStore
from backend.tests.job_test_helpers import (
    run_script_planning_job,
    run_script_review_job,
    run_script_writing_job,
)


def _seed_llm(session, *, api_key: str = "test-stage7-key") -> LLMConfig:
    existing = session.scalar(select(LLMConfig).where(LLMConfig.is_active.is_(True)))
    if existing is not None:
        return existing
    config = LLMConfig(
        name="stage7-test-llm",
        provider=LLMProvider.OPENAI_COMPATIBLE,
        api_key=api_key,
        base_url="https://example.invalid/v1",
        model_names=["synthetic-model"],
        default_model="synthetic-model",
        is_active=True,
    )
    session.add(config)
    session.commit()
    return config


def _seed_project_with_outline_and_character(session, *, title: str = "Stage7测试项目"):
    _seed_llm(session)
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
    character = ProjectCharacter(
        project_id=project.id,
        character_key="alice",
        name="Alice",
        role="主角",
        appearance="短黑发、琥珀色眼睛",
        default_hairstyle="短发",
        default_clothing="深蓝风衣",
    )
    session.add_all([outline, character])
    session.commit()
    return project, outline, character


def _sample_ai_section_plan(
    *, section_no: int = 1, page_start: int = 1, page_end: int = 2
) -> dict[str, Any]:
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
                "location_type": "室内",
                "environment_details": "固定木桌与书架",
                "color_palette": "暖木色",
                "negative_constraints": "",
                "reference_subject_key": None,
            }
        ],
        "characters": [
            {
                "character_key": "alice",
                "name": "Alice",
                "section_role": "主角",
                "current_hairstyle": "短发",
                "current_clothing": "深蓝风衣、白色衬衫",
                "current_accessories": "怀表",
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


def _sample_writer_page(
    *, section_no: int = 1, page_no: int = 1, summary: str | None = None
) -> dict[str, Any]:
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
        "clothing": "深蓝风衣",
        "scene": "书房",
        "composition": "中景",
        "character_action": "翻阅笔记本",
        "dialogue": f"第 {page_no} 页对白",
    }


def _seed_confirmed_two_page_script(
    session,
    *,
    seed_page_scripts: bool = False,
    section_status: ScriptSectionWritingStatus = ScriptSectionWritingStatus.PENDING,
):
    project, outline, character = _seed_project_with_outline_and_character(session)
    scene = ProjectScene(
        project_id=project.id,
        scene_key="room_a",
        name="书房",
        environment_details="固定木桌与书架",
        status=ApprovalStatus.APPROVED,
    )
    script = ComicScript(
        project_id=project.id,
        outline_version_id=outline.id,
        title="双页剧本",
        total_pages=2,
        plan_status=ScriptPlanStatus.CONFIRMED,
        plan_confirmed_at=datetime.now(timezone.utc),
    )
    session.add_all([scene, script])
    session.flush()

    section = ScriptSection(
        script_id=script.id,
        section_no=1,
        page_start=1,
        page_end=2,
        title="第 1 段",
        description="测试分段剧情",
        writing_status=section_status,
    )
    section.scenes.append(scene)
    session.add(section)
    session.flush()

    sec_char = ScriptSectionCharacter(
        section_id=section.id,
        character_id=character.id,
        section_role="主角",
        current_hairstyle="短发",
        current_clothing="深蓝风衣",
        current_state="警觉",
        emotion="专注",
    )
    session.add(sec_char)
    session.flush()

    pages: list[ComicPage] = []
    for pno in (1, 2):
        page = ComicPage(
            project_id=project.id,
            script_id=script.id,
            section_id=section.id,
            page_no=pno,
            planned_scene_id=scene.id,
            plan_beat=f"第 {pno} 页核心节拍",
            plan_version=1,
            scene_id=scene.id if seed_page_scripts else None,
            summary=f"初始第 {pno} 页摘要" if seed_page_scripts else None,
            characters="Alice" if seed_page_scripts else None,
            clothing="深蓝风衣" if seed_page_scripts else None,
            scene="书房" if seed_page_scripts else None,
            composition="中景" if seed_page_scripts else None,
            character_action="站立" if seed_page_scripts else None,
            dialogue="无" if seed_page_scripts else None,
            scene_conditions=(
                {
                    "time_of_day": "day",
                    "weather": "clear",
                    "lighting": "daylight",
                    "atmosphere": "calm",
                }
                if seed_page_scripts
                else None
            ),
            status=(
                ComicPageStatus.SCRIPT_READY
                if seed_page_scripts
                else ComicPageStatus.PLANNED
            ),
            script_source=PageScriptSource.GENERATED,
            script_plan_version=1 if seed_page_scripts else None,
            script_review_status=PageScriptReviewStatus.UNREVIEWED,
        )
        if seed_page_scripts:
            page.visual_characters = [sec_char]
        session.add(page)
        session.flush()
        pages.append(page)
    session.commit()
    return project, outline, character, script, section, scene, sec_char, pages


@pytest.fixture
def api_client(db_session):
    """构造挂载测试数据库的 FastAPI Client；禁用后台自跑以便精确断言提交与排队态。"""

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


@pytest.mark.asyncio
async def test_two_step_script_lifecycle_plan_confirm_outfits_unlock_and_plan_outdated(
    db_session, api_client, monkeypatch
):
    """完整验证 Step 1(建剧本/生成规划/保存/确认派生服装/解锁) 与 Step 2(写稿后改规划触发 plan_outdated)。"""

    client, runtime = api_client
    secret_key = "sk-stage7-must-never-leak-into-job-params"
    _seed_llm(db_session, api_key=secret_key)
    project, outline, character = _seed_project_with_outline_and_character(db_session)

    # 1. 创建剧本容器
    created = client.post(
        f"/api/projects/{project.id}/scripts",
        json={
            "outline_version_id": outline.id,
            "title": "两步流程剧本",
            "total_pages": 2,
            "user_requirement": "紧凑节奏",
        },
    )
    assert created.status_code == 201, created.text
    script_id = created.json()["id"]
    assert created.json()["plan_status"] == ScriptPlanStatus.EMPTY.value

    # 未确认规划前禁止发起 Step 2 写稿
    write_before_confirm = client.post(f"/api/scripts/{script_id}/write", json={})
    assert write_before_confirm.status_code == 409
    assert write_before_confirm.json()["detail"]["code"] == "script.plan_not_confirmed"

    # 旧路由均已移除
    assert client.post("/api/scripts/batch", json={}).status_code in {404, 405}
    assert client.post("/api/scripts/pages/generate", json={}).status_code in {404, 405}
    assert client.post("/api/scripts/batch/stream", json={}).status_code in {404, 405}

    # 2. 提交 Step 1 分段规划 Job (202)，校验 job.params 不含密钥
    plan_res = client.post(
        f"/api/scripts/{script_id}/plan/generate",
        json={"user_requirement": "强调悬疑感"},
    )
    assert plan_res.status_code == 202, plan_res.text
    plan_job_id = plan_res.json()["job"]["id"]
    assert plan_res.json()["job"]["kind"] == JobKind.SCRIPT_PLANNING.value
    assert plan_res.json()["job"]["target_type"] == JobTargetType.COMIC_SCRIPT.value
    assert plan_res.json()["job"]["target_id"] == script_id
    assert JobLane.LLM in runtime.woken
    job_row = JobRepository(db_session).get_job(plan_job_id)
    assert job_row is not None and secret_key not in str(job_row.params)

    class Planner:
        async def generate_section_plan(self, **kwargs):
            return [_sample_ai_section_plan(section_no=1, page_start=1, page_end=2)]

    monkeypatch.setattr(
        "backend.services.script_plan_service.ScriptPlanningAgent", lambda **_kw: Planner()
    )
    final_plan_job, plan_events = await run_script_planning_job(db_session, plan_job_id)
    assert final_plan_job.status == JobStatus.SUCCEEDED
    assert any(
        e.type == "progress" and e.data.get("kind") == "plan_ready" for e in plan_events
    )

    # 规划完成后 plan_status=draft，场景落为 ProjectScene(DRAFT)
    script_after_plan = client.get(f"/api/scripts/{script_id}").json()
    assert script_after_plan["plan_status"] == ScriptPlanStatus.DRAFT.value
    assert script_after_plan["section_count"] == 1
    sections = client.get(f"/api/scripts/{script_id}/sections").json()["items"]
    assert len(sections) == 1
    scene_id = sections[0]["scenes"][0]["id"]

    # 3. 确认规划 -> plan_status=confirmed 且即时派生 OutfitVariant 草稿
    confirm_res = client.post(f"/api/scripts/{script_id}/plan/confirm")
    assert confirm_res.status_code == 200, confirm_res.text
    confirm_body = confirm_res.json()
    assert confirm_body["script"]["plan_status"] == ScriptPlanStatus.CONFIRMED.value
    assert confirm_body["created_outfits"] == 1
    outfits = db_session.scalars(
        select(OutfitVariant).where(OutfitVariant.character_id == character.id)
    ).all()
    assert len(outfits) == 1

    # 4. Step 2 写稿完成两页
    class Writer:
        async def generate_page(self, *, target_page_no, **_kw):
            return [_sample_writer_page(section_no=1, page_no=target_page_no)]

    class Supervisor:
        @staticmethod
        def review_input_fingerprint(**kwargs):
            return f"fp-{kwargs['page']['page_no']}"

        async def review_section_pages(self, *, pages, **_kw):
            return {
                "passed": True,
                "reviews": [
                    {"page_no": p["page_no"], "passed": True, "summary": "ok"}
                    for p in pages
                ],
            }

    monkeypatch.setattr(
        "backend.services.script_writing_service.PageScriptWriterAgent", lambda **_kw: Writer()
    )
    monkeypatch.setattr(
        "backend.services.script_writing_service.ScriptSupervisorAgent",
        lambda **_kw: Supervisor(),
    )

    write_res = client.post(f"/api/scripts/{script_id}/write", json={})
    assert write_res.status_code == 202
    write_job, _ = await run_script_writing_job(db_session, write_res.json()["job"]["id"])
    assert write_job.status == JobStatus.SUCCEEDED
    pages_before = client.get(f"/api/scripts/{script_id}/pages").json()["items"]
    assert all(p["plan_outdated"] is False for p in pages_before)

    # 5. 解锁规划并修改第 1 页 plan_beat -> 保留已有脚本，但第 1 页 plan_outdated=True
    unlock_res = client.post(f"/api/scripts/{script_id}/plan/unlock")
    assert unlock_res.status_code == 200
    assert unlock_res.json()["plan_status"] == ScriptPlanStatus.DRAFT.value

    save_res = client.put(
        f"/api/scripts/{script_id}/plan",
        json={
            "total_pages": 2,
            "sections": [
                {
                    "id": sections[0]["id"],
                    "section_no": 1,
                    "page_start": 1,
                    "page_end": 2,
                    "title": "第 1 段（改写）",
                    "description": "调整第 1 页节拍",
                    "scene_ids": [scene_id],
                    "characters": [
                        {
                            "character_id": character.id,
                            "section_role": "主角",
                            "current_hairstyle": "短发",
                            "current_clothing": "深蓝风衣、白色衬衫",
                            "current_accessories": "怀表",
                            "current_state": "警觉",
                            "emotion": "专注",
                            "temporary_changes": "无",
                            "negative_constraints": "不要改变发型",
                        }
                    ],
                    "page_plans": [
                        {
                            "page_no": 1,
                            "planned_scene_id": scene_id,
                            "plan_beat": "全新的第 1 页开场节拍",
                        },
                        {
                            "page_no": 2,
                            "planned_scene_id": scene_id,
                            "plan_beat": "第 2 页核心节拍",
                        },
                    ],
                }
            ],
        },
    )
    assert save_res.status_code == 200, save_res.text
    pages_after = {
        p["page_no"]: p for p in client.get(f"/api/scripts/{script_id}/pages").json()["items"]
    }
    assert pages_after[1]["summary"] == "AI 生成第 1 页摘要"
    assert pages_after[1]["plan_version"] == 2
    assert pages_after[1]["script_plan_version"] == 1
    assert pages_after[1]["plan_outdated"] is True
    assert pages_after[2]["plan_outdated"] is False


def test_planning_writing_and_review_share_active_script_lock_409(db_session, api_client):
    """同一 ComicScript 上的规划、写稿、复审共享互斥锁，活跃期跨操作提交均返回 409。"""

    client, _runtime = api_client
    _project, _outline, _char, script, _sec, _scene, _sc, _pages = (
        _seed_confirmed_two_page_script(db_session, seed_page_scripts=True)
    )

    res_write = client.post(f"/api/scripts/{script.id}/write", json={})
    assert res_write.status_code == 202
    write_job_id = res_write.json()["job"]["id"]

    # 活跃写稿期间：再发起写稿、规划、复审均被 409 script.edit_running 拦下
    for path in (
        f"/api/scripts/{script.id}/write",
        f"/api/scripts/{script.id}/plan/generate",
        f"/api/scripts/{script.id}/review",
    ):
        resp = client.post(path, json={})
        assert resp.status_code == 409, resp.text
        assert resp.json()["detail"]["code"] == "script.edit_running"

    # 暂停释放后，允许发起复审；复审活跃期间再发起复审/写稿/规划同样 409
    JobRepository(db_session).request_suspend(write_job_id)
    res_rev = client.post(f"/api/scripts/{script.id}/review", json={})
    assert res_rev.status_code == 202
    assert client.post(f"/api/scripts/{script.id}/review", json={}).status_code == 409
    assert client.post(f"/api/scripts/{script.id}/write", json={}).status_code == 409


@pytest.mark.parametrize(
    "job_kind",
    [JobKind.SCRIPT_PLANNING, JobKind.SCRIPT_WRITING, JobKind.SCRIPT_REVIEW],
)
@pytest.mark.parametrize("job_status", [JobStatus.QUEUED, JobStatus.RUNNING])
def test_active_job_edit_lock_rejects_all_manual_mutations_with_409(
    db_session, api_client, job_kind, job_status
):
    client, _runtime = api_client
    project, _outline, character, script, section, scene, sec_char, pages = (
        _seed_confirmed_two_page_script(db_session, seed_page_scripts=True)
    )
    job = JobRepository(db_session).create_job(
        kind=job_kind,
        lane=JobLane.LLM,
        project_id=project.id,
        target_type=JobTargetType.COMIC_SCRIPT.value,
        target_id=script.id,
        params={"script_id": script.id},
    )
    if job_status == JobStatus.RUNNING:
        JobRepository(db_session).claim_next(
            JobLane.LLM, owner_id="test", lease_seconds=30.0
        )

    manual_page_body = {
        "scene_id": scene.id,
        "section_character_ids": [sec_char.id],
        "scene_conditions": {
            "time_of_day": "night",
            "weather": "rain",
            "lighting": "dim",
            "atmosphere": "tense",
        },
        "summary": "人工尝试修改摘要",
        "characters": "Alice",
        "clothing": "深蓝风衣",
        "scene": "书房",
        "composition": "特写",
        "character_action": "回头",
        "dialogue": "有人来了。",
    }
    plan_body = {
        "total_pages": 2,
        "sections": [
            {
                "id": section.id,
                "section_no": 1,
                "page_start": 1,
                "page_end": 2,
                "title": "第 1 段",
                "description": "描述",
                "scene_ids": [scene.id],
                "characters": [{"character_id": character.id}],
                "page_plans": [
                    {"page_no": 1, "planned_scene_id": scene.id, "plan_beat": "b1"},
                    {"page_no": 2, "planned_scene_id": scene.id, "plan_beat": "b2"},
                ],
            }
        ],
    }

    responses = [
        client.put(f"/api/scripts/{script.id}", json={"title": "改名"}),
        client.delete(f"/api/scripts/{script.id}"),
        client.put(f"/api/scripts/{script.id}/plan", json=plan_body),
        client.post(f"/api/scripts/{script.id}/plan/confirm"),
        client.post(f"/api/scripts/{script.id}/plan/unlock"),
        client.put(f"/api/scripts/pages/{pages[0].id}", json=manual_page_body),
        client.delete(f"/api/scripts/pages/{pages[0].id}/script"),
    ]
    for resp in responses:
        assert resp.status_code == 409, resp.text
        assert resp.json()["detail"]["code"] == "script.edit_running"

    # 释放活跃任务后即可正常编辑单页脚本
    if job_status == JobStatus.QUEUED:
        JobRepository(db_session).request_suspend(job.id)
    else:
        db_session.expire_all()
        running_job = JobRepository(db_session).get_job(job.id)
        assert running_job is not None
        JobRepository(db_session).finish_job(
            job.id, run_token=running_job.run_token, status=JobStatus.SUSPENDED
        )

    r_ok = client.put(f"/api/scripts/pages/{pages[0].id}", json=manual_page_body)
    assert r_ok.status_code == 200, r_ok.text
    assert r_ok.json()["script_source"] == PageScriptSource.MANUAL.value


@pytest.mark.asyncio
async def test_writing_scopes_single_page_selected_sections_and_full_script(
    db_session, monkeypatch
):
    """验证 Step 2 写稿粒度：单页(page_nos)、选定分段(section_ids)与整本补齐(跳过已通过页)。"""

    project, outline, character = _seed_project_with_outline_and_character(db_session)
    scene = ProjectScene(
        project_id=project.id,
        scene_key="room_a",
        name="书房",
        environment_details="固定木桌与书架",
        status=ApprovalStatus.APPROVED,
    )
    db_session.add(scene)
    db_session.commit()

    repo = ComicRepository(db_session)
    plan_service = ScriptPlanService(repo)
    writing_service = ScriptWritingService(repo)

    script = plan_service.create_script(
        project_id=project.id, outline_version_id=outline.id, title="三页两段", total_pages=3
    )
    script, sections = plan_service.save_manual_plan(
        script_id=script.id,
        total_pages=3,
        sections=[
            {
                "section_no": 1,
                "page_start": 1,
                "page_end": 2,
                "title": "段1",
                "description": "开端",
                "scene_ids": [scene.id],
                "characters": [{"character_id": character.id}],
                "page_plans": [
                    {"page_no": 1, "planned_scene_id": scene.id, "plan_beat": "b1"},
                    {"page_no": 2, "planned_scene_id": scene.id, "plan_beat": "b2"},
                ],
            },
            {
                "section_no": 2,
                "page_start": 3,
                "page_end": 3,
                "title": "段2",
                "description": "转折",
                "scene_ids": [scene.id],
                "characters": [{"character_id": character.id}],
                "page_plans": [
                    {"page_no": 3, "planned_scene_id": scene.id, "plan_beat": "b3"},
                ],
            },
        ],
    )
    plan_service.confirm_plan(script_id=script.id)
    sec1_id, sec2_id = sections[0].id, sections[1].id

    written: list[int] = []

    class Writer:
        async def generate_page(self, *, current_section, target_page_no, **_kw):
            written.append(target_page_no)
            return [
                _sample_writer_page(
                    section_no=current_section["section_no"], page_no=target_page_no
                )
            ]

    class Supervisor:
        @staticmethod
        def review_input_fingerprint(**kwargs):
            return f"fp-{kwargs['page']['page_no']}"

        async def review_section_pages(self, *, pages, **_kw):
            return {
                "passed": True,
                "reviews": [
                    {"page_no": p["page_no"], "passed": True, "summary": "ok"}
                    for p in pages
                ],
            }

    monkeypatch.setattr(
        "backend.services.script_writing_service.PageScriptWriterAgent", lambda **_kw: Writer()
    )
    monkeypatch.setattr(
        "backend.services.script_writing_service.ScriptSupervisorAgent",
        lambda **_kw: Supervisor(),
    )

    # 1) 单页写作：只写第 2 页
    _, job_single = writing_service.submit_writing_job(script_id=script.id, page_nos=[2])
    j1, _ = await run_script_writing_job(db_session, job_single.id)
    assert j1.status == JobStatus.SUCCEEDED
    assert written == [2]

    # 2) 按选定分段写作：只写第 2 段（第 3 页）
    written.clear()
    _, job_sec = writing_service.submit_writing_job(
        script_id=script.id, section_ids=[sec2_id]
    )
    j2, _ = await run_script_writing_job(db_session, job_sec.id)
    assert j2.status == JobStatus.SUCCEEDED
    assert written == [3]

    # 3) 整本补齐：自动跳过已通过的第 2、3 页，只补写第 1 页
    written.clear()
    _, job_full = writing_service.submit_writing_job(script_id=script.id)
    j3, _ = await run_script_writing_job(db_session, job_full.id)
    assert j3.status == JobStatus.SUCCEEDED
    assert written == [1]

    # 4) overwrite_passed=True 重写指定第 1 段（第 1、2 页）
    written.clear()
    _, job_ow = writing_service.submit_writing_job(
        script_id=script.id, section_ids=[sec1_id], overwrite_passed=True
    )
    j4, _ = await run_script_writing_job(db_session, job_ow.id)
    assert j4.status == JobStatus.SUCCEEDED
    assert sorted(written) == [1, 2]


@pytest.mark.asyncio
async def test_manual_page_is_preserved_and_only_reviewed_on_writing_and_review_failure(
    db_session, monkeypatch
):
    """有内容的 manual 页写稿时只复审绝不被 Writer 覆盖；审查失败时只修订同段 AI 页。"""

    _project, _outline, _char, script, section, scene, sec_char, pages = (
        _seed_confirmed_two_page_script(db_session, seed_page_scripts=False)
    )
    repo = ComicRepository(db_session)
    service = ScriptWritingService(repo)

    manual_page = service.update_manual_page_script(
        page_id=pages[0].id,
        scene_id=scene.id,
        section_character_ids=[sec_char.id],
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
    page2_reviews = 0
    manual_should_pass = False

    class Writer:
        async def generate_page(self, *, target_page_no, is_revision, **_kw):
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
            return f"fp-{kwargs['page']['page_no']}-{kwargs['page']['summary']}-{manual_should_pass}"

        async def review_section_pages(self, *, pages, **_kw):
            nonlocal page2_reviews
            reviews = []
            for p in pages:
                reviewed_page_nos.append(p["page_no"])
                if p["page_no"] == 1:
                    reviews.append(
                        {
                            "page_no": 1,
                            "passed": manual_should_pass,
                            "summary": "ok" if manual_should_pass else "人工页需人工调整",
                            "revision_suggestions": (
                                [] if manual_should_pass else ["请人工补充细节"]
                            ),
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

    monkeypatch.setattr(
        "backend.services.script_writing_service.PageScriptWriterAgent", lambda **_kw: Writer()
    )
    monkeypatch.setattr(
        "backend.services.script_writing_service.ScriptSupervisorAgent",
        lambda **_kw: Supervisor(),
    )

    # 1) manual 页审失败时：Writer 只写了第 2 页初稿 + 第 2 页修订，从未碰第 1 页
    _, fail_job = service.submit_writing_job(script_id=script.id)
    final_fail, _ = await run_script_writing_job(db_session, fail_job.id)
    db_session.expire_all()
    pages_by_no = {p.page_no: p for p in repo.list_script_pages(script.id)}
    assert final_fail.status == JobStatus.FAILED
    assert final_fail.error_code == "script.section_generation_failed"
    assert written_page_nos == [2, 2]
    assert 1 in reviewed_page_nos
    assert pages_by_no[1].summary == "用户亲手撰写的第 1 页剧情"
    assert pages_by_no[1].dialogue == "绝不能覆盖这句台词。"
    assert pages_by_no[1].script_source == PageScriptSource.MANUAL
    assert pages_by_no[1].script_review_status == PageScriptReviewStatus.FAILED
    assert pages_by_no[2].script_review_status == PageScriptReviewStatus.PASSED

    # 2) 防御性落库守卫：直接 persist_generated_page 覆盖 manual 页被 409 拒绝
    with pytest.raises(AppError) as exc_info:
        service.persist_generated_page(
            script_id=script.id,
            section_id=section.id,
            page_payload=_sample_writer_page(section_no=1, page_no=1),
            commit=True,
        )
    assert exc_info.value.code == "script.manual_page_protected"
    assert exc_info.value.status_code == 409

    # 3) 再次运行并让 manual 页通过审查：仍不调用 Writer，manual 页保留原正文并转 PASSED
    written_page_nos.clear()
    manual_should_pass = True
    _, pass_job = service.submit_writing_job(script_id=script.id)
    final_pass, _ = await run_script_writing_job(db_session, pass_job.id)
    db_session.expire_all()
    assert final_pass.status == JobStatus.SUCCEEDED
    assert written_page_nos == []
    p1 = repo.get_script_page(script_id=script.id, page_no=1)
    assert p1 is not None and p1.script_review_status == PageScriptReviewStatus.PASSED
    assert p1.summary == "用户亲手撰写的第 1 页剧情"

    # 4) 清空人工脚本后 script_source 回到 generated，允许重新生成
    cleared = service.clear_page_script(page_id=pages[0].id)
    assert cleared.script_source == PageScriptSource.GENERATED
    assert cleared.summary is None


@pytest.mark.asyncio
async def test_atomic_plan_rollback_and_lease_fencing_for_planning_and_writing(
    db_session, monkeypatch
):
    """AI 规划任一步绑定非法整批回滚；规划与写稿失租后均禁止写入过期数据。"""

    project, outline, _char = _seed_project_with_outline_and_character(db_session)
    repo = ComicRepository(db_session)
    plan_service = ScriptPlanService(repo)
    script = plan_service.create_script(
        project_id=project.id, outline_version_id=outline.id, title="原子性验证", total_pages=4
    )

    sec1 = _sample_ai_section_plan(section_no=1, page_start=1, page_end=2)
    sec2 = _sample_ai_section_plan(section_no=2, page_start=3, page_end=4)
    sec2["scenes"][0]["scene_key"] = "room_b"
    sec2["scenes"][0]["reference_subject_key"] = "nonexistent_scene"
    for item in sec2["page_plan"]:
        item["scene_key"] = "room_b"

    with pytest.raises(AppError) as exc_info:
        plan_service.persist_ai_section_plan(
            script_id=script.id, normalized_sections=[sec1, sec2], commit=True
        )
    assert exc_info.value.code == "script.scene_binding_invalid"
    db_session.rollback()
    db_session.expire_all()
    assert repo.list_script_sections(script.id) == []
    assert repo.list_script_pages(script.id) == []

    # 写稿失租保护：watchdog 回收租约后旧 worker 绝不能写入页面
    _p2, _o2, _c2, script2, _sec2, _scene2, _sc2, _pages2 = (
        _seed_confirmed_two_page_script(db_session, seed_page_scripts=False)
    )
    writing_service = ScriptWritingService(repo)
    writer_entered = asyncio.Event()
    writer_release = asyncio.Event()

    class PausedWriter:
        async def generate_page(self, *, target_page_no, **_kw):
            writer_entered.set()
            await writer_release.wait()
            return [_sample_writer_page(section_no=1, page_no=target_page_no)]

    class NeverSupervisor:
        @staticmethod
        def review_input_fingerprint(**kwargs):
            return "fp"

        async def review_section_pages(self, **_kw):
            raise AssertionError("Stale worker must not reach Supervisor after lease loss")

    monkeypatch.setattr(
        "backend.services.script_writing_service.PageScriptWriterAgent",
        lambda **_kw: PausedWriter(),
    )
    monkeypatch.setattr(
        "backend.services.script_writing_service.ScriptSupervisorAgent",
        lambda **_kw: NeverSupervisor(),
    )

    _, job = writing_service.submit_writing_job(script_id=script2.id)
    run_task = asyncio.create_task(run_script_writing_job(db_session, job.id))
    await asyncio.wait_for(writer_entered.wait(), 5)

    db_session.expire_all()
    running_job = JobRepository(db_session).get_job(job.id)
    assert running_job is not None and running_job.run_token
    JobRepository(db_session).reconcile_expired_job(
        job.id,
        expected_run_token=running_job.run_token,
        now=datetime(2099, 1, 1, tzinfo=timezone.utc),
        on_interrupted=ScriptWritingHandler().reconcile_interrupted,
    )
    writer_release.set()
    final_job, _ = await asyncio.wait_for(run_task, 5)
    db_session.expire_all()
    assert final_job.status == JobStatus.SUSPENDED
    assert final_job.error_code == "job.interrupted"
    # 失租后旧 worker 未将任何页面正文写入数据库
    assert all(p.summary is None for p in repo.list_script_pages(script2.id))


def test_reconcile_interrupted_resets_in_flight_states_for_writing_and_review(db_session):
    """中断对账：写稿把 WRITING 分段转 FAILED、REVIEWING 页回 UNREVIEWED；复审仅回退 REVIEWING 页。"""

    project1, _o1, _c1, script1, sec1, _s1, _sc1, pages1 = (
        _seed_confirmed_two_page_script(
            db_session,
            seed_page_scripts=True,
            section_status=ScriptSectionWritingStatus.WRITING,
        )
    )
    repo = ComicRepository(db_session)
    repo.update_page_script_review_status(
        page_id=pages1[0].id, status=PageScriptReviewStatus.PASSED
    )
    repo.update_page_script_review_status(
        page_id=pages1[1].id, status=PageScriptReviewStatus.REVIEWING
    )
    write_job = JobRepository(db_session).create_job(
        kind=JobKind.SCRIPT_WRITING,
        lane=JobLane.LLM,
        project_id=project1.id,
        target_type=JobTargetType.COMIC_SCRIPT.value,
        target_id=script1.id,
        params={"script_id": script1.id},
    )

    ScriptWritingHandler().reconcile_interrupted(db_session, write_job)
    db_session.commit()
    db_session.expire_all()

    refreshed_sec1 = repo.get_script_section(sec1.id)
    refreshed_pages1 = {p.page_no: p for p in repo.list_script_pages(script1.id)}
    assert refreshed_sec1 is not None
    assert refreshed_sec1.writing_status == ScriptSectionWritingStatus.FAILED
    assert refreshed_pages1[1].script_review_status == PageScriptReviewStatus.PASSED
    assert refreshed_pages1[2].script_review_status == PageScriptReviewStatus.UNREVIEWED

    project2, _o2, _c2, script2, sec2, _s2, _sc2, pages2 = (
        _seed_confirmed_two_page_script(
            db_session,
            seed_page_scripts=True,
            section_status=ScriptSectionWritingStatus.COMPLETED,
        )
    )
    repo.update_page_script_review_status(
        page_id=pages2[0].id, status=PageScriptReviewStatus.PASSED
    )
    repo.update_page_script_review_status(
        page_id=pages2[1].id, status=PageScriptReviewStatus.REVIEWING
    )
    rev_job = JobRepository(db_session).create_job(
        kind=JobKind.SCRIPT_REVIEW,
        lane=JobLane.LLM,
        project_id=project2.id,
        target_type=JobTargetType.COMIC_SCRIPT.value,
        target_id=script2.id,
        params={"script_id": script2.id},
    )

    ScriptReviewHandler().reconcile_interrupted(db_session, rev_job)
    db_session.commit()
    db_session.expire_all()

    refreshed_sec2 = repo.get_script_section(sec2.id)
    refreshed_pages2 = {p.page_no: p for p in repo.list_script_pages(script2.id)}
    assert refreshed_sec2 is not None
    assert refreshed_sec2.writing_status == ScriptSectionWritingStatus.COMPLETED
    assert refreshed_pages2[1].script_review_status == PageScriptReviewStatus.PASSED
    assert refreshed_pages2[2].script_review_status == PageScriptReviewStatus.UNREVIEWED


@pytest.mark.asyncio
async def test_http_and_job_event_dto_field_parity_and_frozen_rules_snapshot(
    db_session, api_client, monkeypatch
):
    """验证 HTTP DTO 与 job_event 进度事件字段完全一致，以及冻结的 rules_snapshot 免疫排队期改库。"""

    from backend.repositories.script_review_rule_repository import ScriptReviewRuleRepository
    from backend.utils.script_review_rule_loader import default_script_review_rules

    client, _runtime = api_client
    rule_repo = ScriptReviewRuleRepository(db_session)
    all_enabled = list(default_script_review_rules().rules)
    all_disabled = [rule.model_copy(update={"enabled": False}) for rule in all_enabled]
    rule_repo.save([rule.model_dump(mode="json") for rule in all_enabled])

    _p, _o, _c, script, _sec, _scene, _sc, _pages = _seed_confirmed_two_page_script(
        db_session, seed_page_scripts=False
    )

    write_res = client.post(f"/api/scripts/{script.id}/write", json={})
    assert write_res.status_code == 202
    write_job_id = write_res.json()["job"]["id"]
    job_row = JobRepository(db_session).get_job(write_job_id)
    assert job_row is not None and len(job_row.params["rules"]) == len(all_enabled)

    # 排队期间把数据库规则全关，执行时仍须使用冻结的 8 条规则
    rule_repo.save([rule.model_dump(mode="json") for rule in all_disabled])
    observed_counts: list[int] = []

    class GenWriter:
        def __init__(self, *, rules_snapshot, **_kw):
            observed_counts.append(len(rules_snapshot.enabled))

        async def generate_page(self, *, target_page_no, **_kw):
            return [_sample_writer_page(section_no=1, page_no=target_page_no)]

    class GenSupervisor:
        def __init__(self, *, rules_snapshot, **_kw):
            observed_counts.append(len(rules_snapshot.enabled))

        @staticmethod
        def review_input_fingerprint(**kwargs):
            return f"fp-{kwargs['page']['page_no']}"

        async def review_section_pages(self, *, pages, **_kw):
            return {
                "passed": True,
                "reviews": [
                    {"page_no": p["page_no"], "passed": True, "summary": "ok"}
                    for p in pages
                ],
            }

    monkeypatch.setattr(
        "backend.services.script_writing_service.PageScriptWriterAgent", GenWriter
    )
    monkeypatch.setattr(
        "backend.services.script_writing_service.ScriptSupervisorAgent", GenSupervisor
    )

    final_job, events = await run_script_writing_job(db_session, write_job_id)
    assert final_job.status == JobStatus.SUCCEEDED
    assert observed_counts == [len(all_enabled), len(all_enabled)]

    http_pages = client.get(f"/api/scripts/{script.id}/pages").json()["items"]
    http_sections = client.get(f"/api/scripts/{script.id}/sections").json()["items"]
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
    ScriptPageResponse.model_validate(event_pages[-1])
    ScriptSectionResponse.model_validate(event_sections[-1])

    # 复审 Job 同样冻结 rules_snapshot
    rule_repo.save([rule.model_dump(mode="json") for rule in all_enabled])
    rev_res = client.post(f"/api/scripts/{script.id}/review", json={"page_nos": [1]})
    assert rev_res.status_code == 202
    rule_repo.save([rule.model_dump(mode="json") for rule in all_disabled])

    observed_rev_counts: list[int] = []

    class RevSupervisor:
        def __init__(self, *, rules_snapshot, **_kw):
            observed_rev_counts.append(len(rules_snapshot.enabled))

        async def review_section_pages(self, *, pages, **_kw):
            return {
                "passed": True,
                "reviews": [
                    {"page_no": p["page_no"], "passed": True, "summary": "ok"}
                    for p in pages
                ],
            }

    monkeypatch.setattr(
        "backend.services.script_writing_service.ScriptSupervisorAgent", RevSupervisor
    )
    final_rev, _ = await run_script_review_job(db_session, rev_res.json()["job"]["id"])
    assert final_rev.status == JobStatus.SUCCEEDED
    assert observed_rev_counts == [len(all_enabled)]


def test_real_job_runtime_lane_thread_two_step_plan_write_suspend_and_resume_sse(
    tmp_path, monkeypatch
):
    """使用真实 JobRuntime 端到端验证两步剧本流程：规划 -> 确认 -> 写稿暂停 SSE -> 续写完成。"""

    db_file = tmp_path / "stage7_real_runtime.sqlite3"
    engine = create_db_engine(f"sqlite:///{db_file.as_posix()}")
    Base.metadata.create_all(engine)
    session_factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

    with session_factory() as seed_db:
        project, outline, _char = _seed_project_with_outline_and_character(
            seed_db, title="RealRuntime测试"
        )
        project_id, outline_id = project.id, outline.id

    writer_entered = threading.Event()
    slow_writer = {"enabled": True}

    class Planner:
        async def generate_section_plan(self, **_kw):
            return [_sample_ai_section_plan(section_no=1, page_start=1, page_end=2)]

    class Writer:
        async def generate_page(self, *, target_page_no, **_kw):
            if slow_writer["enabled"]:
                writer_entered.set()
                await asyncio.Future()
            return [_sample_writer_page(section_no=1, page_no=target_page_no)]

    class Supervisor:
        @staticmethod
        def review_input_fingerprint(**kwargs):
            return f"fp-{kwargs['page']['page_no']}"

        async def review_section_pages(self, *, pages, **_kw):
            return {
                "passed": True,
                "reviews": [
                    {"page_no": p["page_no"], "passed": True, "summary": "ok"}
                    for p in pages
                ],
            }

    monkeypatch.setattr(
        "backend.services.script_plan_service.ScriptPlanningAgent", lambda **_kw: Planner()
    )
    monkeypatch.setattr(
        "backend.services.script_writing_service.PageScriptWriterAgent", lambda **_kw: Writer()
    )
    monkeypatch.setattr(
        "backend.services.script_writing_service.ScriptSupervisorAgent",
        lambda **_kw: Supervisor(),
    )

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
            r_script = client.post(
                f"/api/projects/{project_id}/scripts",
                json={"outline_version_id": outline_id, "total_pages": 2},
            )
            assert r_script.status_code == 201
            script_id = r_script.json()["id"]

            r_plan = client.post(f"/api/scripts/{script_id}/plan/generate", json={})
            assert r_plan.status_code == 202
            sse_plan = _parse_sse(client.get(f"/api/jobs/{r_plan.json()['job']['id']}/events").text)
            assert sse_plan[-1][0] == "done" and sse_plan[-1][1]["status"] == "succeeded"

            assert client.post(f"/api/scripts/{script_id}/plan/confirm").status_code == 200

            r_write1 = client.post(f"/api/scripts/{script_id}/write", json={})
            assert r_write1.status_code == 202
            job1_id = r_write1.json()["job"]["id"]
            assert writer_entered.wait(timeout=5.0), "LaneRunner did not reach Writer"
            assert client.post(f"/api/jobs/{job1_id}/suspend").status_code == 200

            sse1 = _parse_sse(client.get(f"/api/jobs/{job1_id}/events").text)
            assert sse1[-1][0] == "done" and sse1[-1][1]["status"] == "suspended"

            slow_writer["enabled"] = False
            r_write2 = client.post(f"/api/scripts/{script_id}/write", json={})
            assert r_write2.status_code == 202
            sse2 = _parse_sse(client.get(f"/api/jobs/{r_write2.json()['job']['id']}/events").text)
            assert sse2[-1][0] == "done" and sse2[-1][1]["status"] == "succeeded"

            r_pages = client.get(f"/api/scripts/{script_id}/pages")
            assert [p["page_no"] for p in r_pages.json()["items"]] == [1, 2]
            assert all(p["script_review_status"] == "passed" for p in r_pages.json()["items"])
    finally:
        runtime.stop()
        engine.dispose()
