"""Stage 6 后台 Job 迁移回归测试：image_spec_compile 与 image_generation 的 202/SSE/互斥/暂停/无共享 Session/租约保护。"""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from copy import deepcopy
from datetime import timedelta
import http.client
import importlib.util
from io import BytesIO
import json
from pathlib import Path
import threading
import time
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.tests.job_test_helpers import preview_generation
from backend.api.image_generation import router as image_generation_router
from backend.api.image_specs import router as image_specs_router
from backend.api.jobs import router as jobs_router
from backend.config import sqlite_url_for_path
from backend.db.base import Base
from backend.db.engine import create_db_engine
from backend.db.session import create_session_factory, get_session, get_session_factory
from backend.jobs.handlers.image_generation import ImageGenerationHandler
from backend.jobs.handlers.image_spec_compile import ImageSpecCompileHandler
from backend.jobs.notifier import InMemoryEventNotifier
from backend.jobs.registry import JobRegistry
from backend.jobs.repository import JobRepository
from backend.jobs.runner import JobRuntime, get_job_runtime
from backend.models.comic import (
    ComicImage,
    ComicPage,
    ComicProject,
    ComicScript,
    ConversationSession,
    GenerationRun,
    GenerationTask,
    ImageGenerationToolPreset,
    ImageSpec,
    ImageSpecCompilation,
    LLMConfig,
    OutfitVariant,
    OutlineVersion,
    ProjectCharacter,
    ProjectProp,
    ProjectScene,
    ScriptSection,
    ScriptSectionCharacter,
    VisualAsset,
)
from backend.models.enums import (
    ApprovalStatus,
    ComicPageStatus,
    CompilationStatus,
    GenerationRunStatus,
    GenerationTaskStatus,
    ImageGenerationProvider,
    ImagePromptType,
    JobKind,
    JobLane,
    JobStatus,
    JobTargetType,
    LLMProvider,
    OutlineVersionStatus,
    PageScriptReviewStatus,
    ScriptPlanStatus,
    ScriptSectionWritingStatus,
    SessionPurpose,
    VisualAssetRole,
    VisualAssetSource,
    VisualEntityType,
)
from backend.models.time import utc_now
from backend.repositories.comic_repository import ComicRepository
from backend.repositories.image_spec_repository import ImageSpecRepository
from backend.services.image_generation_service import ImageGenerationService
from backend.services.image_spec_service import ImageSpecService
from backend.services.renderer_backends import ComfyUIBackend
from backend.storage import LocalObjectStore, get_object_store
from backend.storage.ingest import ImageIngestService
from backend.tests.job_test_helpers import make_image_generation_handler, run_submitted_job


def _png(color=(40, 70, 100)) -> bytes:
    content = BytesIO()
    Image.new("RGB", (16, 16), color).save(content, format="PNG")
    return content.getvalue()


class FakeShotPlannerAgent:
    VERSION = "test"

    def __init__(self, *, prompt_type=ImagePromptType.NATURAL_LANGUAGE, **_kwargs):
        self.prompt_type = ImagePromptType(prompt_type)

    async def plan(self, *, snapshot, **_kwargs):
        return {
            "subjects": [
                {
                    "character_key": character["character_key"],
                    "reference_view": "three_quarter",
                    "reference_framing": "half_body",
                    "region": {"x": 0.1, "y": 0.1, "width": 0.5, "height": 0.8},
                    "depth_order": 1,
                    "visible_prop_keys": [],
                }
                for character in snapshot["characters"]
            ],
            "scene": {
                "background_visible": True,
                "visible_prop_keys": [],
            },
            "positive_prompt": "Medium shot of Alice checking the generator in the workshop.",
            "control_requirements": [],
            "warnings": [],
        }


class BatchShotPlanner(FakeShotPlannerAgent):
    async def plan(self, *, page, snapshot, **kwargs):
        plan = await super().plan(page=page, snapshot=snapshot, **kwargs)
        plan["scene"]["visible_prop_keys"] = ["brass_key"] if page["page_no"] == 2 else []
        for subject in plan["subjects"]:
            subject["visible_prop_keys"] = []
        return plan


class FakeComfyClient:
    def __init__(self):
        self.base_url = "http://mock-comfy.invalid"
        self.uploads = []
        self.queued = []

    def upload_image(self, **kwargs):
        self.uploads.append(kwargs)
        return f"mock-upload-{len(self.uploads)}.png"

    def queue_prompt(self, workflow):
        self.queued.append(deepcopy(workflow))
        return f"mock-request-{len(self.queued)}"

    def get_history(self, external_id):
        return {
            external_id: {
                "status": {"completed": True, "status_str": "success"},
                "outputs": {
                    "save": {
                        "images": [
                            {"filename": f"{external_id}.png", "type": "output"}
                        ]
                    }
                },
            }
        }

    def get_queue(self):
        return {"queue_running": [], "queue_pending": []}

    def extract_output_images(self, _history, external_id):
        return [{"filename": f"{external_id}.png", "subfolder": "", "type": "output"}]

    def extract_execution_error(self, _history, _external_id):
        return None

    def download_view_image(self, **_kwargs):
        return _png()


def _preset(transport="json_data_url", capacity=3, comfy=False):
    return ImageGenerationToolPreset(
        name="mock",
        provider=(
            ImageGenerationProvider.COMFYUI
            if comfy
            else ImageGenerationProvider.OPENAI_IMAGES_COMPATIBLE
        ),
        prompt_type=ImagePromptType.NATURAL_LANGUAGE,
        api_base_url="https://mock.invalid/v1",
        model="mock-model",
        endpoint_path="/images/generations",
        seed_field_name="seed",
        negative_prompt_field_name="negative",
        capabilities={
            "features": ["txt2img", "reference_image"],
            "reference_images": {
                "max_images": capacity,
                "transport": "none" if comfy else transport,
                "label_format": "image_N",
                "edit_endpoint_path": "/images/edits",
                "image_field_name": "images",
            },
        },
        bindings={
            "bindings": [
                {"source": "prompt.positive", "node_id": "1", "input_name": "text"},
                {"source": "render.seed", "node_id": "2", "input_name": "seed"},
            ],
            "reference_slots": [
                {
                    "node_id": str(index + 3),
                    "input_name": "image",
                    "disconnect": [{"node_id": "10", "input_name": f"image{index + 1}"}],
                }
                for index in range(3)
            ],
        },
        workflow={
            "1": {"inputs": {"text": "old"}},
            "2": {"inputs": {"seed": 0}},
            **{
                str(index + 3): {"inputs": {"image": "example.png"}}
                for index in range(3)
            },
            "10": {
                "inputs": {
                    f"image{index + 1}": [str(index + 3), 0] for index in range(3)
                }
            },
        },
    )


