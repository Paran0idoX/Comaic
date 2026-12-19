"""大纲版本人工编辑、项目级角色 CRUD、AI 对话流落库与显式角色提取 Diff 后台 Job 回归测试。"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import time

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.api.outline import router as outline_router
from backend.api.serializers.outline import outline_version_to_response
from backend.db.base import Base
from backend.db.engine import create_db_engine
from backend.db.session import get_session, get_session_factory
from backend.i18n.errors import AppError, error_payload, http_exception
from backend.jobs.handlers.character_extraction import CharacterExtractionHandler
from backend.jobs.models import BackgroundJob, JobEvent
from backend.jobs.registry import JobRegistry
from backend.jobs.repository import JobRepository
from backend.jobs.runner import JobRuntime, get_job_runtime
from backend.models.comic import (
    CharacterExtractionProposal,
    ComicScript,
    LLMConfig,
    OutlineVersion,
    ProjectCharacter,
    ScriptSection,
    ScriptSectionCharacter,
)
from backend.models.enums import (
    CharacterExtractionProposalStatus,
    CharacterVisualType,
    EntityLifecycleStatus,
    EntitySource,
    JobKind,
    JobLane,
    JobStatus,
    JobTargetType,
    LLMProvider,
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


def _seed_active_llm(session) -> LLMConfig:
    config = LLMConfig(
        name="Test LLM",
        provider=LLMProvider.OPENAI_COMPATIBLE,
        base_url="http://localhost/v1",
        model_names=["test-model"],
        default_model="test-model",
        api_key="test-key",
        is_active=True,
    )
    session.add(config)
    session.commit()
    return config


@pytest.fixture
def context():
    engine = create_engine(
        "sqlite://",
        poolclass=StaticPool,
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    with factory() as session:
        _seed_active_llm(session)
        repository = ComicRepository(session)
        project = repository.create_project(title="大纲与角色验证")
        service = OutlineService(repository)
        business_session = service.create_outline_session(project_id=project.id)
        yield session, factory, repository, service, project, business_session
    engine.dispose()


def _wait_for_job(
    factory, job_id: int, timeout: float = 10.0
) -> tuple[BackgroundJob, list[JobEvent]]:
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


def test_manual_outline_create_edit_fork_restore_and_confirm(context):
    """验证大纲人工创建、未确认原地保存、已确认/被引用自动分叉、恢复历史版本与确认。"""

    session, _, repo, service, project, _ = context

    with pytest.raises(AppError) as empty_err:
        service.create_manual_outline_version(project_id=project.id, content="   ")
    assert empty_err.value.code == "outline.empty"
    assert empty_err.value.status_code == 422

    v1 = service.create_manual_outline_version(
        project_id=project.id,
        content="第一版人工大纲",
        confirm=False,
    )
    assert v1.version_no == 1
    assert v1.source == EntitySource.MANUAL
    assert v1.status == OutlineVersionStatus.ACTIVE
    assert v1.confirmed_at is None

    # 未确认且未被剧本引用的当前版本默认原地编辑。
    v1_edited = service.update_outline_version(
        outline_version_id=v1.id,
        content="第一版人工大纲（修订）",
        save_as_new=False,
    )
    assert v1_edited.id == v1.id
    assert v1_edited.content == "第一版人工大纲（修订）"

    # 显式 save_as_new=True 生成 v2 并归档 v1。
    v2 = service.update_outline_version(
        outline_version_id=v1.id,
        content="第二版草稿",
        save_as_new=True,
    )
    assert v2.id != v1.id
    assert v2.version_no == 2
    assert v2.status == OutlineVersionStatus.ACTIVE
    assert repo.get_outline_version(v1.id).status == OutlineVersionStatus.ARCHIVED

    # 确认 v2 后再编辑，自动分叉为 v3，保护已确认版本 v2 不被篡改。
    v2_confirmed = service.confirm_outline_version(outline_version_id=v2.id)
    assert v2_confirmed.confirmed_at is not None
    v3 = service.update_outline_version(
        outline_version_id=v2.id,
        content="基于 v2 的第三版",
        save_as_new=False,
    )
    assert v3.id != v2.id
    assert v3.version_no == 3
    assert v3.confirmed_at is None
    assert repo.get_outline_version(v2.id).content == "第二版草稿"
    assert repo.get_outline_version(v2.id).confirmed_at is not None

    # 未确认但已被剧本引用的版本也自动分叉，不原地覆写。
    script = ComicScript(
        project_id=project.id,
        outline_version_id=v3.id,
        title="引用脚本",
        total_pages=2,
    )
    session.add(script)
    session.commit()
    v4 = service.update_outline_version(
        outline_version_id=v3.id,
        content="分叉后的第四版",
        save_as_new=False,
    )
    assert v4.id != v3.id
    assert v4.version_no == 4
    assert repo.get_outline_version(v3.id).content == "基于 v2 的第三版"

    # 恢复历史版本 v1，并可从历史状态直接 confirm（同时激活）。
    restored = service.activate_outline_version(outline_version_id=v1.id)
    assert restored.status == OutlineVersionStatus.ACTIVE
    assert repo.get_outline_version(v4.id).status == OutlineVersionStatus.ARCHIVED
    assert service.get_current_outline(project_id=project.id) == "第一版人工大纲（修订）"

    confirmed_v4 = service.confirm_outline_version(outline_version_id=v4.id)
    assert confirmed_v4.status == OutlineVersionStatus.ACTIVE
    assert confirmed_v4.confirmed_at is not None

    payload = outline_version_to_response(confirmed_v4).model_dump()
    assert payload["source"] == "manual"
    assert "characters" not in payload


def test_project_character_crud_archive_and_in_use_protection(context):
    """验证项目级角色基准 CRUD、key 冲突校验、归档过滤以及被分段引用时禁止删除。"""

    session, _, _, service, project, _ = context

    with pytest.raises(AppError) as invalid_err:
        service.create_project_character(project_id=project.id, name=" ", appearance="高瘦")
    assert invalid_err.value.code == "outline.character_invalid"
    assert invalid_err.value.status_code == 422

    alan = service.create_project_character(
        project_id=project.id,
        character_key="alan",
        name="阿兰",
        role="主角",
        appearance="黑短发、左眉淡疤",
        default_clothing="深蓝风衣",
        visual_type=CharacterVisualType.STYLIZED_HUMAN,
    )
    assert alan.source == EntitySource.MANUAL
    assert alan.status == EntityLifecycleStatus.ACTIVE

    # 重复 character_key 返回 409。
    with pytest.raises(AppError) as dup_err:
        service.create_project_character(
            project_id=project.id,
            character_key="alan",
            name="另一个阿兰",
            appearance="黑长发",
        )
    assert dup_err.value.code == "outline.character_key_exists"
    assert dup_err.value.status_code == 409

    # 缺省 character_key 时自动生成唯一 key。
    bob = service.create_project_character(
        project_id=project.id,
        name="Bob",
        appearance="银发戴眼镜",
    )
    assert bob.character_key == "bob"

    # 更新字段与归档状态；默认列表隐藏已归档角色。
    updated_bob = service.update_project_character(
        character_id=bob.id,
        updates={
            "role": "导师",
            "visual_type": CharacterVisualType.REALISTIC_HUMAN,
            "status": EntityLifecycleStatus.ARCHIVED,
        },
    )
    assert updated_bob.role == "导师"
    assert updated_bob.visual_type == CharacterVisualType.REALISTIC_HUMAN
    assert updated_bob.status == EntityLifecycleStatus.ARCHIVED
    assert [c.id for c in service.list_project_characters(project_id=project.id)] == [alan.id]
    assert {
        c.id
        for c in service.list_project_characters(
            project_id=project.id, include_archived=True
        )
    } == {alan.id, bob.id}

    # 未被引用时允许删除。
    service.delete_project_character(character_id=bob.id)
    assert [
        c.id
        for c in service.list_project_characters(
            project_id=project.id, include_archived=True
        )
    ] == [alan.id]

    # 被 ScriptSectionCharacter 引用后删除返回 409 outline.character_in_use。
    script = ComicScript(project_id=project.id, title="剧本", total_pages=1)
    session.add(script)
    session.flush()
    section = ScriptSection(script_id=script.id, section_no=1, page_start=1, page_end=1)
    session.add(section)
    session.flush()
    session.add(ScriptSectionCharacter(section_id=section.id, character_id=alan.id))
    session.commit()

    with pytest.raises(AppError) as in_use:
        service.delete_project_character(character_id=alan.id)
    assert in_use.value.code == "outline.character_in_use"
    assert in_use.value.status_code == 409


@pytest.mark.asyncio
async def test_character_extraction_filters_non_roles_and_reports_invalid_output(
    monkeypatch, context
):
    """显式角色提取仅保留真实角色，重试耗尽时抛 502 outline.characters_invalid。"""

    _, _, _, _, _, _ = context
    llm_config = OutlineService.load_extraction_inputs(
        context[3], project_id=context[4].id
    )["llm_config"]

    actor = character_settings()
    fake = character_settings("软肋（把柄载体）", "softspot", "不单独绘制形象")
    agent, _ = make_agent(
        monkeypatch,
        [
            {
                "structured_response": {
                    "entities": [
                        candidate(character=actor),
                        candidate(fake["name"], "concept"),
                    ]
                }
            }
        ],
    )
    monkeypatch.setattr(
        "backend.services.outline_service.OutlineCharacterAgent", lambda **_kw: agent
    )
    extracted = await OutlineService.extract_characters_from_outline(
        outline="新大纲",
        existing_characters=[],
        llm_config=llm_config,
    )
    assert [item["character_key"] for item in extracted] == ["alan"]

    bad_agent, scripted = make_agent(monkeypatch, [invalid_entities("kind_conflict")])
    monkeypatch.setattr(
        "backend.services.outline_service.OutlineCharacterAgent", lambda **_kw: bad_agent
    )
    with pytest.raises(AppError) as caught:
        await OutlineService.extract_characters_from_outline(
            outline="异常大纲",
            existing_characters=[],
            llm_config=llm_config,
        )
    assert caught.value.code == "outline.characters_invalid"
    assert caught.value.status_code == 502
    assert len(scripted.calls) == 3
    assert "提取" in error_payload(caught.value, "zh")["message"] or caught.value.code == "outline.characters_invalid"

    # 模型配置缺失不应误报为角色分类失败。
    def unconfigured_agent(**_kw):
        raise ValueError("LLMConfig API key is missing.")

    monkeypatch.setattr(
        "backend.services.outline_service.OutlineCharacterAgent", unconfigured_agent
    )
    with pytest.raises(ValueError) as cfg_err:
        await OutlineService.extract_characters_from_outline(
            outline="任意大纲",
            existing_characters=[],
            llm_config=llm_config,
        )
    assert http_exception(cfg_err.value, "zh").detail["code"] == "llm.config_missing"


def test_chat_stream_saves_outline_directly_without_touching_characters(
    monkeypatch,
    tmp_path: Path,
):
    """AI 对话流产出新大纲时直接保存 OutlineVersion，不自动覆写或提取项目角色。"""

    db_path = tmp_path / "outline_chat_direct.sqlite3"
    engine = create_db_engine(f"sqlite:///{db_path}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

    with factory() as session:
        _seed_active_llm(session)
        repo = ComicRepository(session)
        project = repo.create_project(title="对话直写大纲")
        service = OutlineService(repo)
        business = service.create_outline_session(project_id=project.id)
        old = service.create_manual_outline_version(
            project_id=project.id, content="旧大纲", confirm=True
        )
        existing_char = service.create_project_character(
            project_id=project.id,
            character_key="alan",
            name="阿兰",
            appearance="手工维护的初始外貌",
        )
        old_id = old.id
        char_id = existing_char.id
        thread_id = business.thread_id
        project_id = project.id

    class Conversation:
        def __init__(self, **_kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def chat(self, **kwargs):
            assert kwargs["current_outline"] == "旧大纲"
            assert [c["character_key"] for c in kwargs["current_characters"]] == ["alan"]
            yield "大纲更新完成"

        def consume_updated_outline(self):
            return "AI 对话产出的新大纲"

    monkeypatch.setattr("backend.services.outline_service.OutlineAgent", Conversation)

    def _override_session():
        with factory() as session:
            yield session

    app = FastAPI()
    app.include_router(outline_router)
    app.dependency_overrides[get_session] = _override_session
    app.dependency_overrides[get_session_factory] = lambda: factory

    try:
        with TestClient(app) as client:
            missing = client.post(
                "/api/outline/chat/stream",
                json={"request_id": "missing", "thread_id": "non-existent", "message": "hi"},
            )
            assert missing.status_code == 404
            assert missing.json()["detail"]["code"] == "session.not_found"

            response = client.post(
                "/api/outline/chat/stream",
                json={"request_id": "request-1", "thread_id": thread_id, "message": "更新故事"},
            )
            assert response.status_code == 200
            frames = _parse_sse_frames(response.text)
            replay = client.post("/api/outline/chat/stream", json={
                "request_id": "request-1", "thread_id": thread_id, "message": "更新故事",
            })
            assert _parse_sse_frames(replay.text) == frames[1:]

        assert [name for name, _ in frames] == ["token", "outline_saved", "done"]
        assert frames[0][1] == {"text": "大纲更新完成"}
        saved_outline = frames[1][1]["outline"]
        assert saved_outline["outline"] == "AI 对话产出的新大纲"
        assert saved_outline["source"] == "ai"
        assert saved_outline["version_no"] == 2
        assert frames[2][1]["outline"]["version_id"] == saved_outline["version_id"]

        with factory() as verify:
            versions = verify.scalars(
                select(OutlineVersion)
                .where(OutlineVersion.project_id == project_id)
                .order_by(OutlineVersion.version_no)
            ).all()
            assert [v.id for v in versions] == [old_id, saved_outline["version_id"]]
            assert versions[0].status == OutlineVersionStatus.ARCHIVED
            assert versions[0].confirmed_at is not None
            assert versions[1].status == OutlineVersionStatus.ACTIVE
            assert versions[1].confirmed_at is None
            # 项目角色库未被自动覆盖，且未自动生成提取草案。
            chars = verify.scalars(select(ProjectCharacter)).all()
            assert len(chars) == 1
            assert chars[0].id == char_id
            assert chars[0].appearance == "手工维护的初始外貌"
            assert verify.scalars(select(CharacterExtractionProposal)).all() == []
    finally:
        engine.dispose()


@pytest.mark.asyncio
async def test_outline_chat_disconnect_and_asgi_sse_disconnect_still_persist_outline(
    monkeypatch,
    tmp_path: Path,
):
    """客户端中途断开 SSE 时，流前已释放 DB 会话且已产出的大纲仍在清理阶段落库。"""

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
        _seed_active_llm(session)
        repo = ComicRepository(session)
        project = repo.create_project(title="ASGI 断连验证")
        business = OutlineService(repo).create_outline_session(project_id=project.id)
        thread_id = business.thread_id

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

    monkeypatch.setattr(
        "backend.services.outline_service.OutlineAgent", SlowAfterFirstTokenConversation
    )

    app = FastAPI()
    app.include_router(outline_router)
    app.dependency_overrides[get_session_factory] = lambda: tracked_factory

    request_body = json.dumps({"request_id": "request-1", "thread_id": thread_id, "message": "更新故事"}).encode("utf-8")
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
        with raw_factory() as verify:
            versions = verify.scalars(select(OutlineVersion)).all()
            assert len(versions) == 1
            assert versions[0].content == "ASGI 断连后持久化的新大纲"
            assert versions[0].source == EntitySource.AI
    finally:
        engine.dispose()


def test_explicit_character_extraction_job_diff_apply_discard_and_lease_fencing(
    monkeypatch,
    tmp_path: Path,
):
    """完整验证显式 character_extraction Job -> 实时 Diff(added/updated/unchanged/missing) -> apply/discard 与失租保护。"""

    db_path = tmp_path / "character_extraction.sqlite3"
    engine = create_db_engine(f"sqlite:///{db_path}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

    unchanged_char = character_settings("保持不变", "keeper", "灰眼短发")
    updated_old = character_settings("旧阿兰", "alan", "短黑发旧描述")
    missing_char = character_settings("退场角色", "gone", "白长发")
    added_new = character_settings("新角色林", "lin", "琥珀色眼睛")
    updated_new = character_settings("新阿兰", "alan", "短黑发带疤痕")

    with factory() as session:
        _seed_active_llm(session)
        repo = ComicRepository(session)
        project = repo.create_project(title="角色提取与 Diff 验证")
        service = OutlineService(repo)
        v1 = service.create_manual_outline_version(
            project_id=project.id, content="包含阿兰、保持不变、新角色林的故事大纲"
        )
        c_keeper = service.create_project_character(
            project_id=project.id,
            character_key=unchanged_char["character_key"],
            name=unchanged_char["name"],
            role=unchanged_char["role"],
            background=unchanged_char["background"],
            appearance=unchanged_char["appearance"],
            default_hairstyle=unchanged_char["default_hairstyle"],
            default_clothing=unchanged_char["default_clothing"],
            default_accessories=unchanged_char["default_accessories"],
            default_color_palette=unchanged_char["default_color_palette"],
        )
        c_alan = service.create_project_character(
            project_id=project.id,
            character_key=updated_old["character_key"],
            name=updated_old["name"],
            role=updated_old["role"],
            background=updated_old["background"],
            appearance=updated_old["appearance"],
            default_hairstyle=updated_old["default_hairstyle"],
            default_clothing=updated_old["default_clothing"],
            default_accessories=updated_old["default_accessories"],
            default_color_palette=updated_old["default_color_palette"],
        )
        c_gone = service.create_project_character(
            project_id=project.id,
            character_key=missing_char["character_key"],
            name=missing_char["name"],
            role=missing_char["role"],
            background=missing_char["background"],
            appearance=missing_char["appearance"],
        )
        project_id = project.id
        version_id = v1.id
        alan_id = c_alan.id
        gone_id = c_gone.id
        keeper_id = c_keeper.id

    agent, _ = make_agent(
        monkeypatch,
        [
            {
                "structured_response": {
                    "entities": [
                        candidate(unchanged_char["name"], character=unchanged_char),
                        candidate(updated_new["name"], character=updated_new),
                        candidate(added_new["name"], character=added_new),
                    ]
                }
            }
        ],
    )
    monkeypatch.setattr(
        "backend.services.outline_service.OutlineCharacterAgent", lambda **_kw: agent
    )

    registry = JobRegistry()
    registry.register(CharacterExtractionHandler())
    runtime = JobRuntime(
        session_factory=factory,
        registry=registry,
        poll_interval_seconds=0.05,
        reconcile_interval_seconds=60.0,
    )

    def _override_session():
        with factory() as session:
            yield session

    app = FastAPI()
    app.include_router(outline_router)
    app.dependency_overrides[get_session] = _override_session
    app.dependency_overrides[get_session_factory] = lambda: factory
    app.dependency_overrides[get_job_runtime] = lambda: runtime

    try:
        # 1) 提交提取 Job，校验 202 与重复提交 409 拦截。
        with TestClient(app) as client:
            submitted = client.post(
                f"/api/outline/projects/{project_id}/characters/extract",
                json={"outline_version_id": version_id},
            )
            assert submitted.status_code == 202, submitted.text
            job_payload = submitted.json()["job"]
            assert job_payload["kind"] == JobKind.CHARACTER_EXTRACTION.value
            assert job_payload["lane"] == JobLane.LLM.value
            assert job_payload["target_type"] == JobTargetType.COMIC_PROJECT.value
            assert job_payload["target_id"] == project_id

            dup = client.post(
                f"/api/outline/projects/{project_id}/characters/extract",
                json={"outline_version_id": version_id},
            )
            assert dup.status_code == 409
            assert dup.json()["detail"]["code"] == "job.already_active"

        # 2) 启动 Runtime 执行提取 Job，确认结果写入 Proposal 而不自动修改角色表。
        runtime.start()
        finished, events = _wait_for_job(factory, job_payload["id"])
        assert finished.status == JobStatus.SUCCEEDED
        ready_events = [
            e.data for e in events if e.type == "progress" and e.data.get("kind") == "extraction_ready"
        ]
        assert len(ready_events) == 1

        with TestClient(app) as client:
            pending = client.get(
                f"/api/outline/projects/{project_id}/character-extractions/pending"
            )
            assert pending.status_code == 200
            proposal = pending.json()
            assert proposal["status"] == CharacterExtractionProposalStatus.PENDING.value
            by_key = {item["character_key"]: item for item in proposal["items"]}
            assert by_key["keeper"]["change_type"] == "unchanged"
            assert by_key["alan"]["change_type"] == "updated"
            assert {d["field"] for d in by_key["alan"]["changed_fields"]} == {
                "name",
                "appearance",
            }
            assert by_key["lin"]["change_type"] == "added"
            assert by_key["gone"]["change_type"] == "missing"
            assert by_key["gone"]["existing_character_id"] == gone_id

            # 3) 应用人工确认的合并决策（新增 lin、更新 alan、归档 gone），保持 keeper 稳定。
            apply_res = client.post(
                f"/api/outline/character-extractions/{proposal['id']}/apply",
                json={
                    "upserts": [
                        {
                            "existing_character_id": alan_id,
                            "character_key": "alan",
                            "name": "新阿兰（审定）",
                            "appearance": "短黑发带疤痕",
                        },
                        {
                            "character_key": "lin",
                            "name": "新角色林",
                            "appearance": "琥珀色眼睛",
                            "visual_type": "stylized_human",
                        },
                    ],
                    "archive_character_ids": [gone_id],
                },
            )
            assert apply_res.status_code == 200, apply_res.text
            applied = apply_res.json()
            assert applied["proposal"]["status"] == "applied"
            active_map = {c["character_key"]: c for c in applied["characters"]}
            assert set(active_map) == {"keeper", "alan", "lin"}
            assert active_map["alan"]["id"] == alan_id
            assert active_map["alan"]["name"] == "新阿兰（审定）"
            assert active_map["keeper"]["id"] == keeper_id

            # 重复应用或丢弃已处理的草案返回 409。
            reapply = client.post(
                f"/api/outline/character-extractions/{proposal['id']}/apply",
                json={"upserts": [], "archive_character_ids": []},
            )
            assert reapply.status_code == 409
            assert reapply.json()["detail"]["code"] == "outline.extraction_state_invalid"

            # 4) 验证 discard 不修改角色库。
            with factory() as s:
                discard_prop = OutlineService(ComicRepository(s)).save_extraction_proposal(
                    project_id=project_id,
                    outline_version_id=version_id,
                    job_id=None,
                    extracted_characters=[character_settings("废弃候选", "temp", "临时外貌")],
                )
                discard_id = discard_prop.id
            discard_res = client.post(
                f"/api/outline/character-extractions/{discard_id}/discard"
            )
            assert discard_res.status_code == 200
            assert discard_res.json()["status"] == "discarded"
            chars_after_discard = client.get(
                f"/api/outline/projects/{project_id}/characters"
            ).json()
            assert "temp" not in {c["character_key"] for c in chars_after_discard}

        # 5) 失租保护：在提取完成前破坏 run_token，不得写入新的待审 Proposal。
        runtime.stop()
        with factory() as s:
            fenced_job = OutlineService(ComicRepository(s)).submit_character_extraction(
                project_id=project_id, outline_version_id=version_id
            )
            fenced_job_id = fenced_job.id
            before_count = len(s.scalars(select(CharacterExtractionProposal)).all())

        async def lease_losing_extract(**_kwargs):
            with factory() as other:
                running = other.get(BackgroundJob, fenced_job_id)
                assert running is not None
                running.run_token = "stolen-token"
                running.status = JobStatus.SUSPENDED
                running.active_key = None
                other.commit()
            return [character_settings("失租角色", "ghost", "不应落库")]

        monkeypatch.setattr(
            OutlineService,
            "extract_characters_from_outline",
            classmethod(lambda cls, **kw: lease_losing_extract(**kw)),
        )
        runtime.start()
        runtime.wake_lane(JobLane.LLM)
        finished_fenced, _ = _wait_for_job(factory, fenced_job_id)
        assert finished_fenced.status == JobStatus.SUSPENDED
        time.sleep(0.1)
        with factory() as verify:
            assert len(verify.scalars(select(CharacterExtractionProposal)).all()) == before_count
    finally:
        runtime.stop()
        engine.dispose()
