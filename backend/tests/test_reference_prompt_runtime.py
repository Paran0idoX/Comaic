"""验证参考图单项异步预览与批量提示词准备后台 Job：并发上限、同主体串行、错误隔离、暂停与失租围栏。"""

from __future__ import annotations

import asyncio
from pathlib import Path
from threading import Event, current_thread
import time

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from backend.api import jobs as jobs_api
from backend.api import references as references_api
from backend.db.base import Base
from backend.db.engine import create_db_engine
from backend.db.session import get_session, get_session_factory
from backend.i18n.errors import AppError
from backend.jobs.handlers.reference_prompt_batch import ReferencePromptBatchHandler
from backend.jobs.models import BackgroundJob, JobEvent
from backend.jobs.registry import JobRegistry
from backend.jobs.repository import JobRepository
from backend.jobs.runner import JobRuntime, get_job_runtime
from backend.models.comic import (
    ComicProject,
    ConversationSession,
    ImageGenerationToolPreset,
    LLMConfig,
    OutlineCharacter,
    OutlineVersion,
    ReferenceVisualProfile,
)
from backend.models.enums import (
    ImageGenerationProvider,
    ImagePromptType,
    JobKind,
    JobLane,
    JobStatus,
    JobTargetType,
    LLMProvider,
    OutlineVersionStatus,
    SessionPurpose,
)
from backend.models.time import utc_now
from backend.services.references.profiles import ReferenceVisualProfileService
from backend.tests.test_reference_generation_service import reference_fixture  # noqa: F401
from backend.tests.test_reference_image_service import _selection, catalog_fixture  # noqa: F401


def _wait_for_terminal_job(factory, job_id: int, timeout: float = 10.0) -> tuple[BackgroundJob, list[JobEvent]]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with factory() as session:
            repo = JobRepository(session)
            job = repo.get_job(job_id)
            if job is not None and job.status in {
                JobStatus.SUCCEEDED,
                JobStatus.FAILED,
                JobStatus.SUSPENDED,
            }:
                events = repo.list_events(job_id, after_seq=0, limit=500)
                session.expunge_all()
                return job, events
        time.sleep(0.03)
    raise AssertionError(f"Job {job_id} did not reach terminal status within {timeout}s")