def _seed_project(session: Session, store: LocalObjectStore | None = None):
    resolved_store = store or get_object_store()
    if session.scalar(select(LLMConfig).where(LLMConfig.is_active.is_(True))) is None:
        session.add(
            LLMConfig(
                name="Stage6 LLM",
                provider=LLMProvider.OPENAI_COMPATIBLE,
                base_url="http://localhost/v1",
                model_names=["test-model"],
                default_model="test-model",
                api_key="test-key",
                is_active=True,
            )
        )
    project = ComicProject(title="Consistency")
    conversation = ConversationSession(
        project=project,
        thread_id="thread-1",
        purpose=SessionPurpose.OUTLINE,
    )
    outline = OutlineVersion(
        project=project,
        session=conversation,
        version_no=1,
        content="Alice repairs an old generator.",
        status=OutlineVersionStatus.ACTIVE,
        confirmed_at=utc_now(),
    )
    character = ProjectCharacter(
        project=project,
        character_key="alice",
        name="Alice",
        role="mechanic",
        appearance="amber eyes and a small left-eyebrow scar",
        default_hairstyle="short dark hair",
        default_clothing="navy work coat",
    )
    scene = ProjectScene(
        project=project,
        scene_key="workshop",
        name="Old Workshop",
        environment_details="brick walls and brass workbench",
        status=ApprovalStatus.APPROVED,
        approved_at=utc_now(),
    )
    prop = ProjectProp(
        project=project,
        prop_key="brass_key",
        name="Brass Key",
        description="heavy engraved brass key",
        status=ApprovalStatus.APPROVED,
        approved_at=utc_now(),
    )
    session.add_all([project, conversation, outline, character, scene, prop])
    session.flush()

    outfit = OutfitVariant(
        project_id=project.id,
        character_id=character.id,
        key="repair_coat",
        name="Repair Coat",
        garment_components=["blue work coat"],
        colors=["navy blue"],
        status=ApprovalStatus.APPROVED,
        approved_at=utc_now(),
    )
    script = ComicScript(
        project_id=project.id,
        outline_version_id=outline.id,
        title="Stage6 Script",
        total_pages=2,
        plan_status=ScriptPlanStatus.CONFIRMED,
        plan_confirmed_at=utc_now(),
    )
    session.add_all([outfit, script])
    session.flush()

    section = ScriptSection(
        script_id=script.id,
        section_no=1,
        page_start=1,
        page_end=2,
        title="Opening",
        description="Workshop repair",
        writing_status=ScriptSectionWritingStatus.COMPLETED,
    )
    section.scenes.append(scene)
    session.add(section)
    session.flush()

    sec_char = ScriptSectionCharacter(
        section_id=section.id,
        character_id=character.id,
        outfit_variant_id=outfit.id,
        current_hairstyle="short dark hair",
        current_clothing="blue work coat",
        temporary_changes="focused",
    )
    session.add(sec_char)
    session.flush()

    pages: list[ComicPage] = []
    for pno in (1, 2):
        page = ComicPage(
            project_id=project.id,
            script_id=script.id,
            section_id=section.id,
            planned_scene_id=scene.id,
            scene_id=scene.id,
            plan_beat=f"Beat {pno}",
            page_no=pno,
            visual_description=f"Repair step {pno}: Alice checks the generator in the workshop wearing a repair coat.",
            composition="medium shot",
            temporary_state="",
            dialogue="No text",
            scene_conditions={
                "time_of_day": "night",
                "weather": "rain",
                "lighting": "warm desk lamp",
                "atmosphere": "tense",
            },
            status=ComicPageStatus.SCRIPT_READY,
            script_review_status=PageScriptReviewStatus.PASSED,
        )
        page.visual_characters.append(sec_char)
        session.add(page)
        pages.append(page)
    session.flush()

    ingest = ImageIngestService(session, resolved_store)
    char_img = ingest.ingest(_png((15, 45, 75)))
    scene_img = ingest.ingest(_png((30, 45, 75)))
    prop_img = ingest.ingest(_png((45, 45, 75)))
    session.add_all(
        [
            VisualAsset(
                project_id=project.id,
                entity_type=VisualEntityType.CHARACTER,
                character_id=character.id,
                outfit_variant_id=outfit.id,
                role=VisualAssetRole.IDENTITY_FULL_BODY,
                object_id=char_img.stored_object.id,
                mime_type=char_img.content_type,
                sha256=char_img.sha256,
                width=char_img.width,
                height=char_img.height,
                status=ApprovalStatus.APPROVED,
                source=VisualAssetSource.UPLOAD,
            ),
            VisualAsset(
                project_id=project.id,
                entity_type=VisualEntityType.SCENE,
                scene_id=scene.id,
                role=VisualAssetRole.SCENE_MASTER,
                object_id=scene_img.stored_object.id,
                mime_type=scene_img.content_type,
                sha256=scene_img.sha256,
                width=scene_img.width,
                height=scene_img.height,
                status=ApprovalStatus.APPROVED,
                source=VisualAssetSource.UPLOAD,
            ),
            VisualAsset(
                project_id=project.id,
                entity_type=VisualEntityType.PROP,
                prop_id=prop.id,
                role=VisualAssetRole.PROP_REFERENCE,
                object_id=prop_img.stored_object.id,
                mime_type=prop_img.content_type,
                sha256=prop_img.sha256,
                width=prop_img.width,
                height=prop_img.height,
                status=ApprovalStatus.APPROVED,
                source=VisualAssetSource.UPLOAD,
            ),
        ]
    )
    session.commit()
    return script, pages


def _wait_until(predicate, *, timeout: float = 10.0, interval: float = 0.03) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(interval)
    raise AssertionError("Timed out waiting for condition")


def _parse_sse(text: str) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for block in text.replace("\r\n", "\n").split("\n\n"):
        lines = [line for line in block.split("\n") if line and not line.startswith(":")]
        if not lines:
            continue
        event_id: str | None = None
        event_name: str | None = None
        data_lines: list[str] = []
        for line in lines:
            if line.startswith("id:"):
                event_id = line[3:].strip()
            elif line.startswith("event:"):
                event_name = line[6:].strip()
            elif line.startswith("data:"):
                data_lines.append(line[5:].strip())
        if event_name is None:
            continue
        payload = json.loads("\n".join(data_lines)) if data_lines else {}
        events.append({"id": event_id, "event": event_name, "data": payload})
    return events


def _create_file_db(tmp_path: Path, name: str):
    db_path = tmp_path / name
    engine = create_db_engine(sqlite_url_for_path(db_path))
    Base.metadata.create_all(engine)
    factory = create_session_factory(engine)
    store = LocalObjectStore(tmp_path / f"{name}-objects")
    return engine, factory, store


