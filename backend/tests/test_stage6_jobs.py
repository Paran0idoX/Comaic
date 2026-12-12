"""Stage 6 后台 Job 迁移回归测试：image_spec_compile 与 image_generation 的 202/SSE/互斥/暂停/无共享 Session/租约保护。"""

from __future__ import annotations

import asyncio
from copy import deepcopy
from datetime import timedelta
import json
from pathlib import Path
import threading
import time
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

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
    GenerationRun,
    GenerationTask,
    ImageSpec,
    ImageSpecCompilation,
    VisualAsset,
)
from backend.models.enums import (
    ComicPageStatus,
    CompilationStatus,
    GenerationRunStatus,
    GenerationTaskStatus,
    JobKind,
    JobLane,
    JobStatus,
    JobTargetType,
    PageScriptReviewStatus,
    VisualAssetStorageKind,
)
from backend.models.time import utc_now
from backend.repositories.comic_repository import ComicRepository
from backend.repositories.image_spec_repository import ImageSpecRepository
from backend.services.image_generation_service import ImageGenerationService
from backend.services.image_spec_service import ImageSpecService
from backend.services.renderer_backends import ComfyUIBackend
from backend.storage import LocalObjectStore
from backend.storage.ingest import ImageIngestService
from backend.tests.job_test_helpers import make_image_generation_handler, run_submitted_job
from backend.tests.test_image_spec_service import FakeShotPlannerAgent, _seed_project
from backend.tests.test_reference_batch_snapshot import BatchShotPlanner, FakeComfyClient, _png
from backend.tests.test_reference_inputs import _preset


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
    task, pages = _seed_project(session)
    ingest = ImageIngestService(session, store)
    for index, asset in enumerate(session.scalars(select(VisualAsset)).all(), 1):
        content = _png((index * 15, 45, 75))
        ingested = ingest.ingest(content)
        asset.storage_kind = VisualAssetStorageKind.LOCAL_FILE
        asset.object_id = ingested.stored_object.id
        asset.renderer_locator = None
        asset.mime_type = ingested.content_type
        asset.width = ingested.width
        asset.height = ingested.height
        asset.sha256 = ingested.sha256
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
    return task.id, [page.id for page in pages], preset.id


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

    app = FastAPI()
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

    if start_runtime:
        @app.on_event("startup")
        def _startup() -> None:
            runtime.start()

        @app.on_event("shutdown")
        def _shutdown() -> None:
            runtime.stop()

    return app, runtime, client


def test_image_spec_compile_202_sse_replay_and_single_get(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr("backend.services.image_spec_service.ShotPlannerAgent", FakeShotPlannerAgent)
    engine, factory, store = _create_file_db(tmp_path, "spec-202.sqlite3")
    try:
        with factory() as session:
            task, _pages = _seed_project(session)
            task_id = task.id

        app, _runtime, _client = _build_stage6_app(factory, store, monkeypatch)
        with TestClient(app) as http:
            # 旧 POST-SSE 路由已移除。
            legacy = http.post(f"/api/image-specs/script-tasks/{task_id}/compile/stream", json={})
            assert legacy.status_code == 404

            resp = http.post(
                f"/api/image-specs/script-tasks/{task_id}/compile",
                json={"concurrency": 2},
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
            assert single_body["completed_specs"] == 6
            assert single_body["total_specs"] == 6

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
            task, _pages = _seed_project(session)
            task_id = task.id

        app, _runtime, _client = _build_stage6_app(factory, store, monkeypatch)
        with TestClient(app) as http:
            first = http.post(
                f"/api/image-specs/script-tasks/{task_id}/compile",
                json={"concurrency": 2},
            )
            assert first.status_code == 202
            job_id = first.json()["job"]["id"]
            compilation_id = first.json()["task"]["id"]
            assert started.wait(timeout=5.0)

            # 同一 script_task 重复提交必须返回 409 且不留孤儿 compilation 行。
            dup = http.post(
                f"/api/image-specs/script-tasks/{task_id}/compile",
                json={"concurrency": 2},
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
            task, pages = _seed_project(session)
            base_page = pages[0]
            for extra_no in (3, 4):
                extra = ComicPage(
                    project_id=base_page.project_id,
                    section_id=base_page.section_id,
                    script_scene=base_page.script_scene,
                    page_no=extra_no,
                    summary=f"Repair step {extra_no}",
                    characters="Alice",
                    clothing="repair coat",
                    scene="workshop",
                    composition="medium shot",
                    character_action="checks the generator",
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
                task_id=task_id,
                shot_planner_preset_id=None,
                negative_prompt_preset_id=None,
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
            assert refreshed.completed_specs == 12
            assert len(verify_session.scalars(select(ImageSpec)).all()) == 12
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
            task, _pages = _seed_project(session)
            service = ImageSpecService(ImageSpecRepository(session))
            compilation, job = service.submit_compile_task(
                task_id=task.id,
                shot_planner_preset_id=None,
                negative_prompt_preset_id=None,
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
                f"/api/image-specs/script-tasks/{task_id}/compile",
                json={"concurrency": 2},
            )
            assert compile_resp.status_code == 202
            compile_job_id = compile_resp.json()["job"]["id"]
            _wait_until(
                lambda: http.get(f"/api/jobs/{compile_job_id}").json()["status"]
                == JobStatus.SUCCEEDED.value
            )

            # 1) 整批出图 POST -> 202
            gen_resp = http.post(
                f"/api/image-generation/script-tasks/{task_id}/generate",
                json={"tool_preset_id": preset_id, "candidates_per_page": 1},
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
                json={"tool_preset_id": preset_id, "candidates_per_page": 1},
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
            # 用同步测试 helper 先编译好规格。
            with factory() as session:
                spec_service = ImageSpecService(ImageSpecRepository(session))
                _comp, spec_job = spec_service.submit_compile_task(
                    task_id=task_id,
                    shot_planner_preset_id=None,
                    negative_prompt_preset_id=None,
                    concurrency=2,
                )
                asyncio.run(
                    run_submitted_job(session, spec_job.id, ImageSpecCompileHandler(), store=store)
                )

            gen_resp = http.post(
                f"/api/image-generation/script-tasks/{task_id}/generate",
                json={"tool_preset_id": preset_id, "candidates_per_page": 1},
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

            # 续跑提交 202；在活跃期间再通过 script-tasks/{id}/continue 或 batches/{id}/continue 提交必须 409。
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
                f"/api/image-generation/script-tasks/{task_id}/continue",
                json={"tool_preset_id": preset_id, "candidates_per_page": 1},
            )
            assert cont_dup2.status_code == 409
            assert cont_dup2.json()["detail"]["code"] == "job.already_active"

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
                task_id=task_id,
                shot_planner_preset_id=None,
                negative_prompt_preset_id=None,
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
            batch, job = service.submit_generate_for_script_task(
                task_id=task_id,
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