def _file_db(tmp_path: Path, name: str):
    db_path = tmp_path / name
    engine = create_db_engine(f"sqlite:///{db_path}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    return engine, factory


def test_preview_route_uses_isolated_short_sessions_and_caches_profiles(catalog_fixture):
    """单项预览在事件循环异步提炼、工作线程短会话读写；二次预览复用视觉摘要缓存。"""

    fixture = catalog_fixture
    sessions = []
    factory = sessionmaker(bind=fixture["session"].bind)

    def session_factory():
        session = factory()
        sessions.append((current_thread().name, session))
        return session

    app = FastAPI()
    app.include_router(references_api.router)
    app.dependency_overrides[get_session_factory] = lambda: session_factory

    with TestClient(app) as client:
        payload = {key: value for key, value in _selection(fixture).items() if key != "project_id"}
        first = client.post(
            f"/api/references/projects/{fixture['project'].id}/prompt-preview",
            json=payload,
        )
        assert first.status_code == 200
        second = client.post(
            f"/api/references/projects/{fixture['project'].id}/prompt-preview",
            json=payload,
        )
        assert second.status_code == 200

    # 首次经历 plan + finalize 两段短会话，二次命中缓存仅需一段短会话；每次均独立会话且无遗留事务。
    assert len(sessions) == 3
    assert len({id(session) for _, session in sessions}) == 3
    assert all(not session.in_transaction() for _, session in sessions)
    assert len(fixture["agent_calls"]) == 1


def test_batch_preview_api_validates_synchronously_returns_202_and_rejects_active_conflict(
    catalog_fixture,
):
    """批量提示词准备同步校验项目与去重规则，返回 202 { job }，同项目并发提交返回 409。"""

    fixture = catalog_fixture
    factory = sessionmaker(bind=fixture["session"].bind, autoflush=False, expire_on_commit=False)
    woken: list[JobLane] = []

    class StubRuntime:
        def wake_lane(self, lane: JobLane) -> None:
            woken.append(lane)

    def _override_session():
        with factory() as session:
            yield session

    app = FastAPI()
    app.include_router(references_api.router)
    app.dependency_overrides[get_session] = _override_session
    app.dependency_overrides[get_job_runtime] = lambda: StubRuntime()

    base_item = {
        key: value
        for key, value in _selection(fixture).items()
        if key != "project_id"
    }
    base_item["roles"] = ["identity_face"]

    with TestClient(app) as client:
        project_id = fixture["project"].id
        assert (
            client.post(
                f"/api/references/projects/{project_id}/prompt-preview/batch",
                json={"items": []},
            ).status_code
            == 422
        )
        assert (
            client.post(
                f"/api/references/projects/{project_id}/prompt-preview/batch",
                json={"items": [base_item, base_item]},
            ).status_code
            == 422
        )
        missing = client.post(
            "/api/references/projects/999999/prompt-preview/batch",
            json={"items": [base_item]},
        )
        assert missing.status_code == 404
        assert missing.json()["detail"]["code"] == "project.not_found"

        created = client.post(
            f"/api/references/projects/{project_id}/prompt-preview/batch",
            json={"items": [base_item]},
        )
        assert created.status_code == 202
        body = created.json()
        assert set(body) == {"job"}
        assert body["job"]["kind"] == JobKind.REFERENCE_PROMPT_BATCH.value
        assert body["job"]["lane"] == JobLane.LLM.value
        assert body["job"]["target_type"] == JobTargetType.COMIC_PROJECT.value
        assert body["job"]["target_id"] == project_id
        assert body["job"]["status"] == JobStatus.QUEUED.value
        assert woken == [JobLane.LLM]

        conflict = client.post(
            f"/api/references/projects/{project_id}/prompt-preview/batch",
            json={"items": [base_item]},
        )
        assert conflict.status_code == 409
        assert conflict.json()["detail"]["code"] == "job.already_active"


def test_reference_prompt_batch_handler_bounded_concurrency_and_isolated_item_errors(
    tmp_path: Path,
    monkeypatch,
):
    """后台批处理遵循 5 并发上限、补位调度与单项错误隔离，且事件只写稳定错误码。"""

    engine, factory = _file_db(tmp_path, "prompt_batch_concurrency.sqlite3")
    with factory() as session:
        project = ComicProject(title="并发批次")
        session.add(project)
        session.commit()
        project_id = project.id

    active = 0
    peak = 0
    started: list[int] = []

    async def fake_prepare_single(self, ctx, *, project_id: int, item):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        started.append(item.entity_id)
        try:
            await asyncio.sleep(0.05 if item.entity_id == 1 else 0.015)
            if item.entity_id == 2:
                raise AppError("reference.owner_invalid", status_code=422)
            return {
                "entity_type": item.entity_type.value,
                "entity_id": item.entity_id,
                "reference_subject_id": item.reference_subject_id,
                "outfit_variant_id": item.outfit_variant_id,
                "subject_name": f"Char {item.entity_id}",
                "tool_preset_id": item.tool_preset_id,
                "prompt_type": "natural_language",
                "selected_roles": [role.value for role in item.roles],
                "source_asset_ids": [],
                "prompts": {"identity_face": {"positive": f"Char {item.entity_id}.", "negative": ""}},
                "canvas_asset_id": None,
                "warnings": [],
                "sizes": {},
                "visual_profiles": [],
            }
        finally:
            active -= 1

    monkeypatch.setattr(ReferencePromptBatchHandler, "_prepare_single_item", fake_prepare_single)

    registry = JobRegistry()
    registry.register(ReferencePromptBatchHandler())
    runtime = JobRuntime(
        session_factory=factory,
        registry=registry,
        poll_interval_seconds=0.05,
        reconcile_interval_seconds=60.0,
    )
    runtime.start()
    try:
        items = [
            {
                "entity_type": "character",
                "entity_id": index + 1,
                "tool_preset_id": 1,
                "roles": ["identity_face"],
            }
            for index in range(8)
        ]
        with factory() as session:
            job = JobRepository(session).create_job(
                kind=JobKind.REFERENCE_PROMPT_BATCH,
                lane=JobLane.LLM,
                project_id=project_id,
                target_type=JobTargetType.COMIC_PROJECT.value,
                target_id=project_id,
                params={"project_id": project_id, "items": items, "concurrency": 5},
            )
            job_id = job.id
        runtime.wake_lane(JobLane.LLM)

        finished, events = _wait_for_terminal_job(factory, job_id)
        assert finished.status == JobStatus.FAILED
        assert finished.error_code == "reference.owner_invalid"
        assert peak <= 5 and peak >= 2 and active == 0
        assert len(started) == 8

        progress_events = [event.data for event in events if event.type == "progress"]
        assert progress_events[0]["kind"] == "accepted"
        assert progress_events[0]["total"] == 8
        assert progress_events[0]["concurrency"] == 5

        item_events = [item for item in progress_events if item.get("kind") == "item"]
        assert len([item for item in item_events if item["status"] == "running"]) == 8
        assert len([item for item in item_events if item["status"] == "succeeded"]) == 7
        failed_items = [item for item in item_events if item["status"] == "failed"]
        assert len(failed_items) == 1
        assert failed_items[0]["index"] == 1
        assert failed_items[0]["error_code"] == "reference.owner_invalid"
        assert "message" not in failed_items[0]

        for index in range(8):
            states = [item["status"] for item in item_events if item["index"] == index]
            assert states[0] == "running" and len(states) == 2
    finally:
        runtime.stop()
        engine.dispose()


def test_multi_outfit_batch_serializes_shared_owner_without_starving_other_owners(
    tmp_path: Path,
    monkeypatch,
):
    """同人物多造型串行防重复提炼，且不阻塞其它人物使用剩余并发槽位。"""

    engine, factory = _file_db(tmp_path, "prompt_batch_owner_lock.sqlite3")
    with factory() as session:
        project = ComicProject(title="多造型串行")
        session.add(project)
        session.commit()
        project_id = project.id

    active_by_owner: dict[int, int] = {}
    overlaps: list[int] = []
    char2_ran_while_char1_busy = False
    state_events: dict[str, asyncio.Event] = {}
    char1_held = False

    async def fake_prepare_single(self, ctx, *, project_id: int, item):
        nonlocal char2_ran_while_char1_busy, char1_held
        if not state_events:
            state_events["char1_active"] = asyncio.Event()
            state_events["char2_seen"] = asyncio.Event()
        owner_id = int(item.entity_id)
        active_by_owner[owner_id] = active_by_owner.get(owner_id, 0) + 1
        if active_by_owner[owner_id] > 1:
            overlaps.append(owner_id)
        try:
            if owner_id == 1 and not char1_held:
                char1_held = True
                state_events["char1_active"].set()
                await asyncio.wait_for(state_events["char2_seen"].wait(), timeout=5.0)
            elif owner_id == 2:
                await asyncio.wait_for(state_events["char1_active"].wait(), timeout=5.0)
                if active_by_owner.get(1, 0) >= 1:
                    char2_ran_while_char1_busy = True
                state_events["char2_seen"].set()
            else:
                await asyncio.sleep(0.005)
            return {
                "entity_type": "character",
                "entity_id": owner_id,
                "outfit_variant_id": item.outfit_variant_id,
                "prompts": {},
                "visual_profiles": [],
            }
        finally:
            active_by_owner[owner_id] -= 1

    monkeypatch.setattr(ReferencePromptBatchHandler, "_prepare_single_item", fake_prepare_single)

    registry = JobRegistry()
    registry.register(ReferencePromptBatchHandler())
    runtime = JobRuntime(
        session_factory=factory,
        registry=registry,
        poll_interval_seconds=0.05,
        reconcile_interval_seconds=60.0,
    )
    runtime.start()
    try:
        base = {"entity_type": "character", "entity_id": 1, "tool_preset_id": 1}
        items = [
            {**base, "roles": ["identity_face"]},
            *[
                {**base, "outfit_variant_id": index + 1, "roles": ["identity_full_body", "identity_back"]}
                for index in range(6)
            ],
            {**base, "entity_id": 2, "roles": ["identity_face"]},
        ]
        with factory() as session:
            job = JobRepository(session).create_job(
                kind=JobKind.REFERENCE_PROMPT_BATCH,
                lane=JobLane.LLM,
                project_id=project_id,
                target_type=JobTargetType.COMIC_PROJECT.value,
                target_id=project_id,
                params={"project_id": project_id, "items": items, "concurrency": 5},
            )
            job_id = job.id
        runtime.wake_lane(JobLane.LLM)

        finished, events = _wait_for_terminal_job(factory, job_id)
        assert finished.status == JobStatus.SUCCEEDED
        assert overlaps == []
        assert char2_ran_while_char1_busy is True
        status_events = [event.data for event in events if event.type == "status"]
        assert status_events[-1]["result"]["completed"] == 8
        assert status_events[-1]["result"]["failed"] == 0
    finally:
        runtime.stop()
        engine.dispose()


def test_reference_prompt_batch_cooperative_cancel_and_lease_fencing(
    tmp_path: Path,
    monkeypatch,
):
    """验证协作暂停即时中止排队与进行中项，且失租后写库围栏阻止落库摘要。"""

    engine, factory = _file_db(tmp_path, "prompt_batch_cancel_fence.sqlite3")
    with factory() as session:
        project = ComicProject(title="暂停与失租围栏")
        session.add(project)
        session.flush()
        conv = ConversationSession(
            project_id=project.id,
            thread_id="prompt-batch-cancel-thread",
            purpose=SessionPurpose.OUTLINE,
        )
        session.add(conv)
        session.flush()
        outline = OutlineVersion(
            project_id=project.id,
            session_id=conv.id,
            version_no=1,
            content="雾港侦探故事",
            status=OutlineVersionStatus.ACTIVE,
            confirmed_at=utc_now(),
        )
        session.add(outline)
        session.flush()
        character = OutlineCharacter(
            outline_version_id=outline.id,
            character_key="lin",
            name="林",
            role="主角",
            background="调查员",
            appearance="短黑发，琥珀色眼睛，高瘦",
            negative_constraints="不要圆框眼镜",
            default_hairstyle="利落短发",
            default_clothing="深蓝长风衣",
            default_accessories="黄铜怀表",
            default_color_palette="深蓝、暖灰",
        )
        second_character = OutlineCharacter(
            outline_version_id=outline.id,
            character_key="chen",
            name="陈",
            role="配角",
            background="记者",
            appearance="棕色卷发，浅灰眼睛",
            negative_constraints="",
            default_hairstyle="齐肩卷发",
            default_clothing="卡其夹克",
            default_accessories="笔记本",
            default_color_palette="卡其、米白",
        )
        tool = ImageGenerationToolPreset(
            name="ComfyUI Prompt Batch Test",
            provider=ImageGenerationProvider.COMFYUI,
            prompt_type=ImagePromptType.NATURAL_LANGUAGE,
            comfy_base_url="http://127.0.0.1:8188",
            workflow={"1": {"class_type": "CLIPTextEncode", "inputs": {"text": ""}}},
            bindings={
                "bindings": [
                    {"source": "prompt.positive", "node_id": "1", "input_name": "text"},
                ]
            },
            capabilities={"features": ["txt2img"]},
            is_default=True,
        )
        llm_config = LLMConfig(
            name="Test LLM",
            provider=LLMProvider.OPENAI_COMPATIBLE,
            base_url="http://127.0.0.1:9999/v1",
            api_key="test-key",
            model_names=["test-model"],
            default_model="test-model",
            is_active=True,
        )
        session.add_all([character, second_character, tool, llm_config])
        session.commit()
        project_id = project.id
        character_id = character.id
        second_character_id = second_character.id
        tool_id = tool.id

    # 1) 协作暂停：在提取期间发出 suspend_job，Job 立即转 suspended 且不落库。
    entered = Event()

    async def slow_extract(missing, cached, *, llm_config=None, system_prompt=None, agent_factory=None, output_language=None):
        entered.set()
        await asyncio.get_running_loop().create_future()
        raise AssertionError("Should have been cancelled before resuming")

    monkeypatch.setattr(ReferenceVisualProfileService, "extract_profiles", staticmethod(slow_extract))

    registry = JobRegistry()
    registry.register(ReferencePromptBatchHandler())
    runtime = JobRuntime(
        session_factory=factory,
        registry=registry,
        poll_interval_seconds=0.05,
        reconcile_interval_seconds=60.0,
    )
    runtime.start()
    try:
        items = [
            {
                "entity_type": "character",
                "entity_id": character_id,
                "tool_preset_id": tool_id,
                "roles": ["identity_face"],
            },
            {
                "entity_type": "character",
                "entity_id": second_character_id,
                "tool_preset_id": tool_id,
                "roles": ["identity_face"],
            },
        ]
        with factory() as session:
            job = JobRepository(session).create_job(
                kind=JobKind.REFERENCE_PROMPT_BATCH,
                lane=JobLane.LLM,
                project_id=project_id,
                target_type=JobTargetType.COMIC_PROJECT.value,
                target_id=project_id,
                params={"project_id": project_id, "items": items, "concurrency": 1},
            )
            job_id = job.id
        runtime.wake_lane(JobLane.LLM)

        assert entered.wait(timeout=5.0)

        with factory() as session:
            runtime.suspend_job(session, job_id)

        finished, _ = _wait_for_terminal_job(factory, job_id)
        assert finished.status == JobStatus.SUSPENDED
        with factory() as session:
            assert session.scalars(select(ReferenceVisualProfile)).all() == []

        # 2) 失租围栏：模拟提取完成前租约被其他实例抢占/失效，finalize 必须拒绝写库。
        from backend.tests.reference_visual_fakes import FakeVisualAgent

        async def lease_losing_extract(missing, cached, *, llm_config=None, system_prompt=None, agent_factory=None, output_language=None):
            result = await FakeVisualAgent().extract(missing, cached)
            with factory() as other:
                running = other.scalar(
                    select(BackgroundJob)
                    .where(BackgroundJob.kind == JobKind.REFERENCE_PROMPT_BATCH)
                    .order_by(BackgroundJob.id.desc())
                )
                assert running is not None
                running.run_token = "stolen-run-token"
                running.status = JobStatus.SUSPENDED
                running.active_key = None
                other.commit()
            return result

        monkeypatch.setattr(
            ReferenceVisualProfileService,
            "extract_profiles",
            staticmethod(lease_losing_extract),
        )
        with factory() as session:
            fenced_job = JobRepository(session).create_job(
                kind=JobKind.REFERENCE_PROMPT_BATCH,
                lane=JobLane.LLM,
                project_id=project_id,
                target_type=JobTargetType.COMIC_PROJECT.value,
                target_id=project_id,
                params={"project_id": project_id, "items": items[:1], "concurrency": 1},
            )
            fenced_job_id = fenced_job.id
        runtime.wake_lane(JobLane.LLM)

        # 等待 worker 因失租退出并确认数据库未写入任何 ReferenceVisualProfile。
        fenced_finished, _ = _wait_for_terminal_job(factory, fenced_job_id)
        assert fenced_finished.status == JobStatus.SUSPENDED
        time.sleep(0.1)
        with factory() as session:
            assert session.scalars(select(ReferenceVisualProfile)).all() == []
    finally:
        runtime.stop()
        engine.dispose()