def _seed_generation_assets_and_preset(session: Session, store: LocalObjectStore):
    script, pages = _seed_project(session, store=store)
    preset = _preset(comfy=True, capacity=3)
    bindings, workflow = deepcopy(preset.bindings), deepcopy(preset.workflow)
    bindings["bindings"].extend(
        [
            {"source": "prompt.negative", "node_id": "6", "input_name": "text"},
            {"source": "render.width", "node_id": "50", "input_name": "width"},
            {"source": "render.height", "node_id": "50", "input_name": "height"},
        ]
    )
    workflow["6"] = {"inputs": {"text": "old negative"}}
    workflow["50"] = {"inputs": {"width": 1024, "height": 1536}}
    preset.bindings, preset.workflow = bindings, workflow
    session.add(preset)
    session.commit()
    return script.id, [page.id for page in pages], preset.id


def _render_fixture(factory, render_id):
    """这些测试从已有绘制素材开始，为合成的绘制数据创建作者端归属。"""
    from backend.models.comic import ComicScript, ComicProject, DrawingVersion
    with factory() as db:
        target = db.get(ComicScript, render_id)
        source = ComicScript(project=ComicProject(title="Source"), title="Script", total_pages=target.total_pages)
        db.add(source)
        db.flush()
        version = DrawingVersion(script_id=source.id, render_project_id=target.project_id,
                                 render_script_id=target.id, name="A")
        db.add(version)
        db.commit()
        return {"drawing_version_id": version.id}


def _build_stage6_app(
    factory,
    store: LocalObjectStore,
    monkeypatch,
    *,
    comfy_client: FakeComfyClient | None = None,
    start_runtime: bool = True,
):
    client = comfy_client or FakeComfyClient()
    registry = JobRegistry()
    registry.register(ImageSpecCompileHandler())
    registry.register(make_image_generation_handler(client))
    notifier = InMemoryEventNotifier()
    runtime = JobRuntime(
        session_factory=factory,
        registry=registry,
        notifier=notifier,
        store_factory=lambda: store,
        lease_seconds=10.0,
        lease_renew_seconds=2.0,
        reconcile_interval_seconds=2.0,
        poll_interval_seconds=0.05,
    )

    monkeypatch.setattr("backend.api.jobs.get_job_runtime", lambda: runtime)
    monkeypatch.setattr("backend.api.jobs.get_session_factory", lambda: factory)
    monkeypatch.setattr("backend.api.image_specs.get_job_runtime", lambda: runtime)
    monkeypatch.setattr("backend.api.image_generation.get_job_runtime", lambda: runtime)
    monkeypatch.setattr("backend.storage.get_object_store", lambda: store)
    monkeypatch.setattr("backend.services.image_generation_service.get_object_store", lambda: store)

    orig_img_service = ImageGenerationService.__init__

    def _patched_init(self, repository, *, comfy_client=None, store=None):
        orig_img_service(self, repository, comfy_client=comfy_client or client, store=store or store_ref)

    store_ref = store
    monkeypatch.setattr(ImageGenerationService, "__init__", _patched_init)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if start_runtime:
            runtime.start()
        try:
            yield
        finally:
            if start_runtime:
                runtime.stop()

    app = FastAPI(lifespan=lifespan)
    app.include_router(jobs_router)
    app.include_router(image_specs_router)
    app.include_router(image_generation_router)

    def _override_db():
        db = factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_session] = _override_db
    app.dependency_overrides[get_session_factory] = lambda: factory
    app.dependency_overrides[get_job_runtime] = lambda: runtime

    return app, runtime, client


