"""使用临时数据库验证大纲角色提取落库、流式对话入队 outline_snapshot 后台 Job、断连韧性与租约围栏。"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import time

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.api.outline import outline_version_to_response, router as outline_router
from backend.db.base import Base
from backend.db.engine import create_db_engine
from backend.db.session import get_session, get_session_factory
from backend.i18n.errors import AppError, error_payload, http_exception
from backend.jobs.handlers.outline_snapshot import OutlineSnapshotHandler
from backend.jobs.models import BackgroundJob, JobEvent
from backend.jobs.registry import JobRegistry
from backend.jobs.repository import JobRepository
from backend.jobs.runner import JobRuntime, get_job_runtime
from backend.models.comic import OutlineCharacter, OutlineVersion, ReferenceSubject
from backend.models.enums import (
    JobKind,
    JobLane,
    JobStatus,
    JobTargetType,
    OutlineVersionStatus,
)
from backend.repositories.comic_repository import ComicRepository
from backend.services.outline_service import OutlineService
from backend.tests.test_outline_character_agent import (
    candidate,
    character_settings,
    invalid_entities,
    make_agent,
)


@pytest.fixture
def context():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    with factory() as session:
        repository = ComicRepository(session)
        project = repository.create_project(title="分类验证")
        service = OutlineService(repository)
        business_session = service.create_outline_session(project_id=project.id)
        yield session, factory, repository, service, business_session
    engine.dispose()


def _wait_for_job(factory, job_id: int, timeout: float = 10.0) -> tuple[BackgroundJob, list[JobEvent]]:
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
    raise AssertionError(f"Job {job_id} did not finish within {timeout}s")


def _parse_sse_frames(text: str) -> list[tuple[str, dict]]:
    frames: list[tuple[str, dict]] = []
    for block in text.replace("\r\n", "\n").split("\n\n"):
        if not block.strip():
            continue
        event_name = "message"
        data_lines: list[str] = []
        for line in block.splitlines():
            if line.startswith(":"):
                continue
            if line.startswith("event:"):
                event_name = line[6:].strip()
            elif line.startswith("data:"):
                data_lines.append(line[5:].lstrip())
        if data_lines:
            frames.append((event_name, json.loads("\n".join(data_lines))))
    return frames


@pytest.mark.asyncio
async def test_success_preserves_history_and_only_persists_real_roles(monkeypatch, context):
    session, _, repo, service, business = context
    actor = character_settings()
    fake = character_settings("软肋（把柄载体）", "softspot", "不单独绘制形象")
    old = repo.create_outline_version(session_id=business.id, content="旧大纲", characters=[actor, fake])
    repo.confirm_outline_version(old.id)
    old_ids = [item.id for item in repo.list_outline_characters(old.id)]
    confirmed_at = old.confirmed_at
    agent, _ = make_agent(monkeypatch, [{"structured_response": {"entities": [candidate(character=actor), candidate(fake["name"], "concept")]}}])
    monkeypatch.setattr("backend.services.outline_service.OutlineCharacterAgent", lambda **_kw: agent)
    new = await service.generate_and_save_outline_snapshot(thread_id=business.thread_id, outline="新大纲", user_message="补充故事")
    assert new.status == OutlineVersionStatus.ACTIVE
    assert new.confirmed_at is None
    assert [item.character_key for item in new.characters] == ["alan"]
    assert old.status == OutlineVersionStatus.ARCHIVED
    assert old.confirmed_at == confirmed_at
    assert [item.id for item in repo.list_outline_characters(old.id)] == old_ids
    assert session.scalars(select(ReferenceSubject)).all() == []
    payload = outline_version_to_response(new).model_dump()
    assert "entities" not in payload
    assert "kind" not in payload["characters"][0]
    assert "classification_reason" not in payload["characters"][0]


@pytest.mark.asyncio
async def test_exhausted_retries_leave_active_version_characters_and_retention_unchanged(monkeypatch, context):
    session, _, repo, service, business = context
    versions = [repo.create_outline_version(session_id=business.id, content=f"大纲 {n}", characters=[character_settings()]) for n in range(5)]
    repo.confirm_outline_version(versions[-1].id)
    character_ids = [item.id for item in session.scalars(select(OutlineCharacter))]
    agent, scripted = make_agent(monkeypatch, [invalid_entities("kind_conflict")])
    monkeypatch.setattr("backend.services.outline_service.OutlineCharacterAgent", lambda **_kw: agent)
    with pytest.raises(AppError) as caught:
        await service.generate_and_save_outline_snapshot(thread_id=business.thread_id, outline="不能保存的大纲")
    assert caught.value.code == "outline.characters_invalid"
    assert caught.value.status_code == 502
    assert len(scripted.calls) == 3
    assert [item.id for item in repo.list_outline_versions(business.id)] == [item.id for item in versions]
    assert versions[-1].status == OutlineVersionStatus.ACTIVE
    assert versions[-1].confirmed_at is not None
    assert [item.id for item in session.scalars(select(OutlineCharacter))] == character_ids
    assert "本轮大纲未保存" in error_payload(caught.value, "zh")["message"]
    assert "was not saved" in error_payload(caught.value, "en")["message"]


@pytest.mark.asyncio
async def test_valid_empty_latest_version_does_not_resurrect_older_roles(monkeypatch, context):
    _, _, repo, service, business = context
    repo.create_outline_version(session_id=business.id, content="有人物", characters=[character_settings()])
    repo.create_outline_version(session_id=business.id, content="移除人物", characters=[])
    agent, scripted = make_agent(monkeypatch, [{"structured_response": {"entities": []}}])
    monkeypatch.setattr("backend.services.outline_service.OutlineCharacterAgent", lambda **_kw: agent)
    new = await service.generate_and_save_outline_snapshot(thread_id=business.thread_id, outline="继续构思")
    assert new.characters == []
    assert "alan" not in scripted.calls[0]["messages"][0].content


def test_repository_saves_version_and_roles_in_one_transaction(context):
    session, _, repo, _, business = context
    old = repo.create_outline_version(session_id=business.id, content="旧大纲", characters=[character_settings()])
    old_id = old.id
    with pytest.raises(IntegrityError):
        repo.create_outline_version(session_id=business.id, content="无效数据", characters=[character_settings(), character_settings()])
    session.rollback()
    assert [item.id for item in repo.list_outline_versions(business.id)] == [old_id]
    assert repo.get_outline_version(old_id).status == OutlineVersionStatus.ACTIVE
    assert len(repo.list_outline_characters(old_id)) == 1


@pytest.mark.asyncio
async def test_model_configuration_error_is_not_misreported_as_classification_failure(monkeypatch, context):
    _, _, repo, service, business = context

    def unconfigured_agent(**_kw):
        raise ValueError("LLMConfig API key is missing.")

    monkeypatch.setattr("backend.services.outline_service.OutlineCharacterAgent", unconfigured_agent)
    with pytest.raises(ValueError) as caught:
        await service.generate_and_save_outline_snapshot(thread_id=business.thread_id, outline="未保存的大纲")
    assert http_exception(caught.value, "zh").detail["code"] == "llm.config_missing"
    assert repo.list_outline_versions(business.id) == []


@pytest.mark.parametrize("success", [False, True])
def test_chat_stream_enqueues_outline_snapshot_job_and_persists_or_fails_cleanly(
    monkeypatch,
    tmp_path: Path,
    success: bool,
):
    """大纲流式对话保持逐 token 返回，更新大纲时提交 outline_snapshot 后台 Job 并推送 snapshot_job。"""

    db_path = tmp_path / f"outline_job_{success}.sqlite3"
    engine = create_db_engine(f"sqlite:///{db_path}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

    with factory() as session:
        repo = ComicRepository(session)
        project = repo.create_project(title="流式入队验证")
        business = OutlineService(repo).create_outline_session(project_id=project.id)
        old = repo.create_outline_version(
            session_id=business.id,
            content="旧大纲",
            characters=[character_settings()],
        )
        old_id = old.id
        thread_id = business.thread_id
        session_id = business.id

    responses = (
        [{"structured_response": {"entities": [candidate(character=character_settings())]}}]
        if success
        else [invalid_entities("settings_missing")]
    )
    agent, _ = make_agent(monkeypatch, responses)
    monkeypatch.setattr("backend.services.outline_service.OutlineCharacterAgent", lambda **_kw: agent)

    class Conversation:
        def __init__(self, **_kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def chat(self, **kwargs):
            yield "大纲更新"

        def consume_updated_outline(self):
            return "新大纲"

    monkeypatch.setattr("backend.services.outline_service.OutlineAgent", Conversation)

    registry = JobRegistry()
    registry.register(OutlineSnapshotHandler())
    runtime = JobRuntime(
        session_factory=factory,
        registry=registry,
        poll_interval_seconds=0.05,
        reconcile_interval_seconds=60.0,
    )
    runtime.start()

    def _override_session():
        with factory() as session:
            yield session

    app = FastAPI()
    app.include_router(outline_router)
    app.dependency_overrides[get_session] = _override_session
    app.dependency_overrides[get_session_factory] = lambda: factory
    app.dependency_overrides[get_job_runtime] = lambda: runtime

    try:
        with TestClient(app) as client:
            response = client.post(
                "/api/outline/chat/stream",
                json={"thread_id": thread_id, "message": "更新故事"},
                headers={"accept-language": "en"},
            )
            assert response.status_code == 200
            frames = _parse_sse_frames(response.text)

        assert [name for name, _ in frames] == ["token", "snapshot_job", "done"]
        assert frames[0][1] == {"text": "大纲更新"}
        job_payload = frames[1][1]["job"]
        assert job_payload["kind"] == JobKind.OUTLINE_SNAPSHOT.value
        assert job_payload["lane"] == JobLane.LLM.value
        assert job_payload["target_type"] == JobTargetType.CONVERSATION_SESSION.value
        assert job_payload["target_id"] == session_id
        assert frames[2][1]["snapshot_job"]["id"] == job_payload["id"]

        finished, events = _wait_for_job(factory, job_payload["id"])
        with factory() as verify:
            versions = verify.scalars(select(OutlineVersion).order_by(OutlineVersion.id)).all()
            if success:
                assert finished.status == JobStatus.SUCCEEDED
                assert len(versions) == 2
                saved_events = [
                    event.data
                    for event in events
                    if event.type == "progress" and event.data.get("kind") == "outline_saved"
                ]
                assert len(saved_events) == 1
                assert saved_events[0]["outline"]["characters"][0]["character_key"] == "alan"
            else:
                assert finished.status == JobStatus.FAILED
                assert finished.error_code == "outline.characters_invalid"
                assert [item.id for item in versions] == [old_id]
                assert versions[0].status == OutlineVersionStatus.ACTIVE
    finally:
        runtime.stop()
        engine.dispose()


@pytest.mark.asyncio
async def test_outline_chat_disconnect_still_enqueues_and_persists_snapshot_job(
    monkeypatch,
    tmp_path: Path,
):
    """客户端在拿到 token 后立即断开 SSE，已更新的大纲仍会入队后台 Job 并落库保存。"""

    db_path = tmp_path / "outline_disconnect.sqlite3"
    engine = create_db_engine(f"sqlite:///{db_path}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

    with factory() as session:
        repo = ComicRepository(session)
        project = repo.create_project(title="断连落库验证")
        business = OutlineService(repo).create_outline_session(project_id=project.id)
        thread_id = business.thread_id
        session_id = business.id

    agent, _ = make_agent(
        monkeypatch,
        [{"structured_response": {"entities": [candidate(character=character_settings())]}}],
    )
    monkeypatch.setattr("backend.services.outline_service.OutlineCharacterAgent", lambda **_kw: agent)

    class DisconnectingConversation:
        def __init__(self, **_kw):
            self._outline: str | None = None

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def chat(self, **kwargs):
            # 工具已先产出新大纲，随后回复流式输出期间客户端断开连接。
            self._outline = "断连后也要保留的大纲"
            yield "第一段"
            yield "第二段"

        def consume_updated_outline(self):
            value = self._outline
            self._outline = None
            return value

    monkeypatch.setattr("backend.services.outline_service.OutlineAgent", DisconnectingConversation)

    registry = JobRegistry()
    registry.register(OutlineSnapshotHandler())
    runtime = JobRuntime(
        session_factory=factory,
        registry=registry,
        poll_interval_seconds=0.05,
        reconcile_interval_seconds=60.0,
    )
    runtime.start()
    try:
        with factory() as session:
            chat_context = OutlineService(ComicRepository(session)).prepare_chat_context(
                thread_id=thread_id
            )
        stream = OutlineService.stream_chat(
            session_factory=factory,
            chat_context=chat_context,
            message="请更新大纲",
            runtime=runtime,
        )
        first_event = await stream.__anext__()
        assert first_event == ("token", {"text": "第一段"})
        # 模拟客户端立即断连关闭流。
        await stream.aclose()

        with factory() as session:
            jobs = JobRepository(session).list_jobs(
                target_type=JobTargetType.CONVERSATION_SESSION.value,
                target_id=session_id,
                kind=JobKind.OUTLINE_SNAPSHOT,
            )
            assert len(jobs) == 1
            job_id = jobs[0].id

        finished, _ = _wait_for_job(factory, job_id)
        assert finished.status == JobStatus.SUCCEEDED
        with factory() as verify:
            versions = verify.scalars(select(OutlineVersion)).all()
            assert len(versions) == 1
            assert versions[0].content == "断连后也要保留的大纲"
    finally:
        runtime.stop()
        engine.dispose()


@pytest.mark.asyncio
async def test_outline_chat_real_asgi_sse_disconnect_closes_db_early_and_wakes_snapshot_job(
    monkeypatch,
    tmp_path: Path,
):
    """真实 EventSourceResponse/anyio 断连路径：流式开始前已释放 DB 会话，断连后仍落库并唤醒 llm 通道。"""

    db_path = tmp_path / "outline_asgi_disconnect.sqlite3"
    engine = create_db_engine(f"sqlite:///{db_path}")
    Base.metadata.create_all(engine)
    raw_factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

    open_sessions = 0
    sessions_open_during_chat: list[int] = []

    class TrackedSession:
        def __init__(self, inner):
            self._inner = inner

        def __enter__(self):
            nonlocal open_sessions
            open_sessions += 1
            return self._inner.__enter__()

        def __exit__(self, *args):
            nonlocal open_sessions
            try:
                return self._inner.__exit__(*args)
            finally:
                open_sessions -= 1

    def tracked_factory():
        return TrackedSession(raw_factory())

    with raw_factory() as session:
        repo = ComicRepository(session)
        project = repo.create_project(title="ASGI 断连验证")
        business = OutlineService(repo).create_outline_session(project_id=project.id)
        thread_id = business.thread_id
        session_id = business.id

    agent, _ = make_agent(
        monkeypatch,
        [{"structured_response": {"entities": [candidate(character=character_settings())]}}],
    )
    monkeypatch.setattr("backend.services.outline_service.OutlineCharacterAgent", lambda **_kw: agent)

    class SlowAfterFirstTokenConversation:
        def __init__(self, **_kw):
            self._outline: str | None = None

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def chat(self, **kwargs):
            sessions_open_during_chat.append(open_sessions)
            self._outline = "ASGI 断连后持久化的新大纲"
            yield "首段回复"
            await asyncio.sleep(5.0)
            yield "永远不会发出的第二段"

        def consume_updated_outline(self):
            value = self._outline
            self._outline = None
            return value

    monkeypatch.setattr("backend.services.outline_service.OutlineAgent", SlowAfterFirstTokenConversation)

    registry = JobRegistry()
    registry.register(OutlineSnapshotHandler())
    runtime = JobRuntime(
        session_factory=raw_factory,
        registry=registry,
        poll_interval_seconds=0.05,
        reconcile_interval_seconds=60.0,
    )
    woken_lanes: list[JobLane] = []
    original_wake = runtime.wake_lane

    def spy_wake(lane: JobLane) -> None:
        woken_lanes.append(lane)
        original_wake(lane)

    monkeypatch.setattr(runtime, "wake_lane", spy_wake)
    runtime.start()

    app = FastAPI()
    app.include_router(outline_router)
    app.dependency_overrides[get_session_factory] = lambda: tracked_factory
    app.dependency_overrides[get_job_runtime] = lambda: runtime

    request_body = json.dumps({"thread_id": thread_id, "message": "更新故事"}).encode("utf-8")
    body_sent = False
    disconnect_ready = asyncio.Event()
    received_chunks: list[bytes] = []

    async def receive():
        nonlocal body_sent
        if not body_sent:
            body_sent = True
            return {"type": "http.request", "body": request_body, "more_body": False}
        await disconnect_ready.wait()
        return {"type": "http.disconnect"}

    async def send(message):
        if message["type"] == "http.response.body":
            chunk = message.get("body", b"")
            if chunk:
                received_chunks.append(chunk)
                if b"event: token" in b"".join(received_chunks):
                    disconnect_ready.set()

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/api/outline/chat/stream",
        "raw_path": b"/api/outline/chat/stream",
        "query_string": b"",
        "headers": [
            (b"content-type", b"application/json"),
            (b"content-length", str(len(request_body)).encode("ascii")),
        ],
        "client": ("127.0.0.1", 12345),
        "server": ("127.0.0.1", 8000),
    }

    try:
        await asyncio.wait_for(app(scope, receive, send), timeout=5.0)
        assert sessions_open_during_chat == [0]
        assert JobLane.LLM in woken_lanes

        with raw_factory() as session:
            jobs = JobRepository(session).list_jobs(
                target_type=JobTargetType.CONVERSATION_SESSION.value,
                target_id=session_id,
                kind=JobKind.OUTLINE_SNAPSHOT,
            )
            assert len(jobs) == 1
            job_id = jobs[0].id

        finished, _ = _wait_for_job(raw_factory, job_id)
        assert finished.status == JobStatus.SUCCEEDED
        with raw_factory() as verify:
            versions = verify.scalars(select(OutlineVersion)).all()
            assert len(versions) == 1
            assert versions[0].content == "ASGI 断连后持久化的新大纲"
    finally:
        runtime.stop()
        engine.dispose()


def test_outline_chat_prevalidation_and_snapshot_fencing(monkeypatch, tmp_path: Path):
    """验证缺失会话 404、已有活跃快照 409、以及失租围栏阻止落库。"""

    db_path = tmp_path / "outline_fencing.sqlite3"
    engine = create_db_engine(f"sqlite:///{db_path}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

    with factory() as session:
        repo = ComicRepository(session)
        project = repo.create_project(title="前置校验与围栏")
        business = OutlineService(repo).create_outline_session(project_id=project.id)
        thread_id = business.thread_id
        session_id = business.id
        project_id = project.id

    def _override_session():
        with factory() as session:
            yield session

    registry = JobRegistry()
    registry.register(OutlineSnapshotHandler())
    runtime = JobRuntime(
        session_factory=factory,
        registry=registry,
        poll_interval_seconds=0.05,
        reconcile_interval_seconds=60.0,
    )
    app = FastAPI()
    app.include_router(outline_router)
    app.dependency_overrides[get_session] = _override_session
    app.dependency_overrides[get_session_factory] = lambda: factory
    app.dependency_overrides[get_job_runtime] = lambda: runtime

    with TestClient(app) as client:
        missing = client.post(
            "/api/outline/chat/stream",
            json={"thread_id": "non-existent", "message": "hi"},
        )
        assert missing.status_code == 404
        assert missing.json()["detail"]["code"] == "session.not_found"

        with factory() as session:
            OutlineService(ComicRepository(session)).submit_outline_snapshot(
                thread_id=thread_id,
                outline="待执行大纲",
            )
        busy = client.post(
            "/api/outline/chat/stream",
            json={"thread_id": thread_id, "message": "继续聊"},
        )
        assert busy.status_code == 409
        assert busy.json()["detail"]["code"] == "job.already_active"

    # 失租围栏：在提取完成前破坏 run_token，确认不会写入 OutlineVersion。
    async def lease_losing_extract(**kwargs):
        with factory() as other:
            running = other.scalar(
                select(BackgroundJob)
                .where(BackgroundJob.kind == JobKind.OUTLINE_SNAPSHOT)
                .order_by(BackgroundJob.id.desc())
            )
            assert running is not None
            running.run_token = "stolen-token"
            running.status = JobStatus.SUSPENDED
            running.active_key = None
            other.commit()
        return [character_settings()]

    monkeypatch.setattr(OutlineService, "extract_outline_characters", staticmethod(lease_losing_extract))
    runtime.start()
    try:
        runtime.wake_lane(JobLane.LLM)
        with factory() as session:
            job = JobRepository(session).get_latest_job_for_target(
                JobTargetType.CONVERSATION_SESSION.value,
                session_id,
            )
            assert job is not None
            job_id = job.id
        finished, _ = _wait_for_job(factory, job_id)
        assert finished.status == JobStatus.SUSPENDED
        time.sleep(0.1)
        with factory() as verify:
            assert verify.scalars(select(OutlineVersion)).all() == []
    finally:
        runtime.stop()
        engine.dispose()