def test_image_spec_compile_202_sse_replay_and_single_get(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr("backend.services.image_spec_service.ShotPlannerAgent", FakeShotPlannerAgent)
    engine, factory, store = _create_file_db(tmp_path, "spec-202.sqlite3")
    try:
        with factory() as session:
            task, _pages = _seed_project(session, store=store)
            task_id = task.id
            page_ids = [page.id for page in _pages]

        app, _runtime, _client = _build_stage6_app(factory, store, monkeypatch)
        with TestClient(app) as http:
            http.params = _render_fixture(factory, task_id)
            # 旧路由与 POST-SSE 路由均已移除。
            legacy = http.post(f"/api/image-specs/script-tasks/{task_id}/compile/stream", json={})
            assert legacy.status_code == 404
            legacy_old = http.post(f"/api/image-specs/script-tasks/{task_id}/compile", json={})
            assert legacy_old.status_code == 404

            resp = http.post(
                f"/api/image-specs/scripts/{task_id}/compile",
                json={"concurrency": 2, "page_ids": page_ids},
            )
            assert resp.status_code == 202
            body = resp.json()
            job = body["job"]
            compilation = body["task"]
            assert job["kind"] == JobKind.IMAGE_SPEC_COMPILE.value
            assert job["lane"] == JobLane.LLM.value
            assert job["target_type"] == JobTargetType.IMAGE_SPEC_COMPILATION.value
            assert job["target_id"] == compilation["id"]

            _wait_until(
                lambda: http.get(f"/api/jobs/{job['id']}").json()["status"]
                == JobStatus.SUCCEEDED.value
            )

            single = http.get(f"/api/image-specs/compilations/{compilation['id']}")
            assert single.status_code == 200
            single_body = single.json()
            assert single_body["status"] == CompilationStatus.SUCCEEDED.value
            assert single_body["completed_specs"] == 2
            assert single_body["total_specs"] == 2

            full_sse = http.get(f"/api/jobs/{job['id']}/events")
            assert full_sse.status_code == 200
            events = _parse_sse(full_sse.text)
            assert events[-1]["event"] == "done"
            progress_kinds = [
                ev["data"].get("kind") for ev in events if ev["event"] == "progress"
            ]
            assert "start" in progress_kinds
            assert progress_kinds.count("page_done") == 2

            # Last-Event-ID 断线重放只补发增量事件。
            mid_seq = int(events[2]["id"])
            replay_sse = http.get(
                f"/api/jobs/{job['id']}/events",
                headers={"Last-Event-ID": str(mid_seq)},
            )
            assert replay_sse.status_code == 200
            replayed = _parse_sse(replay_sse.text)
            assert replayed[-1]["event"] == "done"
            replayed_ids = [int(ev["id"]) for ev in replayed if ev["id"] is not None]
            assert all(seq > mid_seq for seq in replayed_ids)
            full_ids = [int(ev["id"]) for ev in events if ev["id"] is not None]
            assert replayed_ids == [seq for seq in full_ids if seq > mid_seq]
    finally:
        engine.dispose()


def test_image_spec_compile_duplicate_409_and_cooperative_suspend_under_1s(
    tmp_path: Path, monkeypatch
) -> None:
    started = threading.Event()
    cancelled_seen = threading.Event()

    class BlockingShotPlanner(FakeShotPlannerAgent):
        async def plan(self, *, page, snapshot, **kwargs):
            started.set()
            try:
                await asyncio.sleep(30.0)
            except asyncio.CancelledError:
                cancelled_seen.set()
                raise
            return await super().plan(page=page, snapshot=snapshot, **kwargs)

    monkeypatch.setattr("backend.services.image_spec_service.ShotPlannerAgent", BlockingShotPlanner)
    engine, factory, store = _create_file_db(tmp_path, "spec-suspend.sqlite3")
    try:
        with factory() as session:
            task, _pages = _seed_project(session, store=store)
            task_id = task.id
            page_ids = [page.id for page in _pages]

        app, _runtime, _client = _build_stage6_app(factory, store, monkeypatch)
        with TestClient(app) as http:
            http.params = _render_fixture(factory, task_id)
            first = http.post(
                f"/api/image-specs/scripts/{task_id}/compile",
                json={"concurrency": 2, "page_ids": page_ids},
            )
            assert first.status_code == 202
            job_id = first.json()["job"]["id"]
            compilation_id = first.json()["task"]["id"]
            assert started.wait(timeout=5.0)

            # 同一 script 重复提交必须返回 409 且不留孤儿 compilation 行。
            dup = http.post(
                f"/api/image-specs/scripts/{task_id}/compile",
                json={"concurrency": 2, "page_ids": page_ids},
            )
            assert dup.status_code == 409
            assert dup.json()["detail"]["code"] == "job.already_active"
            with factory() as check_session:
                compilations = check_session.scalars(select(ImageSpecCompilation)).all()
                assert [item.id for item in compilations] == [compilation_id]

            # 暂停在途编译必须在 <1s 内取消 LLM 任务并落入 suspended。
            t0 = time.monotonic()
            suspend_resp = http.post(f"/api/jobs/{job_id}/suspend")
            assert suspend_resp.status_code == 200
            _wait_until(
                lambda: http.get(f"/api/jobs/{job_id}").json()["status"]
                == JobStatus.SUSPENDED.value,
                timeout=1.0,
            )
            elapsed = time.monotonic() - t0
            assert elapsed < 1.0
            assert cancelled_seen.wait(timeout=1.0)

            comp_resp = http.get(f"/api/image-specs/compilations/{compilation_id}")
            assert comp_resp.status_code == 200
            assert comp_resp.json()["status"] == CompilationStatus.SUSPENDED.value
            assert comp_resp.json()["error_code"] is None
            assert comp_resp.json()["error_message"] is None
    finally:
        engine.dispose()


@pytest.mark.asyncio
async def test_image_spec_compile_concurrent_plan_page_uses_no_shared_session(
    tmp_path: Path, monkeypatch
) -> None:
    """并发 plan_page 仅消费纯快照且各写库动作使用独立短 Session，绝不共享同一 Session。"""

    engine, factory, store = _create_file_db(tmp_path, "spec-concurrency.sqlite3")
    try:
        with factory() as session:
            task, pages = _seed_project(session, store=store)
            base_page = pages[0]
            for extra_no in (3, 4):
                extra = ComicPage(
                    project_id=base_page.project_id,
                    script_id=base_page.script_id,
                    section_id=base_page.section_id,
                    planned_scene_id=base_page.planned_scene_id,
                    scene_id=base_page.scene_id,
                    plan_beat=f"Beat {extra_no}",
                    page_no=extra_no,
                    visual_description=f"Repair step {extra_no}: Alice checks the generator in the workshop.",
                    composition="medium shot",
                    temporary_state="",
                    dialogue="No text",
                    scene_conditions=deepcopy(base_page.scene_conditions),
                    status=ComicPageStatus.SCRIPT_READY,
                    script_review_status=PageScriptReviewStatus.PASSED,
                )
                extra.visual_characters.extend(base_page.visual_characters)
                session.add(extra)
            session.commit()
            task_id = task.id

        active = 0
        peak = 0
        all_four_in_flight = asyncio.Event()
        persist_session_ids: list[int] = []
        observed_snapshot_types: list[type] = []

        class ConcurrentProbePlanner(FakeShotPlannerAgent):
            async def plan(self, *, page, snapshot, **kwargs):
                nonlocal active, peak
                observed_snapshot_types.append(type(page))
                assert isinstance(page, dict) and isinstance(snapshot, dict)
                active += 1
                peak = max(peak, active)
                if active == 4:
                    all_four_in_flight.set()
                try:
                    await asyncio.wait_for(all_four_in_flight.wait(), timeout=3.0)
                    return await super().plan(page=page, snapshot=snapshot, **kwargs)
                finally:
                    active -= 1

        live_persist_sessions: set[int] = set()
        shared_session_detected = False
        session_lock = threading.Lock()
        orig_persist = ImageSpecService.persist_page_result

        def _spy_persist(self, *args, **kwargs):
            nonlocal shared_session_detected
            sid = id(self.repository.session)
            with session_lock:
                if sid in live_persist_sessions:
                    shared_session_detected = True
                live_persist_sessions.add(sid)
                persist_session_ids.append(sid)
            try:
                return orig_persist(self, *args, **kwargs)
            finally:
                with session_lock:
                    live_persist_sessions.discard(sid)

        monkeypatch.setattr("backend.services.image_spec_service.ShotPlannerAgent", ConcurrentProbePlanner)
        monkeypatch.setattr(ImageSpecService, "persist_page_result", _spy_persist)

        with factory() as session:
            service = ImageSpecService(ImageSpecRepository(session))
            compilation, job = service.submit_compile_task(
                script_id=task_id,
                shot_planner_preset_id=None,
                prompt_type=ImagePromptType.NATURAL_LANGUAGE,
                concurrency=4,
            )
            compilation_id = compilation.id
            final_job, _events = await run_submitted_job(
                session,
                job.id,
                ImageSpecCompileHandler(),
                store=store,
            )
            assert final_job.status == JobStatus.SUCCEEDED
            assert peak == 4
            assert len(observed_snapshot_types) == 4
            assert len(persist_session_ids) == 4
            assert shared_session_detected is False
            # 每次落库都在独立短会话中执行，不复用请求期 submit session。
            assert id(session) not in persist_session_ids

        with factory() as verify_session:
            refreshed = verify_session.get(ImageSpecCompilation, compilation_id)
            assert refreshed is not None
            assert refreshed.status == CompilationStatus.SUCCEEDED
            assert refreshed.completed_specs == 4
            assert len(verify_session.scalars(select(ImageSpec)).all()) == 4
    finally:
        engine.dispose()


@pytest.mark.asyncio
async def test_image_spec_compile_lease_fencing_rejects_stale_writes(
    tmp_path: Path, monkeypatch
) -> None:
    entered = asyncio.Event()
    release = asyncio.Event()

    class PausedPlanner(FakeShotPlannerAgent):
        async def plan(self, *, page, snapshot, **kwargs):
            entered.set()
            await release.wait()
            return await super().plan(page=page, snapshot=snapshot, **kwargs)

    monkeypatch.setattr("backend.services.image_spec_service.ShotPlannerAgent", PausedPlanner)
    engine, factory, store = _create_file_db(tmp_path, "spec-lease.sqlite3")
    try:
        with factory() as session:
            task, _pages = _seed_project(session, store=store)
            service = ImageSpecService(ImageSpecRepository(session))
            compilation, job = service.submit_compile_task(
                script_id=task.id,
                shot_planner_preset_id=None,
                prompt_type=ImagePromptType.NATURAL_LANGUAGE,
                concurrency=1,
            )
            compilation_id = compilation.id
            job_id = job.id

        with factory() as run_session:
            runner = asyncio.create_task(
                run_submitted_job(
                    run_session,
                    job_id,
                    ImageSpecCompileHandler(),
                    store=store,
                )
            )
            await asyncio.wait_for(entered.wait(), timeout=3.0)

            # 模拟租约过期被回收并对账。
            with factory() as reconcile_session:
                repo = JobRepository(reconcile_session)
                current = repo.get_job(job_id)
                assert current is not None
                current.lease_expires_at = utc_now() - timedelta(seconds=5)
                token = str(current.run_token or "")
                reconcile_session.commit()
                handler = ImageSpecCompileHandler()
                reconciled = repo.reconcile_expired_job(
                    job_id,
                    expected_run_token=token,
                    now=utc_now(),
                    on_interrupted=lambda s, j: handler.reconcile_interrupted(s, j),
                )
                assert reconciled is not None

            # 失租后的旧 worker 醒来尝试落库，必须被 run_token 租约保护拦截，零脏写入。
            release.set()
            final_job, _events = await runner
            assert final_job.status == JobStatus.SUSPENDED
            assert final_job.error_code == "job.interrupted"

        with factory() as verify_session:
            comp = verify_session.get(ImageSpecCompilation, compilation_id)
            assert comp is not None
            assert comp.status == CompilationStatus.SUSPENDED
            assert comp.error_code == "image_spec.compilation_interrupted"
            assert comp.error_message is None
            assert comp.completed_specs == 0
            assert verify_session.scalars(select(ImageSpec)).all() == []
    finally:
        engine.dispose()


from backend.tests.job_test_helpers import generation_input


def test_image_generation_202_endpoints_sse_replay_and_removed_routes(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setattr("backend.services.image_spec_service.ShotPlannerAgent", BatchShotPlanner)
    engine, factory, store = _create_file_db(tmp_path, "gen-202.sqlite3")
    try:
        with factory() as session:
            task_id, page_ids, preset_id = _seed_generation_assets_and_preset(session, store)

        app, _runtime, client = _build_stage6_app(factory, store, monkeypatch)
        with TestClient(app) as http:
            http.params = _render_fixture(factory, task_id)
            # 确认旧 /stream 与旧 /tasks/{id}/suspend 路由已删除。
            for legacy_path in (
                f"/api/image-generation/script-tasks/{task_id}/generate/stream",
                f"/api/image-generation/script-tasks/{task_id}/continue/stream",
                "/api/image-generation/batches/1/continue/stream",
                f"/api/image-generation/pages/{page_ids[0]}/generate/stream",
                "/api/image-generation/tasks/1/suspend",
            ):
                assert http.post(legacy_path, json={}).status_code == 404

            # 先通过后台 Job 编译 ImageSpec。
            compile_resp = http.post(
                f"/api/image-specs/scripts/{task_id}/compile",
                json={"concurrency": 2, "page_ids": page_ids},
            )
            assert compile_resp.status_code == 202
            compile_job_id = compile_resp.json()["job"]["id"]
            _wait_until(
                lambda: http.get(f"/api/jobs/{compile_job_id}").json()["status"]
                == JobStatus.SUCCEEDED.value
            )

            # 1) 整批出图 POST -> 202
            gen_resp = http.post(
                f"/api/image-generation/scripts/{task_id}/generate",
                json=generation_input(http, task_id, preset_id),
            )
            assert gen_resp.status_code == 202
            gen_body = gen_resp.json()
            job = gen_body["job"]
            batch = gen_body["task"]
            assert job["kind"] == JobKind.IMAGE_GENERATION.value
            assert job["lane"] == JobLane.RENDER.value
            assert job["target_type"] == JobTargetType.GENERATION_TASK.value
            assert job["target_id"] == batch["id"]

            _wait_until(
                lambda: http.get(f"/api/jobs/{job['id']}").json()["status"]
                == JobStatus.SUCCEEDED.value
            )
            batch_resp = http.get(f"/api/image-generation/batches/{batch['id']}")
            assert batch_resp.status_code == 200
            assert batch_resp.json()["status"] == GenerationTaskStatus.SUCCEEDED.value
            assert len(client.queued) == 2

            # SSE 事件与 Last-Event-ID 重放。
            full_sse = http.get(f"/api/jobs/{job['id']}/events")
            assert full_sse.status_code == 200
            events = _parse_sse(full_sse.text)
            assert events[-1]["event"] == "done"
            stages = [ev["data"].get("stage") for ev in events if ev["event"] == "progress"]
            assert "start" in stages
            assert stages.count("page_done") == 2

            mid_seq = int(events[3]["id"])
            replay = _parse_sse(
                http.get(
                    f"/api/jobs/{job['id']}/events",
                    headers={"Last-Event-ID": str(mid_seq)},
                ).text
            )
            assert replay[-1]["event"] == "done"
            assert all(int(ev["id"]) > mid_seq for ev in replay if ev["id"] is not None)

            # 2) 单页追加生成 POST -> 202
            page_resp = http.post(
                f"/api/image-generation/pages/{page_ids[0]}/generate",
                json=generation_input(http, task_id, preset_id, page_ids[0]),
            )
            assert page_resp.status_code == 202
            page_job_id = page_resp.json()["job"]["id"]
            _wait_until(
                lambda: http.get(f"/api/jobs/{page_job_id}").json()["status"]
                == JobStatus.SUCCEEDED.value
            )
            assert len(client.queued) == 3
    finally:
        engine.dispose()


def test_image_generation_suspend_queued_under_1s_and_continue_conflict(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setattr("backend.services.image_spec_service.ShotPlannerAgent", BatchShotPlanner)
    engine, factory, store = _create_file_db(tmp_path, "gen-suspend.sqlite3")
    try:
        with factory() as session:
            task_id, _page_ids, preset_id = _seed_generation_assets_and_preset(session, store)

        # 不启动后台 runner：先验证 queued 暂停与重复续跑 409，再手动驱动 runner 完结。
        app, _runtime, client = _build_stage6_app(
            factory, store, monkeypatch, start_runtime=False
        )
        with TestClient(app) as http:
            http.params = _render_fixture(factory, task_id)
            # 用同步测试 helper 先编译好规格。
            with factory() as session:
                spec_service = ImageSpecService(ImageSpecRepository(session))
                _comp, spec_job = spec_service.submit_compile_task(
                    script_id=task_id,
                    shot_planner_preset_id=None,
                    prompt_type=ImagePromptType.NATURAL_LANGUAGE,
                    concurrency=2,
                )
                asyncio.run(
                    run_submitted_job(session, spec_job.id, ImageSpecCompileHandler(), store=store)
                )

            gen_resp = http.post(
                f"/api/image-generation/scripts/{task_id}/generate",
                json=generation_input(http, task_id, preset_id),
            )
            assert gen_resp.status_code == 202
            batch_id = gen_resp.json()["task"]["id"]
            job_id = gen_resp.json()["job"]["id"]

            # 排队期间暂停：必须立即 (<1s) 进入 suspended 且释放 active_key。
            t0 = time.monotonic()
            suspend_resp = http.post(f"/api/jobs/{job_id}/suspend")
            assert suspend_resp.status_code == 200
            assert suspend_resp.json()["status"] == JobStatus.SUSPENDED.value
            assert time.monotonic() - t0 < 1.0
            assert (
                http.get(f"/api/image-generation/batches/{batch_id}").json()["status"]
                == GenerationTaskStatus.SUSPENDED.value
            )

            # 续跑提交 202；同批次再次续跑为 409，按剧本续跑的入口不存在。
            cont1 = http.post(
                f"/api/image-generation/batches/{batch_id}/continue",
                json={"tool_preset_id": preset_id, "candidates_per_page": 1},
            )
            assert cont1.status_code == 202
            cont_job_id = cont1.json()["job"]["id"]

            cont_dup1 = http.post(
                f"/api/image-generation/batches/{batch_id}/continue",
                json={"tool_preset_id": preset_id, "candidates_per_page": 1},
            )
            assert cont_dup1.status_code == 409
            assert cont_dup1.json()["detail"]["code"] == "job.already_active"

            cont_dup2 = http.post(
                f"/api/image-generation/scripts/{task_id}/continue",
                json={"tool_preset_id": preset_id, "candidates_per_page": 1},
            )
            assert cont_dup2.status_code == 404

            # 执行续跑 Job 完成两页。
            with factory() as session:
                final_job, _events = asyncio.run(
                    run_submitted_job(
                        session,
                        cont_job_id,
                        make_image_generation_handler(client),
                        store=store,
                    )
                )
                assert final_job.status == JobStatus.SUCCEEDED
            assert len(client.queued) == 2
            assert (
                http.get(f"/api/image-generation/batches/{batch_id}").json()["status"]
                == GenerationTaskStatus.SUCCEEDED.value
            )
    finally:
        engine.dispose()


@pytest.mark.asyncio
async def test_image_generation_lease_fencing_rejects_stale_worker_writes(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setattr("backend.services.image_spec_service.ShotPlannerAgent", BatchShotPlanner)
    engine, factory, store = _create_file_db(tmp_path, "gen-lease.sqlite3")
    try:
        with factory() as session:
            task_id, _page_ids, preset_id = _seed_generation_assets_and_preset(session, store)
            spec_service = ImageSpecService(ImageSpecRepository(session))
            _comp, spec_job = spec_service.submit_compile_task(
                script_id=task_id,
                shot_planner_preset_id=None,
                prompt_type=ImagePromptType.NATURAL_LANGUAGE,
                concurrency=1,
            )
            await run_submitted_job(session, spec_job.id, ImageSpecCompileHandler(), store=store)

        client = FakeComfyClient()
        entered = asyncio.Event()
        release = asyncio.Event()
        original_wait = ComfyUIBackend.wait

        async def paused_wait(backend, submission, **kwargs):
            entered.set()
            await release.wait()
            return await original_wait(backend, submission, **kwargs)

        monkeypatch.setattr(ComfyUIBackend, "wait", paused_wait)

        with factory() as session:
            service = ImageGenerationService(ComicRepository(session), comfy_client=client, store=store)
            batch, job = service.submit_generate_for_script(
                **preview_generation(service, preset_id, script_id=task_id),
                script_id=task_id,
                tool_preset_id=preset_id,
                candidates_per_page=1,
            )
            batch_id = batch.id
            job_id = job.id

        with factory() as run_session:
            runner = asyncio.create_task(
                run_submitted_job(
                    run_session,
                    job_id,
                    make_image_generation_handler(client),
                    store=store,
                )
            )
            await asyncio.wait_for(entered.wait(), timeout=3.0)

            # 模拟租约过期回收与领域对账。
            with factory() as reconcile_session:
                repo = JobRepository(reconcile_session)
                current = repo.get_job(job_id)
                assert current is not None
                current.lease_expires_at = utc_now() - timedelta(seconds=5)
                token = str(current.run_token or "")
                reconcile_session.commit()
                handler = make_image_generation_handler(client)
                reconciled = repo.reconcile_expired_job(
                    job_id,
                    expected_run_token=token,
                    now=utc_now(),
                    on_interrupted=lambda s, j: handler.reconcile_interrupted(s, j),
                )
                assert reconciled is not None

            # 释放旧 worker 的 wait()：其产物落库必须被 run_token 租约检查拦截。
            release.set()
            final_job, _events = await runner
            assert final_job.status == JobStatus.SUSPENDED
            assert final_job.error_code == "job.interrupted"

        with factory() as verify_session:
            batch_row = verify_session.get(GenerationTask, batch_id)
            assert batch_row is not None
            assert batch_row.status == GenerationTaskStatus.SUSPENDED
            assert batch_row.error_code == "image_generation.runtime_interrupted"
            assert batch_row.error_message is None
            assert verify_session.scalars(select(ComicImage)).all() == []
            runs = verify_session.scalars(select(GenerationRun)).all()
            assert len(runs) == 1
            assert runs[0].status == GenerationRunStatus.RUNNING
    finally:
        engine.dispose()


def test_image_spec_compile_concurrent_submissions_only_one_wins_no_orphan(
    tmp_path: Path, monkeypatch
) -> None:
    """4 线程并发对同一 script_task 提交编译：仅 1 个成功建 Job，其余返回 409 且零孤儿编译记录。"""

    monkeypatch.setattr("backend.services.image_spec_service.ShotPlannerAgent", FakeShotPlannerAgent)
    engine, factory, _store = _create_file_db(tmp_path, "spec-concurrent-submit.sqlite3")
    try:
        with factory() as session:
            task, _pages = _seed_project(session, store=_store)
            ImageSpecService(ImageSpecRepository(session)).ensure_default_presets()
            task_id = task.id

        barrier = threading.Barrier(4)

        def _submit(_idx: int):
            with factory() as local_session:
                service = ImageSpecService(ImageSpecRepository(local_session))
                barrier.wait()
                try:
                    comp, job = service.submit_compile_task(
                        script_id=task_id,
                        shot_planner_preset_id=None,
                        prompt_type=ImagePromptType.NATURAL_LANGUAGE,
                        concurrency=2,
                    )
                    return (comp.id, job.id)
                except Exception as exc:
                    return exc

        with ThreadPoolExecutor(max_workers=4) as executor:
            results = list(executor.map(_submit, range(4)))

        winners = [item for item in results if isinstance(item, tuple)]
        errors = [item for item in results if isinstance(item, Exception)]
        assert len(winners) == 1
        assert len(errors) == 3
        for err in errors:
            assert getattr(err, "code", None) == "job.already_active"
            assert getattr(err, "status_code", None) == 409

        with factory() as verify_session:
            comps = verify_session.scalars(select(ImageSpecCompilation)).all()
            assert [c.id for c in comps] == [winners[0][0]]
    finally:
        engine.dispose()


def test_image_generation_continue_rejects_already_succeeded_batch(
    tmp_path: Path, monkeypatch
) -> None:
    """已完成批次不得被 /batches/{id}/continue 或 /script-tasks/{id}/continue 重置为 pending/suspended。"""

    monkeypatch.setattr("backend.services.image_spec_service.ShotPlannerAgent", BatchShotPlanner)
    engine, factory, store = _create_file_db(tmp_path, "gen-continue-succeeded.sqlite3")
    try:
        with factory() as session:
            task_id, _page_ids, preset_id = _seed_generation_assets_and_preset(session, store)
            scope = _render_fixture(factory, task_id)
            spec_service = ImageSpecService(ImageSpecRepository(session))
            _comp, spec_job = spec_service.submit_compile_task(
                script_id=task_id,
                shot_planner_preset_id=None,
                prompt_type=ImagePromptType.NATURAL_LANGUAGE,
                concurrency=2,
            )
            asyncio.run(
                run_submitted_job(session, spec_job.id, ImageSpecCompileHandler(), store=store)
            )

        app, _runtime, client = _build_stage6_app(
            factory, store, monkeypatch, start_runtime=False
        )
        with TestClient(app) as http:
            http.params = scope
            gen_resp = http.post(
                f"/api/image-generation/scripts/{task_id}/generate",
                json=generation_input(http, task_id, preset_id),
            )
            assert gen_resp.status_code == 202
            batch_id = gen_resp.json()["task"]["id"]
            job_id = gen_resp.json()["job"]["id"]
            with factory() as session:
                final_job, _ = asyncio.run(
                    run_submitted_job(
                        session,
                        job_id,
                        make_image_generation_handler(client),
                        store=store,
                    )
                )
                assert final_job.status == JobStatus.SUCCEEDED

            cont_batch = http.post(
                f"/api/image-generation/batches/{batch_id}/continue",
                json={"tool_preset_id": preset_id, "candidates_per_page": 1},
            )
            assert cont_batch.status_code == 409
            assert cont_batch.json()["detail"]["code"] == "image_generation.no_batch_to_continue"

            cont_task = http.post(
                f"/api/image-generation/scripts/{task_id}/continue",
                json={"tool_preset_id": preset_id, "candidates_per_page": 1},
            )
            assert cont_task.status_code == 404

            # 原批次保持 SUCCEEDED，且未留下任何新的活跃 Job。
            assert (
                http.get(f"/api/image-generation/batches/{batch_id}").json()["status"]
                == GenerationTaskStatus.SUCCEEDED.value
            )
            assert (
                http.get("/api/jobs", params={"target_type":"generation_task", "target_id":batch_id, "active":"true"}).json()["items"]
                == []
            )
    finally:
        engine.dispose()


@pytest.mark.asyncio
async def test_image_generation_multicandidate_recovery_guard_and_cancel_during_probe(
    tmp_path: Path, monkeypatch
) -> None:
    """单页多候选：候选 1 已成功、候选 2 失联仍在队列时拒绝续跑不覆盖状态；探测期取消即时生效，完成后无重复提交恢复。"""

    monkeypatch.setattr("backend.services.image_spec_service.ShotPlannerAgent", BatchShotPlanner)
    engine, factory, store = _create_file_db(tmp_path, "gen-multicandidate.sqlite3")
    try:
        with factory() as session:
            task_id, page_ids, preset_id = _seed_generation_assets_and_preset(session, store)
            spec_service = ImageSpecService(ImageSpecRepository(session))
            _comp, spec_job = spec_service.submit_compile_task(
                script_id=task_id,
                shot_planner_preset_id=None,
                prompt_type=ImagePromptType.NATURAL_LANGUAGE,
                concurrency=1,
            )
            await run_submitted_job(session, spec_job.id, ImageSpecCompileHandler(), store=store)

        client = FakeComfyClient()
        second_entered = asyncio.Event()
        wait_calls = 0
        original_wait = ComfyUIBackend.wait

        async def hang_on_second_candidate(backend, submission, **kwargs):
            nonlocal wait_calls
            wait_calls += 1
            if wait_calls == 2:
                second_entered.set()
                await asyncio.Event().wait()
            return await original_wait(backend, submission, **kwargs)

        monkeypatch.setattr(ComfyUIBackend, "wait", hang_on_second_candidate)

        with factory() as session:
            service = ImageGenerationService(ComicRepository(session), comfy_client=client, store=store)
            batch, job1 = service.submit_generate_for_page(
                **preview_generation(service, preset_id, page_id=page_ids[0]),
                page_id=page_ids[0],
                tool_preset_id=preset_id,
                candidates_per_page=2,
            )
            batch_id = batch.id
            job1_id = job1.id

        with factory() as run_session:
            runner = asyncio.create_task(
                run_submitted_job(
                    run_session,
                    job1_id,
                    make_image_generation_handler(client),
                    store=store,
                )
            )
            await asyncio.wait_for(second_entered.wait(), timeout=3.0)
            runner.cancel()
            with pytest.raises(asyncio.CancelledError):
                await runner

        monkeypatch.setattr(ComfyUIBackend, "wait", original_wait)
        with factory() as reconcile_session:
            repo = JobRepository(reconcile_session)
            current = repo.get_job(job1_id)
            assert current is not None
            current.lease_expires_at = utc_now() - timedelta(seconds=5)
            token = str(current.run_token or "")
            reconcile_session.commit()
            handler = make_image_generation_handler(client)
            assert (
                repo.reconcile_expired_job(
                    job1_id,
                    expected_run_token=token,
                    now=utc_now(),
                    on_interrupted=lambda s, j: handler.reconcile_interrupted(s, j),
                )
                is not None
            )
            runs = reconcile_session.scalars(select(GenerationRun).order_by(GenerationRun.id)).all()
            assert len(runs) == 2
            assert runs[0].status == GenerationRunStatus.SUCCEEDED
            assert runs[1].status == GenerationRunStatus.RUNNING
            run2_external_id = runs[1].external_request_id
            assert run2_external_id is not None

        # 1) 探测期间已取消时直接退出，不再调用 get_queue。
        probe_calls = 0

        def counting_queue():
            nonlocal probe_calls
            probe_calls += 1
            return {"queue_running": [[0, run2_external_id, {}, {}]], "queue_pending": []}

        monkeypatch.setattr(client, "get_queue", counting_queue)
        with factory() as session:
            service = ImageGenerationService(ComicRepository(session), comfy_client=client, store=store)
            _b, cancel_cont_job = service.submit_continue_for_batch(
                batch_task_id=batch_id,
                tool_preset_id=preset_id,
                candidates_per_page=2,
            )
            cancel_token = asyncio.Event()
            cancel_token.set()
            cancelled_job, _ = await run_submitted_job(
                session,
                cancel_cont_job.id,
                make_image_generation_handler(client),
                store=store,
                cancel_token=cancel_token,
            )
            assert cancelled_job.status == JobStatus.SUSPENDED
            assert probe_calls == 0

        # 2) 候选 2 仍在 ComfyUI 队列中：拒绝续跑、保留批次 SUSPENDED、不重复提交。
        with factory() as session:
            service = ImageGenerationService(ComicRepository(session), comfy_client=client, store=store)
            _b, busy_job_in = service.submit_continue_for_batch(
                batch_task_id=batch_id,
                tool_preset_id=preset_id,
                candidates_per_page=2,
            )
            busy_job, _ = await run_submitted_job(
                session,
                busy_job_in.id,
                make_image_generation_handler(client),
                store=store,
            )
            assert busy_job.status == JobStatus.FAILED
            assert busy_job.error_code == "image_generation.batch_busy"
            session.expire_all()
            assert session.get(GenerationTask, batch_id).status == GenerationTaskStatus.SUSPENDED
            assert len(client.queued) == 2

        # 3) ComfyUI 队列清空后，续跑直接复用候选 2 历史产物，不重复提交候选 1 或候选 2。
        monkeypatch.setattr(client, "get_queue", lambda: {"queue_running": [], "queue_pending": []})
        with factory() as session:
            service = ImageGenerationService(ComicRepository(session), comfy_client=client, store=store)
            _b, resume_job_in = service.submit_continue_for_batch(
                batch_task_id=batch_id,
                tool_preset_id=preset_id,
                candidates_per_page=2,
            )
            resume_job, _ = await run_submitted_job(
                session,
                resume_job_in.id,
                make_image_generation_handler(client),
                store=store,
            )
            assert resume_job.status == JobStatus.SUCCEEDED
            session.expire_all()
            assert session.get(GenerationTask, batch_id).status == GenerationTaskStatus.SUCCEEDED
            assert len(client.queued) == 2
            images = session.scalars(select(ComicImage).where(ComicImage.page_id == page_ids[0])).all()
            assert len(images) == 2
    finally:
        engine.dispose()


def test_mock_workspace_api_stage6_http_and_sse_contract() -> None:
    """实测 frontend/tests/mock_workspace_api.py 的 Stage 6 202/SSE/重放/暂停/page_ids/409 契约。"""

    mock_path = Path(__file__).resolve().parents[2] / "frontend" / "tests" / "mock_workspace_api.py"
    spec = importlib.util.spec_from_file_location("mock_workspace_api_stage6_test", mock_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    server = module.ThreadingHTTPServer(("127.0.0.1", 0), module.Handler)
    server.prompt_delay = 0
    server.job_delay = 0.0
    server.fail_prop_once = False
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    def _req(method: str, path: str, body: dict[str, Any] | None = None, headers: dict[str, str] | None = None):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            req_headers = dict(headers or {})
            payload = None
            if body is not None:
                payload = json.dumps(body).encode("utf-8")
                req_headers["Content-Type"] = "application/json"
            conn.request(method, path, body=payload, headers=req_headers)
            resp = conn.getresponse()
            raw = resp.read().decode("utf-8")
            return resp.status, raw
        finally:
            conn.close()

    try:
        # 1) ImageSpec 编译 202 + 单条查询 + SSE 重放。
        status_code, raw = _req("POST", "/api/image-specs/scripts/101/compile", {"concurrency": 2})
        assert status_code == 202
        compile_data = json.loads(raw)
        comp_id = compile_data["task"]["id"]
        compile_job_id = compile_data["job"]["id"]
        st_get, raw_get = _req("GET", f"/api/image-specs/compilations/{comp_id}")
        assert st_get == 200
        assert json.loads(raw_get)["id"] == comp_id

        st_sse, sse_text = _req("GET", f"/api/jobs/{compile_job_id}/events")
        assert st_sse == 200
        events = _parse_sse(sse_text)
        assert events[-1]["event"] == "done"

        # 2) 漫画出图按 page_ids 与 candidates_per_page=2 生成。
        st_gen, raw_gen = _req(
            "POST",
            "/api/image-generation/scripts/101/generate",
            {"tool_preset_id": 1, "page_ids": [1001], "candidates_per_page": 2},
        )
        assert st_gen == 202
        gen_data = json.loads(raw_gen)
        assert gen_data["task"]["batch_size"] == 2
        gen_events = _parse_sse(_req("GET", f"/api/jobs/{gen_data['job']['id']}/events")[1])
        image_events = [ev for ev in gen_events if ev["event"] == "progress" and ev["data"].get("stage") == "image"]
        assert len(image_events) == 2
        assert all(ev["data"]["page_id"] == 1001 for ev in image_events)
        assert gen_events[-1]["event"] == "done"

        # 单页出图路由与 202 契约。
        st_page_gen, raw_page_gen = _req(
            "POST",
            "/api/image-generation/pages/1001/generate",
            {"tool_preset_id": 1, "candidates_per_page": 1},
        )
        assert st_page_gen == 202
        assert json.loads(raw_page_gen)["task"]["page_id"] == 1001

        # 3) 延迟模式下测试编译排队与暂停接口。
        server.job_delay = 0.4
        st_c1, raw_c1 = _req("POST", "/api/image-specs/scripts/101/compile", {"concurrency": 2})
        assert st_c1 == 202
        delayed_job = json.loads(raw_c1)["job"]
        assert delayed_job["status"] == "queued"
        st_sus, raw_sus = _req("POST", f"/api/jobs/{delayed_job['id']}/suspend")
        assert st_sus == 200
        assert json.loads(raw_sus)["status"] == "suspended"
    finally:
        server.shutdown()
        server.server_close()
