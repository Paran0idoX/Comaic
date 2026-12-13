"""后台 Job 框架核心、API、租约对账、断线重放以及参考图/一致性评测迁移回归测试。"""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from io import BytesIO
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image
import pytest
from sqlalchemy import select, text
from sqlalchemy.orm import Session, sessionmaker

from backend.api.consistency_evaluation import router as consistency_router
from backend.api.jobs import router as jobs_router
from backend.api.references import router as references_router
from backend.config import REPO_ROOT, sqlite_url_for_path
from backend.db.base import Base
from backend.db.engine import create_db_engine
from backend.db.session import create_session_factory, get_session_factory
from backend.evaluation.runtime import METRIC_VERSION, RuntimeReadiness
from backend.i18n.errors import AppError
from backend.jobs.context import JobCancelledError, JobContext
from backend.jobs.handlers.consistency_evaluation import ConsistencyEvaluationHandler
from backend.jobs.handlers.reference_generation import ReferenceGenerationHandler
from backend.jobs.models import BackgroundJob, JobEvent
from backend.jobs.notifier import InMemoryEventNotifier
from backend.jobs.registry import JobRegistry, JobRunOutcome
from backend.jobs.repository import JobRepository
from backend.jobs.runner import JobRuntime, get_job_runtime
from backend.models.comic import (
    ComicImage,
    ComicPage,
    ComicProject,
    ComicScript,
    ConsistencyEvaluationConfig,
    ConsistencyEvaluationTask,
    ConversationSession,
    GenerationRun,
    GenerationTask,
    ImageGenerationToolPreset,
    ImageSpec,
    OutlineVersion,
    PageShotPlan,
    ProjectCharacter,
    ProjectScene,
    ReferenceGenerationTask,
    ScriptSection,
    ScriptSectionCharacter,
    VisualAsset,
)
from backend.models.enums import (
    ApprovalStatus,
    CharacterVisualType,
    ComicPageStatus,
    ConsistencyEvaluationStatus,
    GenerationRunStatus,
    GenerationTaskKind,
    GenerationTaskStatus,
    ImageGenerationProvider,
    ImagePromptType,
    JobKind,
    JobLane,
    JobStatus,
    JobTargetType,
    OutlineVersionStatus,
    PageScriptReviewStatus,
    ScriptPlanStatus,
    ScriptSectionWritingStatus,
    SeedStrategy,
    SessionPurpose,
    VisualAssetRole,
    VisualAssetSource,
    VisualEntityType,
)
from backend.models.time import utc_now
from backend.services.consistency_evaluation_service import ConsistencyEvaluationService
import backend.services.references.generation_service as ref_gen_service_module
from backend.services.renderer_backends import RenderedArtifact, RendererSubmission
from backend.storage import get_object_store
from backend.storage.ingest import ImageIngestService


def _image_bytes(color: tuple[int, int, int]) -> bytes:
    buffer = BytesIO()
    Image.new("RGB", (32, 32), color).save(buffer, format="PNG")
    return buffer.getvalue()


def _png_bytes(color: tuple[int, int, int] = (56, 120, 210), size=(32, 40)) -> bytes:
    buffer = BytesIO()
    Image.new("RGB", size, color).save(buffer, format="PNG")
    return buffer.getvalue()


def _ready_runtime() -> RuntimeReadiness:
    return RuntimeReadiness(
        ready=True,
        python_executable="python",
        source_root="third_party/vistorybench",
        pretrain_root="data/models/vistorybench",
        missing_modules=[],
        missing_source_files=[],
        missing_weights=[],
        torch_version="test",
        cuda_available=True,
        cuda_device="test-gpu",
    )


class EvalFakeComfyClient:
    def __init__(self) -> None:
        self.freed = False

    def get_queue(self):
        return {"queue_running": [], "queue_pending": []}

    @staticmethod
    def queue_is_idle(payload):
        return not payload["queue_running"] and not payload["queue_pending"]

    def free_memory(self, *, unload_models=True):
        assert unload_models is True
        self.freed = True
        return {}


class PassingRunner:
    def run(self, *, manifest, work_dir):
        del work_dir
        return {
            "metric_version": METRIC_VERSION,
            "tracks": [
                {
                    "candidate_index": track["candidate_index"],
                    "metrics": {
                        "cids_cross": 0.70,
                        "cids_self": 0.75,
                        "csd_cross": 0.65,
                        "csd_self": 0.72,
                        "occm": 95.0,
                        "copy_paste": 0.10,
                    },
                    "applicability": {
                        "cids_cross": True,
                        "cids_self": True,
                        "csd_cross": True,
                        "csd_self": True,
                        "occm": True,
                        "copy_paste": True,
                    },
                    "details": {},
                }
                for track in manifest["tracks"]
            ],
        }


class FakeRenderer:
    def __init__(self, *, artifact_count: int = 1):
        self.artifact_count = artifact_count
        self.submissions: list[tuple[dict, int]] = []
        self.wait_calls = 0

    async def submit(self, *, spec, seed):
        self.submissions.append((spec, seed))
        index = len(self.submissions)
        return RendererSubmission(
            external_id=f"fake-request-{index}",
            applied_spec=spec,
            workflow={"fake": index},
            workflow_hash=f"hash-{index}",
            degradations=[],
            seed_applied=False,
        )

    async def wait(self, submission, *, poll_interval_seconds, timeout_seconds):
        del poll_interval_seconds, timeout_seconds
        self.wait_calls += 1
        return [
            RenderedArtifact(
                content=_png_bytes(
                    (self.wait_calls * 20 % 255, 80, 160),
                    size=(
                        submission.applied_spec.get("render", {}).get("width", 32),
                        submission.applied_spec.get("render", {}).get("height", 40),
                    ),
                ),
                filename=f"ref-{self.wait_calls}-{idx}.png",
            )
            for idx in range(self.artifact_count)
        ]


def _wait_until(predicate, *, timeout: float = 10.0, interval: float = 0.05) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(interval)
    raise AssertionError("Timed out waiting for condition")


def _parse_sse_stream(text: str) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for block in text.replace("\r\n", "\n").split("\n\n"):
        lines = [line for line in block.split("\n") if line and not line.startswith(":")]
        if not lines:
            continue
        event_id = None
        event_name = None
        data_lines: list[str] = []
        for line in lines:
            if line.startswith("id:"):
                event_id = line[3:].strip()
            elif line.startswith("event:"):
                event_name = line[6:].strip()
            elif line.startswith("data:"):
                data_lines.append(line[5:].lstrip())
        if data_lines:
            events.append(
                {
                    "id": event_id,
                    "event": event_name,
                    "data": json.loads("\n".join(data_lines)),
                }
            )
    return events


class _StubHandler:
    def __init__(
        self,
        *,
        kind: JobKind = JobKind.CHARACTER_EXTRACTION,
        lane: JobLane = JobLane.LLM,
        run_fn=None,
    ) -> None:
        self.kind = kind
        self.lane = lane
        self._run_fn = run_fn
        self.started: list[int] = []
        self.finished: list[tuple[int, JobStatus, str | None]] = []
        self.reconciled: list[int] = []

    def on_start(self, session: Session, job: BackgroundJob) -> None:
        del session
        self.started.append(job.target_id)

    async def run(self, ctx: JobContext) -> JobRunOutcome | None:
        if self._run_fn is not None:
            return await self._run_fn(ctx)
        await ctx.progress({"step": 1})
        return JobRunOutcome(status=JobStatus.SUCCEEDED, result={"ok": True})

    def on_finish(
        self,
        session: Session,
        job: BackgroundJob,
        status: JobStatus,
        *,
        error_code: str | None = None,
        error_params: dict[str, Any] | None = None,
    ) -> None:
        del session, error_params
        self.finished.append((job.target_id, status, error_code))

    def reconcile_interrupted(self, session: Session, job: BackgroundJob) -> None:
        del session
        self.reconciled.append(job.target_id)


def _file_session_factory(tmp_path: Path, name: str = "jobs.sqlite3"):
    engine = create_db_engine(sqlite_url_for_path(tmp_path / name))
    Base.metadata.create_all(engine)
    return engine, create_session_factory(engine)


# ----------------------------------------------------------------------
# Core framework tests
# ----------------------------------------------------------------------


def test_concurrent_claim_only_allows_one_winner(tmp_path: Path) -> None:
    """多线程并发认领同一 lane 的单个 queued Job，必须严格只有一个成功。"""

    engine, factory = _file_session_factory(tmp_path, "claim-race.sqlite3")
    try:
        with factory() as session:
            job = JobRepository(session).create_job(
                kind=JobKind.CHARACTER_EXTRACTION,
                lane=JobLane.LLM,
                project_id=None,
                target_type=JobTargetType.COMIC_PROJECT.value,
                target_id=101,
            )
            job_id = job.id

        def _claim(worker_idx: int) -> int | None:
            with factory() as session:
                claimed = JobRepository(session).claim_next(
                    JobLane.LLM,
                    owner_id=f"worker-{worker_idx}",
                    lease_seconds=30.0,
                )
                return claimed.id if claimed is not None else None

        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(_claim, range(8)))

        winners = [item for item in results if item is not None]
        assert winners == [job_id]
        with factory() as session:
            stored = JobRepository(session).get_job(job_id)
            assert stored is not None
            assert stored.status == JobStatus.RUNNING
            assert stored.attempt == 1
            assert stored.run_token is not None
    finally:
        engine.dispose()


def test_active_key_rejects_duplicate_and_allows_new_job_after_terminal(
    db_session: Session,
) -> None:
    """同一 target 活跃期间重复提交抛 409；终态释放 active_key 后可新建审计 Job。"""

    repo = JobRepository(db_session)
    first = repo.create_job(
        kind=JobKind.REFERENCE_GENERATION,
        lane=JobLane.RENDER,
        project_id=None,
        target_type=JobTargetType.REFERENCE_GENERATION_TASK.value,
        target_id=42,
    )
    assert first.active_key == "reference_generation_task:42"

    with pytest.raises(AppError) as dup_exc:
        repo.create_job(
            kind=JobKind.REFERENCE_GENERATION,
            lane=JobLane.RENDER,
            project_id=None,
            target_type=JobTargetType.REFERENCE_GENERATION_TASK.value,
            target_id=42,
        )
    assert dup_exc.value.status_code == 409
    assert dup_exc.value.code == "job.already_active"

    claimed = repo.claim_next(JobLane.RENDER, owner_id="w1", lease_seconds=30.0)
    assert claimed is not None
    assert repo.finish_job(
        claimed.id,
        run_token=str(claimed.run_token),
        status=JobStatus.SUSPENDED,
    )
    old_job = repo.get_job(first.id)
    assert old_job is not None
    assert old_job.status == JobStatus.SUSPENDED
    assert old_job.active_key is None

    second = repo.create_job(
        kind=JobKind.REFERENCE_GENERATION,
        lane=JobLane.RENDER,
        project_id=None,
        target_type=JobTargetType.REFERENCE_GENERATION_TASK.value,
        target_id=42,
    )
    assert second.id != first.id
    assert second.status == JobStatus.QUEUED
    assert second.active_key == "reference_generation_task:42"


def test_suspend_queued_and_running_jobs_and_terminal_409(tmp_path: Path) -> None:
    """暂停 queued 直接转 suspended；暂停 running 立即置位 cancel_token；终态暂停返回 409。"""

    engine, factory = _file_session_factory(tmp_path, "suspend.sqlite3")
    entered = threading.Event()
    cancelled_observed = []

    async def slow_run(ctx: JobContext) -> JobRunOutcome:
        await ctx.progress({"phase": "started"})
        entered.set()
        await ctx.cancel_token.wait()
        cancelled_observed.append(ctx.job_id)
        raise JobCancelledError("user suspended")

    registry = JobRegistry()
    handler = _StubHandler(kind=JobKind.CHARACTER_EXTRACTION, lane=JobLane.LLM, run_fn=slow_run)
    registry.register(handler)
    runtime = JobRuntime(
        session_factory=factory,
        registry=registry,
        lane_concurrencies={JobLane.LLM: 1, JobLane.RENDER: 1, JobLane.EVAL: 1},
        poll_interval_seconds=0.1,
        lease_seconds=10.0,
        lease_renew_seconds=2.0,
        reconcile_interval_seconds=10.0,
    )
    app = FastAPI()
    app.include_router(jobs_router)
    app.dependency_overrides[get_session_factory] = lambda: factory
    app.dependency_overrides[get_job_runtime] = lambda: runtime

    try:
        with TestClient(app) as client:
            # 1) 尚未启动 Runner 时暂停 queued Job -> 直接转 suspended 并同步 handler.on_finish。
            with factory() as session:
                queued_job = JobRepository(session).create_job(
                    kind=JobKind.CHARACTER_EXTRACTION,
                    lane=JobLane.LLM,
                    project_id=None,
                    target_type=JobTargetType.COMIC_PROJECT.value,
                    target_id=1,
                )
                queued_id = queued_job.id
            res_q = client.post(f"/api/jobs/{queued_id}/suspend")
            assert res_q.status_code == 200
            assert res_q.json()["status"] == JobStatus.SUSPENDED.value
            assert res_q.json()["cancel_requested"] is True
            assert (1, JobStatus.SUSPENDED, None) in handler.finished

            # 终态再次暂停返回 409，未知 ID 返回 404。
            res_again = client.post(f"/api/jobs/{queued_id}/suspend")
            assert res_again.status_code == 409
            assert res_again.json()["detail"]["code"] == "job.state_invalid"
            assert client.post("/api/jobs/999999/suspend").status_code == 404

            # 2) 启动 Runner 执行慢任务，暂停 running Job 必须在极短时间内触发 cancel_token。
            runtime.start()
            with factory() as session:
                running_job = JobRepository(session).create_job(
                    kind=JobKind.CHARACTER_EXTRACTION,
                    lane=JobLane.LLM,
                    project_id=None,
                    target_type=JobTargetType.COMIC_PROJECT.value,
                    target_id=2,
                )
                running_id = running_job.id
            runtime.wake_lane(JobLane.LLM)
            _wait_until(lambda: entered.is_set(), timeout=5.0)

            started_suspend = time.monotonic()
            res_r = client.post(f"/api/jobs/{running_id}/suspend")
            assert res_r.status_code == 200
            assert res_r.json()["cancel_requested"] is True

            _wait_until(
                lambda: client.get(f"/api/jobs/{running_id}").json()["status"]
                == JobStatus.SUSPENDED.value,
                timeout=3.0,
            )
            assert time.monotonic() - started_suspend < 2.0
            assert cancelled_observed == [running_id]

            # 3) 跨实例兜底取消：仅写数据库 cancel_requested=True，不走进程内 signal_cancel，续租周期内仍能取消。
            entered.clear()
            with factory() as session:
                cross_job = JobRepository(session).create_job(
                    kind=JobKind.CHARACTER_EXTRACTION,
                    lane=JobLane.LLM,
                    project_id=None,
                    target_type=JobTargetType.COMIC_PROJECT.value,
                    target_id=3,
                )
                cross_id = cross_job.id
            runtime.wake_lane(JobLane.LLM)
            _wait_until(lambda: entered.is_set(), timeout=5.0)
            with factory() as session:
                stored = JobRepository(session).get_job(cross_id)
                assert stored is not None
                stored.cancel_requested = True
                session.commit()
            _wait_until(
                lambda: client.get(f"/api/jobs/{cross_id}").json()["status"]
                == JobStatus.SUSPENDED.value,
                timeout=5.0,
            )
            assert cross_id in cancelled_observed
    finally:
        runtime.stop()
        engine.dispose()


def test_lease_expiry_reconciles_and_fences_stale_worker(tmp_path: Path) -> None:
    """租约过期对账把任务转 suspended(job.interrupted)，旧 run_token 失租后不可覆盖终态。"""

    engine, factory = _file_session_factory(tmp_path, "reconcile.sqlite3")
    registry = JobRegistry()
    handler = _StubHandler(kind=JobKind.CHARACTER_EXTRACTION, lane=JobLane.LLM)
    registry.register(handler)
    runtime = JobRuntime(session_factory=factory, registry=registry)
    try:
        with factory() as session:
            repo = JobRepository(session)
            job = repo.create_job(
                kind=JobKind.CHARACTER_EXTRACTION,
                lane=JobLane.LLM,
                project_id=None,
                target_type=JobTargetType.COMIC_PROJECT.value,
                target_id=77,
            )
            claimed = repo.claim_next(JobLane.LLM, owner_id="dead-node", lease_seconds=5.0)
            assert claimed is not None
            job_id = job.id
            old_token = str(claimed.run_token)
            claimed.lease_expires_at = utc_now() - timedelta(seconds=1)
            session.commit()

        reconciled_ids = runtime.reconcile_once()
        assert reconciled_ids == [job_id]
        assert handler.reconciled == [77]

        with factory() as session:
            repo = JobRepository(session)
            stored = repo.get_job(job_id)
            assert stored is not None
            assert stored.status == JobStatus.SUSPENDED
            assert stored.active_key is None
            assert stored.error_code == "job.interrupted"
            # 旧 worker 续租与落终态都必须被 run_token 围栏拒绝。
            renewed, cancel_req = repo.renew_lease(
                job_id, run_token=old_token, lease_seconds=30.0
            )
            assert renewed is False and cancel_req is True
            assert (
                repo.finish_job(
                    job_id,
                    run_token=old_token,
                    status=JobStatus.SUCCEEDED,
                )
                is False
            )
    finally:
        engine.dispose()


def test_events_sse_replays_from_last_event_id_and_emits_done(tmp_path: Path) -> None:
    """GET /api/jobs/{id}/events 必须按 Last-Event-ID 增量重放，终态发送 done 并校验 404/422。"""

    engine, factory = _file_session_factory(tmp_path, "events.sqlite3")
    runtime = JobRuntime(session_factory=factory, poll_interval_seconds=0.1)
    app = FastAPI()
    app.include_router(jobs_router)
    app.dependency_overrides[get_session_factory] = lambda: factory
    app.dependency_overrides[get_job_runtime] = lambda: runtime
    try:
        with factory() as session:
            repo = JobRepository(session)
            job = repo.create_job(
                kind=JobKind.CHARACTER_EXTRACTION,
                lane=JobLane.LLM,
                project_id=None,
                target_type=JobTargetType.COMIC_PROJECT.value,
                target_id=9,
            )
            claimed = repo.claim_next(JobLane.LLM, owner_id="w", lease_seconds=30.0)
            assert claimed is not None
            repo.append_event(job.id, event_type="status", data={"status": "running"})
            repo.append_event(job.id, event_type="progress", data={"step": 1})
            repo.append_event(job.id, event_type="progress", data={"step": 2})
            repo.finish_job(
                job.id, run_token=str(claimed.run_token), status=JobStatus.SUCCEEDED
            )
            repo.append_event(job.id, event_type="status", data={"status": "succeeded"})
            job_id = job.id

        with TestClient(app) as client:
            assert client.get("/api/jobs/99999/events").status_code == 404
            assert (
                client.get(
                    f"/api/jobs/{job_id}/events",
                    headers={"Last-Event-ID": "not-an-int"},
                ).status_code
                == 422
            )

            full_res = client.get(f"/api/jobs/{job_id}/events")
            assert full_res.status_code == 200
            full_events = _parse_sse_stream(full_res.text)
            assert [e["event"] for e in full_events] == [
                "status",
                "progress",
                "progress",
                "status",
                "done",
            ]
            assert [e["id"] for e in full_events] == ["1", "2", "3", "4", "4"]
            assert full_events[-1]["data"]["status"] == "succeeded"

            replayed_res = client.get(
                f"/api/jobs/{job_id}/events",
                headers={"Last-Event-ID": "2"},
            )
            assert replayed_res.status_code == 200
            replayed = _parse_sse_stream(replayed_res.text)
            assert [e["event"] for e in replayed] == ["progress", "status", "done"]
            assert [e["id"] for e in replayed] == ["3", "4", "4"]
            assert replayed[0]["data"] == {"step": 2}
    finally:
        engine.dispose()


def test_events_sse_streams_live_updates_via_notifier_and_closes_on_done(
    tmp_path: Path,
) -> None:
    """运行中连接 /api/jobs/{id}/events 能通过 EventNotifier 实时收到增量事件并在终态结束。"""

    engine, factory = _file_session_factory(tmp_path, "live-sse.sqlite3")
    gate = threading.Event()

    async def progressive_run(ctx: JobContext) -> JobRunOutcome:
        await asyncio.to_thread(gate.wait, 5.0)
        await ctx.progress({"step": "alpha"})
        await ctx.progress({"step": "beta"})
        return JobRunOutcome(status=JobStatus.SUCCEEDED, result={"steps": 2})

    registry = JobRegistry()
    registry.register(
        _StubHandler(kind=JobKind.CHARACTER_EXTRACTION, lane=JobLane.LLM, run_fn=progressive_run)
    )
    # 故意设置较长兜底轮询周期，验证是 EventNotifier 即时唤醒而非等轮询超时。
    runtime = JobRuntime(
        session_factory=factory,
        registry=registry,
        poll_interval_seconds=2.0,
    )
    app = FastAPI()
    app.include_router(jobs_router)
    app.dependency_overrides[get_session_factory] = lambda: factory
    app.dependency_overrides[get_job_runtime] = lambda: runtime

    runtime.start()
    try:
        with factory() as session:
            job = JobRepository(session).create_job(
                kind=JobKind.CHARACTER_EXTRACTION,
                lane=JobLane.LLM,
                project_id=None,
                target_type=JobTargetType.COMIC_PROJECT.value,
                target_id=88,
            )
            job_id = job.id
        runtime.wake_lane(JobLane.LLM)

        def _release_soon() -> None:
            time.sleep(0.15)
            gate.set()

        releaser = threading.Thread(target=_release_soon, daemon=True)
        releaser.start()

        started_at = time.monotonic()
        with TestClient(app) as client:
            response = client.get(f"/api/jobs/{job_id}/events")
        elapsed = time.monotonic() - started_at
        releaser.join(timeout=2.0)

        assert response.status_code == 200
        assert elapsed < 1.8
        events = _parse_sse_stream(response.text)
        progress_steps = [e["data"]["step"] for e in events if e["event"] == "progress"]
        assert progress_steps == ["alpha", "beta"]
        assert events[-1]["event"] == "done"
        assert events[-1]["data"]["status"] == "succeeded"
    finally:
        runtime.stop()
        engine.dispose()


def test_purge_old_events_only_removes_expired_terminal_jobs(
    db_session: Session,
) -> None:
    """超过 7 天的终态 Job 事件会被清理，近期终态和活跃 Job 的事件不受影响。"""

    repo = JobRepository(db_session)
    old_job = repo.create_job(
        kind=JobKind.CHARACTER_EXTRACTION,
        lane=JobLane.LLM,
        project_id=None,
        target_type=JobTargetType.COMIC_PROJECT.value,
        target_id=1,
    )
    old_claimed = repo.claim_next(JobLane.LLM, owner_id="w", lease_seconds=30.0)
    assert old_claimed is not None
    repo.append_event(old_job.id, event_type="progress", data={"old": True})
    repo.finish_job(
        old_job.id, run_token=str(old_claimed.run_token), status=JobStatus.SUCCEEDED
    )
    stored_old = repo.get_job(old_job.id)
    assert stored_old is not None
    stored_old.finished_at = utc_now() - timedelta(days=8)
    db_session.commit()

    recent_job = repo.create_job(
        kind=JobKind.CHARACTER_EXTRACTION,
        lane=JobLane.LLM,
        project_id=None,
        target_type=JobTargetType.COMIC_PROJECT.value,
        target_id=2,
    )
    recent_claimed = repo.claim_next(JobLane.LLM, owner_id="w", lease_seconds=30.0)
    assert recent_claimed is not None
    repo.append_event(recent_job.id, event_type="progress", data={"recent": True})
    repo.finish_job(
        recent_job.id, run_token=str(recent_claimed.run_token), status=JobStatus.FAILED
    )

    active_job = repo.create_job(
        kind=JobKind.CHARACTER_EXTRACTION,
        lane=JobLane.LLM,
        project_id=None,
        target_type=JobTargetType.COMIC_PROJECT.value,
        target_id=3,
    )
    repo.append_event(active_job.id, event_type="progress", data={"active": True})

    purged = repo.purge_old_events(older_than_days=7)
    assert purged == 1
    assert repo.list_events(old_job.id) == []
    assert len(repo.list_events(recent_job.id)) == 1
    assert len(repo.list_events(active_job.id)) == 1


def test_process_kill_restart_reconciles_running_and_resumes_queued(
    tmp_path: Path,
) -> None:
    """阶段 4 核心验收：杀进程重启后，running 任务在一个租约周期内变 suspended，queued 任务自动继续。"""

    db_path = tmp_path / "crash-restart.sqlite3"
    db_url = sqlite_url_for_path(db_path)
    engine = create_db_engine(db_url)
    Base.metadata.create_all(engine)
    factory = create_session_factory(engine)

    with factory() as session:
        repo = JobRepository(session)
        running_job = repo.create_job(
            kind=JobKind.CHARACTER_EXTRACTION,
            lane=JobLane.LLM,
            project_id=None,
            target_type=JobTargetType.COMIC_PROJECT.value,
            target_id=501,
            params={"mode": "hang"},
        )
        queued_job = repo.create_job(
            kind=JobKind.CHARACTER_EXTRACTION,
            lane=JobLane.LLM,
            project_id=None,
            target_type=JobTargetType.COMIC_PROJECT.value,
            target_id=502,
            params={"mode": "finish"},
        )
        running_id = running_job.id
        queued_id = queued_job.id

    env = os.environ.copy()
    env["DATABASE_URL"] = db_url
    env["PYTHONPATH"] = os.pathsep.join(
        value for value in (str(REPO_ROOT), env.get("PYTHONPATH")) if value
    )
    marker = tmp_path / "running-started.txt"
    child_code = f"""
import asyncio, pathlib, time
from backend.db.session import get_session_factory
from backend.jobs.registry import JobRegistry, JobRunOutcome
from backend.jobs.runner import JobRuntime
from backend.models.enums import JobKind, JobLane, JobStatus

class HangHandler:
    kind = JobKind.CHARACTER_EXTRACTION
    lane = JobLane.LLM
    def on_start(self, session, job): pass
    def on_finish(self, session, job, status, **kw): pass
    def reconcile_interrupted(self, session, job): pass
    async def run(self, ctx):
        if ctx.params.get("mode") == "hang":
            pathlib.Path({str(marker)!r}).write_text(str(ctx.job_id))
            await asyncio.sleep(60)
        return JobRunOutcome(status=JobStatus.SUCCEEDED)

reg = JobRegistry()
reg.register(HangHandler())
rt = JobRuntime(
    session_factory=get_session_factory(),
    registry=reg,
    lane_concurrencies={{JobLane.LLM: 1, JobLane.RENDER: 1, JobLane.EVAL: 1}},
    lease_seconds=1.5,
    lease_renew_seconds=0.5,
    poll_interval_seconds=0.1,
    reconcile_interval_seconds=0.4,
)
rt.start()
time.sleep(60)
"""
    # 1) 启动第一个真实子进程：concurrency=1 认领 running_job 并阻塞，queued_job 留在队列中。
    proc = subprocess.Popen(
        [sys.executable, "-c", child_code],
        cwd=REPO_ROOT,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        _wait_until(lambda: marker.exists(), timeout=10.0)
        assert marker.read_text().strip() == str(running_id)
        # 2) 硬杀子进程，模拟进程崩溃。
        proc.kill()
        proc.wait(timeout=5.0)
    finally:
        if proc.poll() is None:
            proc.kill()

    # 3) 模拟重启后的新进程实例：短租约周期内对账 running -> suspended，同时自动认领并完成 queued_job。
    restarted_registry = JobRegistry()
    restarted_handler = _StubHandler(kind=JobKind.CHARACTER_EXTRACTION, lane=JobLane.LLM)
    restarted_registry.register(restarted_handler)
    restarted_runtime = JobRuntime(
        session_factory=factory,
        registry=restarted_registry,
        lane_concurrencies={JobLane.LLM: 1, JobLane.RENDER: 1, JobLane.EVAL: 1},
        lease_seconds=1.5,
        lease_renew_seconds=0.5,
        poll_interval_seconds=0.1,
        reconcile_interval_seconds=0.3,
    )
    restarted_runtime.start()
    try:
        def _both_settled() -> bool:
            with factory() as session:
                repo = JobRepository(session)
                j1 = repo.get_job(running_id)
                j2 = repo.get_job(queued_id)
                return (
                    j1 is not None
                    and j1.status == JobStatus.SUSPENDED
                    and j2 is not None
                    and j2.status == JobStatus.SUCCEEDED
                )

        _wait_until(_both_settled, timeout=6.0)
        with factory() as session:
            repo = JobRepository(session)
            j1 = repo.get_job(running_id)
            j2 = repo.get_job(queued_id)
            assert j1 is not None and j1.error_code == "job.interrupted"
            assert j1.active_key is None
            assert j2 is not None and j2.status == JobStatus.SUCCEEDED
            assert j2.active_key is None
        assert restarted_handler.reconciled == [501]
        assert restarted_handler.started == [502]
    finally:
        restarted_runtime.stop()
        engine.dispose()


# ----------------------------------------------------------------------
# Migrated domain tests: reference_generation & consistency_evaluation
# ----------------------------------------------------------------------


def _seed_reference_project(factory: sessionmaker[Session]) -> dict[str, int]:
    with factory() as session:
        project = ComicProject(title="Ref Jobs")
        outline_session = ConversationSession(
            project=project,
            thread_id="ref-job-test",
            purpose=SessionPurpose.OUTLINE,
        )
        outline = OutlineVersion(
            project=project,
            session=outline_session,
            version_no=1,
            content="outline",
            status=OutlineVersionStatus.ACTIVE,
            confirmed_at=utc_now(),
        )
        character = ProjectCharacter(
            project=project,
            character_key="hero",
            name="Lin",
            appearance="short black hair",
        )
        tool = ImageGenerationToolPreset(
            name="Mock Ref Tool",
            provider=ImageGenerationProvider.COMFYUI,
            prompt_type=ImagePromptType.NATURAL_LANGUAGE,
            is_default=True,
            capabilities={"features": ["txt2img"], "limits": {}},
            bindings={
                "schema_version": 1,
                "bindings": [
                    {"source": "prompt.positive", "node_id": "1", "input_name": "text"}
                ],
            },
            workflow={"1": {"inputs": {"text": "placeholder"}}},
        )
        session.add_all([project, tool])
        session.commit()
        return {
            "project_id": project.id,
            "character_id": character.id,
            "tool_id": tool.id,
        }


def test_reference_generation_job_lifecycle_suspend_continue_and_duplicate_409(
    tmp_path: Path, monkeypatch
) -> None:
    """参考图生成通过 JobRuntime 执行：支持暂停、续跑新 Job，且活跃期重复继续返回 409。"""

    engine, factory = _file_session_factory(tmp_path, "ref-job.sqlite3")
    ids = _seed_reference_project(factory)
    gate = threading.Event()
    first_wait_hit = threading.Event()

    class BlockingRenderer(FakeRenderer):
        async def wait(self, submission, *, poll_interval_seconds, timeout_seconds):
            result = await super().wait(
                submission,
                poll_interval_seconds=poll_interval_seconds,
                timeout_seconds=timeout_seconds,
            )
            if self.wait_calls == 1:
                first_wait_hit.set()
                await asyncio.to_thread(gate.wait)
            return result

    renderer = BlockingRenderer()
    monkeypatch.setattr(
        ref_gen_service_module,
        "backend_for_preset",
        lambda *args, **kwargs: renderer,
    )

    registry = JobRegistry()
    registry.register(ReferenceGenerationHandler(poll_interval_seconds=0.05))
    runtime = JobRuntime(
        session_factory=factory,
        registry=registry,
        lane_concurrencies={JobLane.LLM: 1, JobLane.RENDER: 1, JobLane.EVAL: 1},
        poll_interval_seconds=0.1,
        lease_seconds=10.0,
        lease_renew_seconds=2.0,
    )
    app = FastAPI()
    app.include_router(references_router)
    app.include_router(jobs_router)
    app.dependency_overrides[get_session_factory] = lambda: factory
    app.dependency_overrides[get_job_runtime] = lambda: runtime

    runtime.start()
    try:
        with TestClient(app) as client:
            payload = {
                "entity_type": "character",
                "character_id": ids["character_id"],
                "tool_preset_id": ids["tool_id"],
                "roles": ["identity_face", "identity_full_body"],
                "source_mode": "none",
                "candidate_count": 1,
                "prompts": {
                    "identity_face": {"positive": "face portrait", "negative": ""},
                    "identity_full_body": {"positive": "full body", "negative": ""},
                },
            }
            created = client.post(
                f"/api/references/projects/{ids['project_id']}/generation-tasks",
                json=payload,
            )
            assert created.status_code == 202, created.text
            first_job = created.json()["job"]
            task_id = created.json()["task"]["id"]

            _wait_until(lambda: first_wait_hit.is_set(), timeout=5.0)

            # 活跃期调用 continue 必须返回 409 job.already_active。
            dup_continue = client.post(
                f"/api/references/generation-tasks/{task_id}/continue"
            )
            assert dup_continue.status_code == 409
            assert dup_continue.json()["detail"]["code"] == "job.already_active"

            # 通过通用 /api/jobs/{id}/suspend 暂停，再放行当前进行中的请求：只完成第 1 张，不提交第 2 张。
            suspend_res = client.post(f"/api/jobs/{first_job['id']}/suspend")
            assert suspend_res.status_code == 200
            gate.set()

            _wait_until(
                lambda: client.get(f"/api/jobs/{first_job['id']}").json()["status"]
                == JobStatus.SUSPENDED.value,
                timeout=5.0,
            )
            task_after_suspend = client.get(
                f"/api/references/generation-tasks/{task_id}"
            ).json()
            assert task_after_suspend["status"] == GenerationTaskStatus.SUSPENDED.value
            assert task_after_suspend["progress"]["completed"] == 1
            assert len(renderer.submissions) == 1

            # 继续生成创建全新 Job（旧 Job 保持 suspended 便于审计），只补齐缺失的 1 张。
            continued = client.post(
                f"/api/references/generation-tasks/{task_id}/continue"
            )
            assert continued.status_code == 202
            second_job = continued.json()["job"]
            assert second_job["id"] != first_job["id"]

            _wait_until(
                lambda: client.get(f"/api/jobs/{second_job['id']}").json()["status"]
                == JobStatus.SUCCEEDED.value,
                timeout=5.0,
            )
            assert (
                client.get(f"/api/jobs/{first_job['id']}").json()["status"]
                == JobStatus.SUSPENDED.value
            )
            final_task = client.get(
                f"/api/references/generation-tasks/{task_id}"
            ).json()
            assert final_task["status"] == GenerationTaskStatus.SUCCEEDED.value
            assert final_task["progress"]["completed"] == 2
            assert len(renderer.submissions) == 2

            # 验证通用 GET /api/jobs 查询过滤与 SSE 事件流完整记录进度与 done。
            job_list = client.get(
                "/api/jobs",
                params={
                    "project_id": ids["project_id"],
                    "target_type": JobTargetType.REFERENCE_GENERATION_TASK.value,
                    "target_id": task_id,
                },
            ).json()["items"]
            assert [item["id"] for item in job_list] == [
                second_job["id"],
                first_job["id"],
            ]
            sse_events = _parse_sse_stream(
                client.get(f"/api/jobs/{second_job['id']}/events").text
            )
            assert any(e["event"] == "progress" for e in sse_events)
            assert sse_events[-1]["event"] == "done"
            assert sse_events[-1]["data"]["status"] == "succeeded"
    finally:
        runtime.stop()
        engine.dispose()


def _seed_evaluation_project(factory: sessionmaker[Session]) -> dict[str, int]:
    with factory() as session:
        project = ComicProject(title="Eval Jobs")
        outline_session = ConversationSession(
            project=project,
            thread_id="eval-job-test",
            purpose=SessionPurpose.OUTLINE,
        )
        outline = OutlineVersion(
            project=project,
            session=outline_session,
            version_no=1,
            content="outline",
            status=OutlineVersionStatus.ACTIVE,
            confirmed_at=utc_now(),
        )
        character = ProjectCharacter(
            project=project,
            character_key="hero",
            name="Hero",
            appearance="red hair",
            visual_type=CharacterVisualType.STYLIZED_HUMAN,
        )
        scene = ProjectScene(
            project=project,
            scene_key="room",
            name="Room",
            status=ApprovalStatus.APPROVED,
            approved_at=utc_now(),
        )
        script = ComicScript(
            project=project,
            outline_version=outline,
            title="Eval Script",
            total_pages=1,
            plan_status=ScriptPlanStatus.CONFIRMED,
            plan_confirmed_at=utc_now(),
        )
        section = ScriptSection(
            script=script,
            section_no=1,
            page_start=1,
            page_end=1,
            writing_status=ScriptSectionWritingStatus.COMPLETED,
        )
        section.scenes.append(scene)
        script_character = ScriptSectionCharacter(
            section=section,
            character=character,
        )
        page = ComicPage(
            project=project,
            script=script,
            section=section,
            planned_scene=scene,
            bound_scene=scene,
            page_no=1,
            summary="page 1",
            scene="room",
            composition="medium shot",
            character_action="standing",
            status=ComicPageStatus.IMAGE_READY,
            script_review_status=PageScriptReviewStatus.PASSED,
        )
        page.visual_characters.append(script_character)
        preset = ImageGenerationToolPreset(
            name="Comfy",
            provider=ImageGenerationProvider.COMFYUI,
            prompt_type=ImagePromptType.NATURAL_LANGUAGE,
        )
        session.add_all([project, preset])
        session.flush()
        batch = GenerationTask(
            project_id=project.id,
            script_id=script.id,
            tool_preset_id=preset.id,
            task_kind=GenerationTaskKind.BATCH,
            seed_strategy=SeedStrategy.SHARED_CANDIDATE,
            candidate_count=1,
            status=GenerationTaskStatus.SUCCEEDED,
            batch_size=1,
        )
        session.add(batch)
        session.flush()
        page_task = GenerationTask(
            project_id=project.id,
            page_id=page.id,
            script_id=script.id,
            tool_preset_id=preset.id,
            parent_task_id=batch.id,
            task_kind=GenerationTaskKind.PAGE,
            seed_strategy=SeedStrategy.SHARED_CANDIDATE,
            candidate_count=1,
            status=GenerationTaskStatus.SUCCEEDED,
        )
        session.add(page_task)
        session.flush()
        shot_plan = PageShotPlan(
            page_id=page.id,
            context={},
            context_hash="a" * 64,
            plan={},
            plan_hash="b" * 64,
        )
        session.add(shot_plan)
        session.flush()
        image_spec = ImageSpec(
            page_id=page.id,
            shot_plan_id=shot_plan.id,
            context_hash="a" * 64,
            prompt_type=ImagePromptType.NATURAL_LANGUAGE,
            spec={},
            positive_prompt="hero standing in room",
            negative_prompt="",
            required_capabilities=["txt2img"],
            warnings=[],
            source_hash="c" * 64,
            spec_hash="d" * 64,
            compiler_key="natural_language",
            compiler_version="1",
        )
        session.add(image_spec)
        session.flush()
        run = GenerationRun(
            generation_task_id=page_task.id,
            batch_task_id=batch.id,
            page_id=page.id,
            image_spec_id=image_spec.id,
            tool_preset_id=preset.id,
            provider=ImageGenerationProvider.COMFYUI,
            prompt_type=ImagePromptType.NATURAL_LANGUAGE,
            candidate_index=1,
            seed=123,
            seed_strategy=SeedStrategy.SHARED_CANDIDATE,
            status=GenerationRunStatus.SUCCEEDED,
        )
        session.add(run)
        session.flush()
        ingest = ImageIngestService(session, get_object_store())
        img_ingested = ingest.ingest(_image_bytes((30, 50, 70)))
        session.add(
            ComicImage(
                page_id=page.id,
                generation_run_id=run.id,
                artifact_index=1,
                object_id=img_ingested.stored_object.id,
                sha256=img_ingested.sha256,
            )
        )
        ref_ingested = ingest.ingest(_image_bytes((100, 20, 20)))
        session.add(
            VisualAsset(
                project_id=project.id,
                entity_type=VisualEntityType.CHARACTER,
                character_id=character.id,
                role=VisualAssetRole.IDENTITY_FULL_BODY,
                object_id=ref_ingested.stored_object.id,
                mime_type="image/png",
                sha256=ref_ingested.sha256,
                version=1,
                status=ApprovalStatus.APPROVED,
                source=VisualAssetSource.UPLOAD,
            )
        )
        session.commit()
        return {"project_id": project.id, "batch_id": batch.id}


def test_consistency_evaluation_job_duplicate_409_cancel_and_resubmit(
    tmp_path: Path, monkeypatch
) -> None:
    """一致性评测经 Job 框架执行：活跃期重复提交返回 409，暂停后可重新提交并成功完成。"""

    import backend.api.consistency_evaluation as eval_api

    engine, factory = _file_session_factory(tmp_path, "eval-job.sqlite3")
    ids = _seed_evaluation_project(factory)
    started = threading.Event()
    mode = {"cancelable": True}

    class ControllableAsyncRunner:
        async def arun(self, *, manifest, work_dir, cancel_token=None):
            if mode["cancelable"]:
                started.set()
                assert cancel_token is not None
                await cancel_token.wait()
                raise JobCancelledError("cancelled test runner")
            return PassingRunner().run(manifest=manifest, work_dir=work_dir)

    class TestEvalService(ConsistencyEvaluationService):
        def __init__(self, repository, **kwargs):
            super().__init__(
                repository,
                work_dir=tmp_path / "eval-work",
                comfy_client=EvalFakeComfyClient(),
                runtime_probe=_ready_runtime,
                process_runner=ControllableAsyncRunner(),
                **kwargs,
            )

    monkeypatch.setattr(eval_api, "ConsistencyEvaluationService", TestEvalService)
    registry = JobRegistry()
    registry.register(
        ConsistencyEvaluationHandler(
            service_factory=lambda session, store: TestEvalService(
                __import__(
                    "backend.repositories.consistency_evaluation_repository",
                    fromlist=["ConsistencyEvaluationRepository"],
                ).ConsistencyEvaluationRepository(session),
                store=store,
            )
        )
    )
    runtime = JobRuntime(
        session_factory=factory,
        registry=registry,
        lane_concurrencies={JobLane.LLM: 1, JobLane.RENDER: 1, JobLane.EVAL: 1},
        poll_interval_seconds=0.1,
    )
    app = FastAPI()
    app.include_router(consistency_router)
    app.include_router(jobs_router)
    app.dependency_overrides[get_session_factory] = lambda: factory
    app.dependency_overrides[get_job_runtime] = lambda: runtime

    runtime.start()
    try:
        with TestClient(app) as client:
            first = client.post(
                f"/api/consistency-evaluations/batches/{ids['batch_id']}"
            )
            assert first.status_code == 202, first.text
            first_job = first.json()["job"]
            eval_task_id = first.json()["task"]["id"]
            assert first_job is not None
            assert first_job["lane"] == JobLane.EVAL.value

            _wait_until(lambda: started.is_set(), timeout=5.0)

            # 同一批次活跃评测中重复提交必须返回 409。
            dup = client.post(
                f"/api/consistency-evaluations/batches/{ids['batch_id']}"
            )
            assert dup.status_code == 409
            assert dup.json()["detail"]["code"] == "job.already_active"

            # 暂停评测并等待转 suspended。
            assert client.post(f"/api/jobs/{first_job['id']}/suspend").status_code == 200
            _wait_until(
                lambda: client.get(f"/api/jobs/{first_job['id']}").json()["status"]
                == JobStatus.SUSPENDED.value,
                timeout=5.0,
            )
            suspended_task = client.get(
                f"/api/consistency-evaluations/tasks/{eval_task_id}"
            ).json()
            assert suspended_task["status"] == ConsistencyEvaluationStatus.SUSPENDED.value

            # 重新提交 suspended 的评测：复用快照任务 ID 并创建新 Job 成功跑通。
            mode["cancelable"] = False
            retry = client.post(
                f"/api/consistency-evaluations/batches/{ids['batch_id']}"
            )
            assert retry.status_code == 202
            retry_job = retry.json()["job"]
            assert retry.json()["task"]["id"] == eval_task_id
            assert retry_job is not None and retry_job["id"] != first_job["id"]

            _wait_until(
                lambda: client.get(f"/api/jobs/{retry_job['id']}").json()["status"]
                == JobStatus.SUCCEEDED.value,
                timeout=5.0,
            )
            done_task = client.get(
                f"/api/consistency-evaluations/tasks/{eval_task_id}"
            ).json()
            assert done_task["status"] == ConsistencyEvaluationStatus.SUCCEEDED.value
            assert done_task["tracks"][0]["passed"] is True

            # 已成功快照再次提交保持幂等，不创建新 Job。
            idempotent = client.post(
                f"/api/consistency-evaluations/batches/{ids['batch_id']}"
            )
            assert idempotent.status_code == 202
            assert idempotent.json()["task"]["id"] == eval_task_id
            assert idempotent.json()["job"]["id"] == retry_job["id"]
    finally:
        runtime.stop()
        engine.dispose()


def test_consistency_evaluation_reconcile_interrupted_and_resubmit_recovery(
    tmp_path: Path, monkeypatch
) -> None:
    """一致性评测租约过期对账后状态转 suspended(consistency.runtime_interrupted)，可再次提交恢复。"""

    import backend.api.consistency_evaluation as eval_api
    from backend.repositories.consistency_evaluation_repository import (
        ConsistencyEvaluationRepository,
    )

    engine, factory = _file_session_factory(tmp_path, "eval-reconcile.sqlite3")
    ids = _seed_evaluation_project(factory)

    class TestEvalService(ConsistencyEvaluationService):
        def __init__(self, repository, **kwargs):
            super().__init__(
                repository,
                work_dir=tmp_path / "eval-work",
                comfy_client=EvalFakeComfyClient(),
                runtime_probe=_ready_runtime,
                process_runner=PassingRunner(),
                **kwargs,
            )

    monkeypatch.setattr(eval_api, "ConsistencyEvaluationService", TestEvalService)
    handler = ConsistencyEvaluationHandler(
        service_factory=lambda session, store: TestEvalService(
            ConsistencyEvaluationRepository(session), store=store
        )
    )
    registry = JobRegistry()
    registry.register(handler)
    runtime = JobRuntime(session_factory=factory, registry=registry)
    try:
        with factory() as session:
            task, job, created = TestEvalService(
                ConsistencyEvaluationRepository(session)
            ).submit_task(ids["batch_id"])
            assert created is True and job is not None
            task_id = task.id
            job_id = job.id
            claimed = JobRepository(session).claim_next(
                JobLane.EVAL, owner_id="crashed-eval", lease_seconds=5.0
            )
            assert claimed is not None
            handler.on_start(session, claimed)
            claimed.lease_expires_at = utc_now() - timedelta(seconds=5)
            session.commit()

        assert runtime.reconcile_once() == [job_id]
        with factory() as session:
            reconciled_task = ConsistencyEvaluationRepository(session).get_task(task_id)
            assert reconciled_task is not None
            assert reconciled_task.status == ConsistencyEvaluationStatus.SUSPENDED
            assert reconciled_task.error_code == "consistency.runtime_interrupted"
            assert reconciled_task.error_message is None

            # 再次提交可重置 suspended 任务并创建新的排队 Job。
            retried_task, retried_job, created_again = TestEvalService(
                ConsistencyEvaluationRepository(session)
            ).submit_task(ids["batch_id"])
            assert created_again is True and retried_job is not None
            assert retried_task.id == task_id
            assert retried_task.status == ConsistencyEvaluationStatus.PENDING
            assert retried_job.id != job_id
    finally:
        engine.dispose()


def test_mark_started_fences_reconciled_job_and_honors_prestart_cancel_request(
    tmp_path: Path,
) -> None:
    """认领后至启动前若已失租对账或收到暂停请求，Runner 不得再调用 on_start 或执行 handler.run。"""

    engine, factory = _file_session_factory(tmp_path, "mark-started-fence.sqlite3")
    run_calls: list[int] = []

    async def tracked_run(ctx: JobContext) -> JobRunOutcome:
        run_calls.append(ctx.job_id)
        return JobRunOutcome(status=JobStatus.SUCCEEDED)

    registry = JobRegistry()
    handler = _StubHandler(kind=JobKind.CHARACTER_EXTRACTION, lane=JobLane.LLM, run_fn=tracked_run)
    registry.register(handler)
    runtime = JobRuntime(session_factory=factory, registry=registry)
    runner = runtime._lanes[JobLane.LLM]

    try:
        # 1) 认领后在对账完成才进入 _mark_started：必须直接中止，不得再触发 on_start/run 或追加事件。
        with factory() as session:
            repo = JobRepository(session)
            j1 = repo.create_job(
                kind=JobKind.CHARACTER_EXTRACTION,
                lane=JobLane.LLM,
                project_id=None,
                target_type=JobTargetType.COMIC_PROJECT.value,
                target_id=901,
            )
            claimed1 = repo.claim_next(JobLane.LLM, owner_id="w1", lease_seconds=5.0)
            assert claimed1 is not None
            j1_id = j1.id
            snapshot1 = {
                "id": claimed1.id,
                "kind": claimed1.kind,
                "lane": claimed1.lane,
                "project_id": claimed1.project_id,
                "target_type": claimed1.target_type,
                "target_id": claimed1.target_id,
                "params": {},
                "run_token": str(claimed1.run_token),
                "attempt": claimed1.attempt,
            }
            claimed1.lease_expires_at = utc_now() - timedelta(seconds=5)
            session.commit()

        assert runtime.reconcile_once() == [j1_id]
        asyncio.run(runner._execute_job(snapshot1, asyncio.Event()))
        assert handler.started == []
        assert run_calls == []
        with factory() as session:
            events1 = JobRepository(session).list_events(j1_id)
            assert [e.data.get("status") for e in events1] == [JobStatus.SUSPENDED.value]

        # 2) 认领后至启动前用户写入 cancel_requested=True：不得进入 handler.run，立即转 suspended。
        with factory() as session:
            repo = JobRepository(session)
            j2 = repo.create_job(
                kind=JobKind.CHARACTER_EXTRACTION,
                lane=JobLane.LLM,
                project_id=None,
                target_type=JobTargetType.COMIC_PROJECT.value,
                target_id=902,
            )
            claimed2 = repo.claim_next(JobLane.LLM, owner_id="w1", lease_seconds=30.0)
            assert claimed2 is not None
            j2_id = j2.id
            snapshot2 = {
                "id": claimed2.id,
                "kind": claimed2.kind,
                "lane": claimed2.lane,
                "project_id": claimed2.project_id,
                "target_type": claimed2.target_type,
                "target_id": claimed2.target_id,
                "params": {},
                "run_token": str(claimed2.run_token),
                "attempt": claimed2.attempt,
            }
            claimed2.cancel_requested = True
            session.commit()

        asyncio.run(runner._execute_job(snapshot2, asyncio.Event()))
        assert run_calls == []
        with factory() as session:
            stored2 = JobRepository(session).get_job(j2_id)
            assert stored2 is not None
            assert stored2.status == JobStatus.SUSPENDED
            assert stored2.active_key is None
        assert (902, JobStatus.SUSPENDED, None) in handler.finished
    finally:
        engine.dispose()


def test_events_sse_pagination_over_500_events_and_concurrent_append(
    tmp_path: Path,
) -> None:
    """超过 500 条事件时 SSE 必须分页完整重放且并发追加事件不得冲突丢号。"""

    engine, factory = _file_session_factory(tmp_path, "events-page.sqlite3")
    runtime = JobRuntime(session_factory=factory, poll_interval_seconds=0.1)
    try:
        with factory() as session:
            repo = JobRepository(session)
            job = repo.create_job(
                kind=JobKind.CHARACTER_EXTRACTION,
                lane=JobLane.LLM,
                project_id=None,
                target_type=JobTargetType.COMIC_PROJECT.value,
                target_id=903,
            )
            claimed = repo.claim_next(JobLane.LLM, owner_id="w", lease_seconds=30.0)
            assert claimed is not None
            job_id = job.id
            run_token = str(claimed.run_token)

        # 6 线程并发追加 30 条事件，校验无冲突且序列严格连续。
        barrier = threading.Barrier(6)

        def _append_batch(worker_idx: int) -> list[int]:
            barrier.wait(timeout=5.0)
            seqs: list[int] = []
            for idx in range(5):
                with factory() as session:
                    ev = JobRepository(session).append_event(
                        job_id,
                        event_type="progress",
                        data={"worker": worker_idx, "idx": idx},
                        expected_run_token=run_token,
                    )
                    assert ev is not None
                    seqs.append(ev.seq)
            return seqs

        with ThreadPoolExecutor(max_workers=6) as pool:
            nested = list(pool.map(_append_batch, range(6)))
        all_seqs = sorted(seq for sub in nested for seq in sub)
        assert all_seqs == list(range(1, 31))

        # 补齐到 1250 条事件并完结 Job，验证 SSE 跨页 (>500) 完整输出与 Last-Event-ID 续传。
        with factory() as session:
            repo = JobRepository(session)
            for idx in range(31, 1251):
                repo.append_event(
                    job_id,
                    event_type="progress",
                    data={"seq": idx},
                    commit=False,
                )
            repo.finish_job(job_id, run_token=run_token, status=JobStatus.SUCCEEDED, commit=False)
            session.commit()
            # 终态后携带旧 run_token 追加事件必须被围栏拦截。
            assert (
                repo.append_event(
                    job_id,
                    event_type="progress",
                    data={"stale": True},
                    expected_run_token=run_token,
                )
                is None
            )

        app = FastAPI()
        app.include_router(jobs_router)
        app.dependency_overrides[get_session_factory] = lambda: factory
        app.dependency_overrides[get_job_runtime] = lambda: runtime
        with TestClient(app) as client:
            full = _parse_sse_stream(client.get(f"/api/jobs/{job_id}/events").text)
            assert len(full) == 1251
            assert [int(e["id"]) for e in full[:-1]] == list(range(1, 1251))
            assert full[-1]["event"] == "done"
            assert full[-1]["id"] == "1250"

            partial = _parse_sse_stream(
                client.get(
                    f"/api/jobs/{job_id}/events",
                    headers={"Last-Event-ID": "600"},
                ).text
            )
            assert len(partial) == 651
            assert partial[0]["id"] == "601"
            assert partial[-1]["event"] == "done"
            assert partial[-1]["id"] == "1250"
    finally:
        engine.dispose()


def test_fenced_zombie_consistency_evaluation_worker_cannot_corrupt_task_or_events(
    tmp_path: Path,
) -> None:
    """一致性评测失租对账后，滞后返回的僵尸 worker 绝不可覆写 task/track 或追加终态后事件。"""

    from backend.repositories.consistency_evaluation_repository import (
        ConsistencyEvaluationRepository,
    )

    engine, factory = _file_session_factory(tmp_path, "zombie-eval.sqlite3")
    ids = _seed_evaluation_project(factory)
    arun_started = threading.Event()
    arun_release = threading.Event()

    class SlowPassingRunner:
        async def arun(self, *, manifest, work_dir, cancel_token=None):
            del cancel_token
            arun_started.set()
            await asyncio.to_thread(arun_release.wait, 10.0)
            return PassingRunner().run(manifest=manifest, work_dir=work_dir)

    class EvalService(ConsistencyEvaluationService):
        def __init__(self, repository, **kwargs):
            super().__init__(
                repository,
                work_dir=tmp_path / "eval-work",
                comfy_client=EvalFakeComfyClient(),
                runtime_probe=_ready_runtime,
                process_runner=SlowPassingRunner(),
                **kwargs,
            )

    registry = JobRegistry()
    registry.register(
        ConsistencyEvaluationHandler(
            service_factory=lambda session, store: EvalService(
                ConsistencyEvaluationRepository(session),
                store=store,
            )
        )
    )
    runtime = JobRuntime(
        session_factory=factory,
        registry=registry,
        lane_concurrencies={JobLane.LLM: 1, JobLane.RENDER: 1, JobLane.EVAL: 1},
        poll_interval_seconds=0.1,
        lease_seconds=30.0,
        lease_renew_seconds=30.0,
        reconcile_interval_seconds=30.0,
    )
    runtime.start()
    try:
        with factory() as session:
            task, job, _ = EvalService(
                ConsistencyEvaluationRepository(session)
            ).submit_task(ids["batch_id"])
            assert job is not None
            task_id, job_id = task.id, job.id

        runtime.wake_lane(JobLane.EVAL)
        _wait_until(lambda: arun_started.is_set(), timeout=10.0)

        with factory() as session:
            stored_job = JobRepository(session).get_job(job_id)
            assert stored_job is not None
            stored_job.lease_expires_at = utc_now() - timedelta(seconds=5)
            session.commit()

        assert runtime.reconcile_once() == [job_id]
        with factory() as session:
            events_after_reconcile = JobRepository(session).list_events(job_id)

        arun_release.set()
        _wait_until(
            lambda: job_id not in runtime._lanes[JobLane.EVAL]._active,
            timeout=5.0,
        )

        with factory() as session:
            final_job = JobRepository(session).get_job(job_id)
            final_task = ConsistencyEvaluationRepository(session).get_task(task_id)
            final_events = JobRepository(session).list_events(job_id)
            assert final_job is not None
            assert final_job.status == JobStatus.SUSPENDED
            assert final_job.error_code == "job.interrupted"
            assert final_task is not None
            assert final_task.status == ConsistencyEvaluationStatus.SUSPENDED
            assert final_task.error_code == "consistency.runtime_interrupted"
            assert all(track.status.value == "pending" for track in final_task.tracks)
            assert len(final_events) == len(events_after_reconcile)
    finally:
        arun_release.set()
        runtime.stop(grace_seconds=0.2)
        engine.dispose()


def test_fenced_zombie_reference_worker_cannot_double_submit_or_mutate_after_continue(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """参考图失租对账且用户续跑新 Job 后，僵尸旧 worker 不可再提交后续视角或污染旧 Job 事件流。"""

    from dataclasses import replace
    from backend.repositories.reference_generation_repository import (
        ReferenceGenerationRepository,
    )
    from backend.services.references.generation_service import ReferenceGenerationService
    from backend.models.enums import ReferenceSourceMode

    engine, factory = _file_session_factory(tmp_path, "zombie-ref.sqlite3")
    ids = _seed_reference_project(factory)
    w1_entered = threading.Event()
    w1_release = threading.Event()
    w2_entered = threading.Event()
    w2_release = threading.Event()
    submits: list[tuple[int, str]] = []
    lock = threading.Lock()

    class RaceRenderer(FakeRenderer):
        async def submit(self, *, spec, seed):
            with lock:
                idx = len(submits) + 1
                submits.append((idx, spec["reference_target"]["role"]))
            submission = await super().submit(spec=spec, seed=seed)
            return replace(submission, external_id=f"sub-{idx}")

        async def wait(self, submission, *, poll_interval_seconds, timeout_seconds):
            artifacts = await super().wait(
                submission,
                poll_interval_seconds=poll_interval_seconds,
                timeout_seconds=timeout_seconds,
            )
            if submission.external_id == "sub-1":
                w1_entered.set()
                await asyncio.to_thread(w1_release.wait, 10.0)
            elif submission.external_id == "sub-2":
                w2_entered.set()
                await asyncio.to_thread(w2_release.wait, 10.0)
            return artifacts

    renderer = RaceRenderer()
    monkeypatch.setattr(
        ref_gen_service_module,
        "backend_for_preset",
        lambda *args, **kwargs: renderer,
    )

    registry = JobRegistry()
    registry.register(ReferenceGenerationHandler(poll_interval_seconds=0.05))
    runtime = JobRuntime(
        session_factory=factory,
        registry=registry,
        lane_concurrencies={JobLane.LLM: 1, JobLane.RENDER: 2, JobLane.EVAL: 1},
        poll_interval_seconds=0.1,
        lease_seconds=30.0,
        lease_renew_seconds=30.0,
        reconcile_interval_seconds=30.0,
    )
    runtime.start()
    try:
        with factory() as session:
            task, first_job = ReferenceGenerationService(
                ReferenceGenerationRepository(session)
            ).submit_reference_task(
                project_id=ids["project_id"],
                entity_type=VisualEntityType.CHARACTER,
                character_id=ids["character_id"],
                tool_preset_id=ids["tool_id"],
                roles=[VisualAssetRole.IDENTITY_FACE, VisualAssetRole.IDENTITY_FULL_BODY],
                source_mode=ReferenceSourceMode.NONE,
                candidate_count=1,
                prompts={
                    "identity_face": {"positive": "face", "negative": ""},
                    "identity_full_body": {"positive": "body", "negative": ""},
                },
            )
            task_id, job1_id = task.id, first_job.id

        runtime.wake_lane(JobLane.RENDER)
        _wait_until(lambda: w1_entered.is_set(), timeout=10.0)

        # 模拟 Job #1 租约超时并被对账。
        with factory() as session:
            stored = JobRepository(session).get_job(job1_id)
            assert stored is not None
            stored.lease_expires_at = utc_now() - timedelta(seconds=5)
            session.commit()
        assert runtime.reconcile_once() == [job1_id]
        with factory() as session:
            job1_events_after_reconcile = JobRepository(session).list_events(job1_id)

        # 用户发起续跑，创建并启动 Job #2（此时 task.status 回到 RUNNING）。
        with factory() as session:
            _, second_job = ReferenceGenerationService(
                ReferenceGenerationRepository(session)
            ).submit_continue_task(task_id)
            job2_id = second_job.id
        runtime.wake_lane(JobLane.RENDER)
        _wait_until(lambda: w2_entered.is_set(), timeout=10.0)

        # 放行僵尸 Job #1，等待其退出；期间 Job #2 仍阻塞在 sub-2，绝不能出现第 3 次提交！
        w1_release.set()
        _wait_until(
            lambda: job1_id not in runtime._lanes[JobLane.RENDER]._active,
            timeout=5.0,
        )
        assert len(submits) == 2

        # 放行 Job #2 完成剩余视角。
        w2_release.set()

        def _job2_succeeded() -> bool:
            with factory() as session:
                stored2 = JobRepository(session).get_job(job2_id)
                return stored2 is not None and stored2.status == JobStatus.SUCCEEDED

        _wait_until(_job2_succeeded, timeout=10.0)

        assert [role for _, role in submits] == [
            "identity_face",
            "identity_face",
            "identity_full_body",
        ]
        with factory() as session:
            assert len(JobRepository(session).list_events(job1_id)) == len(
                job1_events_after_reconcile
            )
            final_task = ReferenceGenerationRepository(session).get_task(task_id)
            assert final_task is not None
            assert final_task.status == GenerationTaskStatus.SUCCEEDED
            assert final_task.progress["completed"] == 2
    finally:
        w1_release.set()
        w2_release.set()
        runtime.stop(grace_seconds=0.2)
        engine.dispose()


def test_graceful_shutdown_kills_eval_subprocess_without_marking_job_failed(
    tmp_path: Path,
) -> None:
    """优雅停机必须按 grace_seconds 及时终止正在运行的 eval 子进程，且不把 Job 误标为 failed。"""

    from backend.evaluation.runtime import ViStoryBenchProcessRunner
    from backend.repositories.consistency_evaluation_repository import (
        ConsistencyEvaluationRepository,
    )

    engine, factory = _file_session_factory(tmp_path, "graceful-stop-eval.sqlite3")
    ids = _seed_evaluation_project(factory)
    pid_file = tmp_path / "eval_child_pid.txt"
    child_script = (
        f"import os, pathlib, time; "
        f"pathlib.Path({str(pid_file)!r}).write_text(str(os.getpid())); "
        f"time.sleep(60)"
    )

    class SleepingSubprocessRunner(ViStoryBenchProcessRunner):
        @staticmethod
        def _prepare_command(*, manifest, work_dir):
            del manifest
            resolved = work_dir.resolve()
            resolved.mkdir(parents=True, exist_ok=True)
            return resolved, resolved / "result.json", [sys.executable, "-c", child_script]

    class EvalService(ConsistencyEvaluationService):
        def __init__(self, repository, **kwargs):
            super().__init__(
                repository,
                work_dir=tmp_path / "eval-work",
                comfy_client=EvalFakeComfyClient(),
                runtime_probe=_ready_runtime,
                process_runner=SleepingSubprocessRunner(timeout_seconds=60.0),
                **kwargs,
            )

    registry = JobRegistry()
    registry.register(
        ConsistencyEvaluationHandler(
            service_factory=lambda session, store: EvalService(
                ConsistencyEvaluationRepository(session),
                store=store,
            )
        )
    )
    runtime = JobRuntime(
        session_factory=factory,
        registry=registry,
        lane_concurrencies={JobLane.LLM: 1, JobLane.RENDER: 1, JobLane.EVAL: 1},
        poll_interval_seconds=0.1,
        lease_seconds=30.0,
        lease_renew_seconds=10.0,
    )
    runtime.start()
    try:
        with factory() as session:
            task, job, _ = EvalService(
                ConsistencyEvaluationRepository(session)
            ).submit_task(ids["batch_id"])
            assert job is not None
            task_id, job_id = task.id, job.id

        runtime.wake_lane(JobLane.EVAL)
        _wait_until(lambda: pid_file.exists(), timeout=10.0)
        child_pid = int(pid_file.read_text(encoding="utf-8").strip())

        started_stop = time.monotonic()
        runtime.stop(grace_seconds=0.1)
        assert time.monotonic() - started_stop < 3.0

        # 验证子进程已经真正退出而非残留孤儿进程。
        if os.name == "nt":
            import ctypes

            handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, child_pid)
            if handle:
                exit_code = ctypes.c_ulong()
                ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code))
                ctypes.windll.kernel32.CloseHandle(handle)
                assert exit_code.value != 259  # STILL_ACTIVE
        else:
            with pytest.raises(ProcessLookupError):
                os.kill(child_pid, 0)

        with factory() as session:
            stored_job = JobRepository(session).get_job(job_id)
            stored_task = ConsistencyEvaluationRepository(session).get_task(task_id)
            assert stored_job is not None
            assert stored_job.status == JobStatus.RUNNING
            assert stored_job.error_code is None
            assert stored_task is not None
            assert stored_task.status != ConsistencyEvaluationStatus.FAILED
    finally:
        runtime.stop(grace_seconds=0.1)
        engine.dispose()


def test_concurrent_consistency_evaluation_submit_returns_one_success_and_409_conflict(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """并发重复提交同一批次的一致性评测时，必须严格一个成功、其余返回 409 job.already_active。"""

    from backend.repositories.consistency_evaluation_repository import (
        ConsistencyEvaluationRepository,
    )

    engine, factory = _file_session_factory(tmp_path, "concurrent-eval-submit.sqlite3")
    ids = _seed_evaluation_project(factory)
    barrier = threading.Barrier(2)
    orig_find = ConsistencyEvaluationRepository.find_same_evaluation
    hits = [0]
    hit_lock = threading.Lock()

    def _synced_find(self, *args, **kwargs):
        result = orig_find(self, *args, **kwargs)
        with hit_lock:
            hits[0] += 1
            current = hits[0]
        if current <= 2:
            barrier.wait(timeout=5.0)
        return result

    monkeypatch.setattr(ConsistencyEvaluationRepository, "find_same_evaluation", _synced_find)
    try:
        def _submit(_idx: int) -> tuple[str, Any]:
            with factory() as session:
                service = ConsistencyEvaluationService(
                    ConsistencyEvaluationRepository(session),
                    work_dir=tmp_path / "eval-work",
                    comfy_client=EvalFakeComfyClient(),
                    runtime_probe=_ready_runtime,
                    process_runner=PassingRunner(),
                )
                try:
                    task, job, created = service.submit_task(ids["batch_id"])
                    return ("ok", (task.id, job.id if job else None, created))
                except AppError as exc:
                    return ("app_error", (exc.status_code, exc.code))

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(_submit, range(2)))

        ok_outcomes = [item for item in outcomes if item[0] == "ok"]
        err_outcomes = [item for item in outcomes if item[0] == "app_error"]
        assert len(ok_outcomes) == 1
        assert err_outcomes == [("app_error", (409, "job.already_active"))]
    finally:
        engine.dispose()


def test_concurrent_consistency_evaluation_get_config_race_recovers_safely(
    tmp_path: Path,
) -> None:
    """并发首次读取 ConsistencyEvaluationConfig(id=1) 时，命中 IntegrityError 与 SQLITE_BUSY_SNAPSHOT 均须安全恢复。"""

    from backend.repositories.consistency_evaluation_repository import (
        ConsistencyEvaluationRepository,
    )

    # 1) 四线程确定性同时观察到 id=1 缺失，命中唯一键 IntegrityError 后全部返回同一单例配置。
    engine1, factory1 = _file_session_factory(tmp_path, "concurrent-get-config-ie.sqlite3")
    barrier1 = threading.Barrier(4)
    try:
        def _load_default(_idx: int) -> tuple[int, float]:
            with factory1() as session:
                orig_get = session.get
                waited = [False]

                def _synced_get(entity, ident, *args, **kwargs):
                    value = orig_get(entity, ident, *args, **kwargs)
                    if (
                        entity is ConsistencyEvaluationConfig
                        and ident == 1
                        and value is None
                        and not waited[0]
                    ):
                        waited[0] = True
                        barrier1.wait(timeout=5.0)
                    return value

                session.get = _synced_get  # type: ignore[method-assign]
                config = ConsistencyEvaluationRepository(session).get_config()
                return (config.id, config.cids_cross_min)

        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(_load_default, range(4)))

        assert results == [(1, 0.45)] * 4
        with factory1() as session:
            rows = list(session.scalars(select(ConsistencyEvaluationConfig)))
            assert len(rows) == 1 and rows[0].id == 1
    finally:
        engine1.dispose()

    # 2) 两线程显式持有 SQLite WAL 只读快照（BEGIN）再初始化 id=1，后写入者必触发 SQLITE_BUSY_SNAPSHOT 并安全重读。
    engine2, factory2 = _file_session_factory(tmp_path, "concurrent-get-config-wal.sqlite3")
    barrier2 = threading.Barrier(2)
    t0_committed = threading.Event()
    try:
        def _load_with_open_read(idx: int) -> tuple[int, float]:
            with factory2() as session:
                session.execute(text("BEGIN"))
                orig_get = session.get
                waited = [False]

                def _synced_get(entity, ident, *args, **kwargs):
                    value = orig_get(entity, ident, *args, **kwargs)
                    if (
                        entity is ConsistencyEvaluationConfig
                        and ident == 1
                        and value is None
                        and not waited[0]
                    ):
                        waited[0] = True
                        barrier2.wait(timeout=5.0)
                        if idx == 1:
                            assert t0_committed.wait(timeout=5.0)
                    return value

                session.get = _synced_get  # type: ignore[method-assign]
                config = ConsistencyEvaluationRepository(session).get_config()
                if idx == 0:
                    t0_committed.set()
                return (config.id, config.cids_cross_min)

        with ThreadPoolExecutor(max_workers=2) as pool:
            wal_results = list(pool.map(_load_with_open_read, range(2)))

        assert wal_results == [(1, 0.45), (1, 0.45)]
        with factory2() as session:
            rows = list(session.scalars(select(ConsistencyEvaluationConfig)))
            assert len(rows) == 1 and rows[0].id == 1
    finally:
        engine2.dispose()


def test_concurrent_consistency_evaluation_submit_recovers_open_read_snapshot_and_stale_integrity_error(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """并发提交在持有 WAL 只读快照、commit=False 旧快照唯一冲突及并发重试 SUSPENDED 时均须稳定收敛为单成功+409。"""

    from backend.repositories.consistency_evaluation_repository import (
        ConsistencyEvaluationRepository,
    )

    # 1) 显式持有 BEGIN 只读快照，强制线程 0 先提交后再放行线程 1，验证不会因 SQLITE_BUSY_SNAPSHOT 报 500。
    engine1, factory1 = _file_session_factory(tmp_path, "eval-submit-wal-snapshot.sqlite3")
    ids1 = _seed_evaluation_project(factory1)
    with factory1() as session:
        ConsistencyEvaluationRepository(session).get_config()

    barrier1 = threading.Barrier(2)
    winner_committed = threading.Event()
    orig_find = ConsistencyEvaluationRepository.find_same_evaluation

    def _submit_with_open_read(idx: int) -> tuple[str, Any]:
        with factory1() as session:
            repo = ConsistencyEvaluationRepository(session)
            synced = [False]

            def _hooked_find(*args, **kwargs):
                if not synced[0]:
                    synced[0] = True
                    session.execute(text("BEGIN"))
                    value = orig_find(repo, *args, **kwargs)
                    barrier1.wait(timeout=5.0)
                    if idx == 1:
                        assert winner_committed.wait(timeout=5.0)
                    return value
                return orig_find(repo, *args, **kwargs)

            repo.find_same_evaluation = _hooked_find  # type: ignore[method-assign]
            service = ConsistencyEvaluationService(
                repo,
                work_dir=tmp_path / "eval-work-1",
                comfy_client=EvalFakeComfyClient(),
                runtime_probe=_ready_runtime,
                process_runner=PassingRunner(),
            )
            try:
                task, job, created = service.submit_task(ids1["batch_id"])
                if idx == 0:
                    winner_committed.set()
                return ("ok", (task.id, job.id if job else None, created))
            except AppError as exc:
                return ("app_error", (exc.status_code, exc.code))

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes1 = list(pool.map(_submit_with_open_read, range(2)))

        assert outcomes1[0][0] == "ok" and outcomes1[0][1][2] is True
        assert outcomes1[1] == ("app_error", (409, "job.already_active"))
        with factory1() as session:
            assert len(list(session.scalars(select(ConsistencyEvaluationTask)))) == 1
            assert len(list(session.scalars(select(BackgroundJob)))) == 1

        # 2) 模拟 commit=False 命中真实 IntegrityError 后因外层旧快照导致 find_same_evaluation 返回 None：
        #    submit_task 必须整事务回滚并在新快照上重试收敛为 409 job.already_active。
        with factory1() as session:
            repo = ConsistencyEvaluationRepository(session)
            stale_calls = [0]

            def _stale_then_fresh(*args, **kwargs):
                stale_calls[0] += 1
                # 第 1 次：submit_task 预检；第 2 次：create_task(commit=False) 捕获 IntegrityError 后的旧快照重读。
                if stale_calls[0] <= 2:
                    return None
                return orig_find(repo, *args, **kwargs)

            repo.find_same_evaluation = _stale_then_fresh  # type: ignore[method-assign]
            service = ConsistencyEvaluationService(
                repo,
                work_dir=tmp_path / "eval-work-1",
                comfy_client=EvalFakeComfyClient(),
                runtime_probe=_ready_runtime,
                process_runner=PassingRunner(),
            )
            with pytest.raises(AppError) as stale_exc:
                service.submit_task(ids1["batch_id"])
            assert stale_exc.value.status_code == 409
            assert stale_exc.value.code == "job.already_active"
            assert stale_calls[0] >= 3

        # 3) 已存在的 SUSPENDED 评测任务被两线程并发重试时，严格一个重置成功、另一个返回 409 job.already_active。
        first_task_id, first_job_id, _ = outcomes1[0][1]
        with factory1() as session:
            job_repo = JobRepository(session)
            claimed = job_repo.claim_next(JobLane.EVAL, owner_id="w1", lease_seconds=30.0)
            assert claimed is not None and claimed.id == first_job_id
            assert job_repo.finish_job(
                first_job_id,
                run_token=str(claimed.run_token),
                status=JobStatus.SUSPENDED,
            )
            ConsistencyEvaluationRepository(session).update_task(
                task_id=first_task_id,
                status=ConsistencyEvaluationStatus.SUSPENDED,
                progress={"phase": "suspended"},
            )

        barrier_retry = threading.Barrier(2)
        retry_winner_done = threading.Event()

        def _retry_suspended(idx: int) -> tuple[str, Any]:
            with factory1() as session:
                repo = ConsistencyEvaluationRepository(session)
                synced = [False]

                def _hooked_find(*args, **kwargs):
                    if not synced[0]:
                        synced[0] = True
                        session.execute(text("BEGIN"))
                        value = orig_find(repo, *args, **kwargs)
                        barrier_retry.wait(timeout=5.0)
                        if idx == 1:
                            assert retry_winner_done.wait(timeout=5.0)
                        return value
                    return orig_find(repo, *args, **kwargs)

                repo.find_same_evaluation = _hooked_find  # type: ignore[method-assign]
                service = ConsistencyEvaluationService(
                    repo,
                    work_dir=tmp_path / "eval-work-1",
                    comfy_client=EvalFakeComfyClient(),
                    runtime_probe=_ready_runtime,
                    process_runner=PassingRunner(),
                )
                try:
                    task, job, created = service.submit_task(ids1["batch_id"])
                    if idx == 0:
                        retry_winner_done.set()
                    return ("ok", (task.id, job.id if job else None, created, task.status))
                except AppError as exc:
                    return ("app_error", (exc.status_code, exc.code))

        with ThreadPoolExecutor(max_workers=2) as pool:
            retry_outcomes = list(pool.map(_retry_suspended, range(2)))

        assert retry_outcomes[0][0] == "ok"
        assert retry_outcomes[0][1][0] == first_task_id
        assert retry_outcomes[0][1][2] is True
        assert retry_outcomes[0][1][3] == ConsistencyEvaluationStatus.PENDING
        assert retry_outcomes[1] == ("app_error", (409, "job.already_active"))
        with factory1() as session:
            active_jobs = JobRepository(session).list_jobs(
                target_type=JobTargetType.CONSISTENCY_EVALUATION_TASK.value,
                target_id=first_task_id,
                active=True,
            )
            assert len(active_jobs) == 1
    finally:
        monkeypatch.undo()
        engine1.dispose()


def test_concurrent_reference_continue_returns_one_success_and_409_conflict(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """并发继续同一已暂停参考图任务时，即使持有 WAL 只读快照也必须严格一个成功、其余返回 409 job.already_active。"""

    from backend.models.enums import ReferenceSourceMode
    from backend.repositories.reference_generation_repository import (
        ReferenceGenerationRepository,
    )
    from backend.services.references.generation_service import ReferenceGenerationService

    engine, factory = _file_session_factory(tmp_path, "concurrent-ref-continue.sqlite3")
    ids = _seed_reference_project(factory)
    try:
        with factory() as session:
            task, first_job = ReferenceGenerationService(
                ReferenceGenerationRepository(session)
            ).submit_reference_task(
                project_id=ids["project_id"],
                entity_type=VisualEntityType.CHARACTER,
                character_id=ids["character_id"],
                tool_preset_id=ids["tool_id"],
                roles=[VisualAssetRole.IDENTITY_FACE],
                source_mode=ReferenceSourceMode.NONE,
                candidate_count=1,
                prompts={"identity_face": {"positive": "face", "negative": ""}},
            )
            task_id = task.id
            job_repo = JobRepository(session)
            claimed = job_repo.claim_next(JobLane.RENDER, owner_id="w1", lease_seconds=30.0)
            assert claimed is not None and claimed.id == first_job.id
            assert job_repo.finish_job(
                first_job.id,
                run_token=str(claimed.run_token),
                status=JobStatus.SUSPENDED,
            )
            ReferenceGenerationRepository(session).update_task(
                task_id,
                status=GenerationTaskStatus.SUSPENDED,
            )

        barrier = threading.Barrier(2)
        winner_done = threading.Event()
        orig_get_active = JobRepository.get_active_job
        thread_local = threading.local()

        def _synced_get_active(self, *args, **kwargs):
            idx = getattr(thread_local, "idx", None)
            if idx is not None and not getattr(thread_local, "waited", False):
                thread_local.waited = True
                self.session.execute(text("BEGIN"))
                value = orig_get_active(self, *args, **kwargs)
                barrier.wait(timeout=5.0)
                if idx == 1:
                    assert winner_done.wait(timeout=5.0)
                return value
            return orig_get_active(self, *args, **kwargs)

        monkeypatch.setattr(JobRepository, "get_active_job", _synced_get_active)

        def _continue(idx: int) -> tuple[str, Any]:
            thread_local.idx = idx
            thread_local.waited = False
            with factory() as session:
                service = ReferenceGenerationService(
                    ReferenceGenerationRepository(session)
                )
                try:
                    continued_task, job = service.submit_continue_task(task_id)
                    if idx == 0:
                        winner_done.set()
                    return ("ok", (continued_task.id, job.id, continued_task.status))
                except AppError as exc:
                    return ("app_error", (exc.status_code, exc.code))

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(_continue, range(2)))

        assert outcomes[0][0] == "ok"
        assert outcomes[0][1][0] == task_id
        assert outcomes[0][1][2] == GenerationTaskStatus.PENDING
        assert outcomes[1] == ("app_error", (409, "job.already_active"))
        with factory() as session:
            active_jobs = JobRepository(session).list_jobs(
                target_type=JobTargetType.REFERENCE_GENERATION_TASK.value,
                target_id=task_id,
                active=True,
            )
            assert len(active_jobs) == 1
    finally:
        engine.dispose()


def test_consistency_evaluation_submit_racing_with_completion_rolls_back_uncommitted_job(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """评测提交与任务完成竞态，或建任务后建 Job 失败时，SQLite 保存点回滚必须彻底撤销未提交行。"""

    from backend.repositories.consistency_evaluation_repository import (
        ConsistencyEvaluationRepository,
    )

    # 1) 已有 RUNNING 评测在 find_same_evaluation 与 create_job 之间转为 SUCCEEDED：
    #    未提交的 BackgroundJob 必须被外层 rollback 真正撤销，绝不能把孤儿 queued Job 落盘。
    engine1, factory1 = _file_session_factory(tmp_path, "eval-race-succeeded-rollback.sqlite3")
    ids1 = _seed_evaluation_project(factory1)
    try:
        with factory1() as session:
            service = ConsistencyEvaluationService(
                ConsistencyEvaluationRepository(session),
                work_dir=tmp_path / "eval-work-race",
                comfy_client=EvalFakeComfyClient(),
                runtime_probe=_ready_runtime,
                process_runner=PassingRunner(),
            )
            first_task, first_job, created = service.submit_task(ids1["batch_id"])
            assert created is True and first_job is not None
            task_id, first_job_id = first_task.id, first_job.id
            job_repo = JobRepository(session)
            claimed = job_repo.claim_next(JobLane.EVAL, owner_id="w1", lease_seconds=30.0)
            assert claimed is not None and claimed.id == first_job_id
            run_token = str(claimed.run_token)
            ConsistencyEvaluationRepository(session).update_task(
                task_id=task_id,
                status=ConsistencyEvaluationStatus.RUNNING,
            )

        with factory1() as session:
            repo = ConsistencyEvaluationRepository(session)
            orig_find = repo.find_same_evaluation
            raced = [False]

            def _complete_after_find(*args, **kwargs):
                found = orig_find(*args, **kwargs)
                if not raced[0]:
                    raced[0] = True
                    with factory1() as worker_session:
                        assert JobRepository(worker_session).finish_job(
                            first_job_id,
                            run_token=run_token,
                            status=JobStatus.SUCCEEDED,
                        )
                        ConsistencyEvaluationRepository(worker_session).update_task(
                            task_id=task_id,
                            status=ConsistencyEvaluationStatus.SUCCEEDED,
                        )
                return found

            repo.find_same_evaluation = _complete_after_find  # type: ignore[method-assign]
            service = ConsistencyEvaluationService(
                repo,
                work_dir=tmp_path / "eval-work-race",
                comfy_client=EvalFakeComfyClient(),
                runtime_probe=_ready_runtime,
                process_runner=PassingRunner(),
            )
            settled, latest_job, created_new = service.submit_task(ids1["batch_id"])
            assert created_new is False
            assert settled.id == task_id
            assert settled.status == ConsistencyEvaluationStatus.SUCCEEDED
            assert latest_job is not None
            assert latest_job.id == first_job_id
            assert latest_job.status == JobStatus.SUCCEEDED

        with factory1() as session:
            assert JobRepository(session).list_jobs(active=True) == []
            all_jobs = JobRepository(session).list_jobs()
            assert [job.id for job in all_jobs] == [first_job_id]
    finally:
        engine1.dispose()

    # 2) 新建 ConsistencyEvaluationTask(commit=False) 后若 create_job 失败，外层 rollback 必须撤销新建任务。
    engine2, factory2 = _file_session_factory(tmp_path, "eval-new-task-rollback.sqlite3")
    ids2 = _seed_evaluation_project(factory2)
    try:
        def _boom_create_job(*args, **kwargs):
            raise RuntimeError("injected create_job failure")

        monkeypatch.setattr(JobRepository, "create_job", _boom_create_job)
        with factory2() as session:
            service = ConsistencyEvaluationService(
                ConsistencyEvaluationRepository(session),
                work_dir=tmp_path / "eval-work-race-2",
                comfy_client=EvalFakeComfyClient(),
                runtime_probe=_ready_runtime,
                process_runner=PassingRunner(),
            )
            with pytest.raises(RuntimeError, match="injected create_job failure"):
                service.submit_task(ids2["batch_id"])

        with factory2() as session:
            assert list(session.scalars(select(ConsistencyEvaluationTask))) == []
            assert list(session.scalars(select(BackgroundJob))) == []
    finally:
        monkeypatch.undo()
        engine2.dispose()


def test_consistency_evaluation_submit_conflict_recovery_handles_concurrent_transitions(
    tmp_path: Path,
) -> None:
    """并发唯一冲突回收已有任务后，若任务转为 FAILED 必须重置轨道，若已 SUCCEEDED 必须释放事务锁。"""

    from backend.models.enums import ConsistencyTrackStatus
    from backend.repositories.consistency_evaluation_repository import (
        ConsistencyEvaluationRepository,
    )

    engine, factory = _file_session_factory(tmp_path, "eval-conflict-transitions.sqlite3")
    ids = _seed_evaluation_project(factory)
    try:
        with factory() as session:
            service = ConsistencyEvaluationService(
                ConsistencyEvaluationRepository(session),
                work_dir=tmp_path / "eval-work-conflict",
                comfy_client=EvalFakeComfyClient(),
                runtime_probe=_ready_runtime,
                process_runner=PassingRunner(),
            )
            first_task, first_job, _ = service.submit_task(ids["batch_id"])
            assert first_job is not None
            task_id, first_job_id = first_task.id, first_job.id
            claimed = JobRepository(session).claim_next(
                JobLane.EVAL, owner_id="w1", lease_seconds=30.0
            )
            assert claimed is not None
            run_token = str(claimed.run_token)
            ConsistencyEvaluationRepository(session).update_task(
                task_id=task_id,
                status=ConsistencyEvaluationStatus.RUNNING,
            )

        # 1) 首次预检未见任务 -> create_task_or_existing 命中唯一冲突回收 RUNNING 任务 ->
        #    释放外层冲突事务后 worker 刚落库 FAILED（带脏轨道状态）-> 必须完整重置任务与轨道再提交新 Job。
        with factory() as session:
            repo = ConsistencyEvaluationRepository(session)
            orig_find = repo.find_same_evaluation
            orig_rollback = repo.rollback
            find_calls = [0]
            rollback_calls = [0]

            def _miss_first_find(*args, **kwargs):
                find_calls[0] += 1
                if find_calls[0] == 1:
                    return None
                return orig_find(*args, **kwargs)

            def _fail_before_claim_job():
                orig_rollback()
                rollback_calls[0] += 1
                if rollback_calls[0] == 3:
                    with factory() as worker_session:
                        assert JobRepository(worker_session).finish_job(
                            first_job_id,
                            run_token=run_token,
                            status=JobStatus.FAILED,
                            error_code="consistency.evaluation_failed",
                        )
                        worker_repo = ConsistencyEvaluationRepository(worker_session)
                        worker_repo.update_task(
                            task_id=task_id,
                            status=ConsistencyEvaluationStatus.FAILED,
                            error_code="consistency.evaluation_failed",
                        )
                        stored = worker_repo.get_task(task_id)
                        assert stored is not None
                        for track in stored.tracks:
                            worker_repo.update_track(
                                track_id=track.id,
                                status=ConsistencyTrackStatus.ERROR,
                                error_code="consistency.worker_result_missing",
                            )

            repo.find_same_evaluation = _miss_first_find  # type: ignore[method-assign]
            repo.rollback = _fail_before_claim_job  # type: ignore[method-assign]
            service = ConsistencyEvaluationService(
                repo,
                work_dir=tmp_path / "eval-work-conflict",
                comfy_client=EvalFakeComfyClient(),
                runtime_probe=_ready_runtime,
                process_runner=PassingRunner(),
            )
            retried_task, second_job, created_new = service.submit_task(ids["batch_id"])
            assert created_new is True
            assert second_job is not None and second_job.id != first_job_id
            assert retried_task.id == task_id
            assert retried_task.status == ConsistencyEvaluationStatus.PENDING
            assert retried_task.error_code is None
            assert retried_task.tracks
            assert all(
                track.status == ConsistencyTrackStatus.PENDING and track.error_code is None
                for track in retried_task.tracks
            )

        # 2) 任务最终 SUCCEEDED 后，若首次预检错失并经唯一冲突回收 SUCCEEDED 任务，
        #    必须幂等返回且释放底层 SQLite 写事务锁（in_transaction=False）。
        with factory() as session:
            claimed2 = JobRepository(session).claim_next(
                JobLane.EVAL, owner_id="w2", lease_seconds=30.0
            )
            assert claimed2 is not None and claimed2.id == second_job.id
            assert JobRepository(session).finish_job(
                second_job.id,
                run_token=str(claimed2.run_token),
                status=JobStatus.SUCCEEDED,
            )
            ConsistencyEvaluationRepository(session).update_task(
                task_id=task_id,
                status=ConsistencyEvaluationStatus.SUCCEEDED,
            )

        with factory() as session:
            repo = ConsistencyEvaluationRepository(session)
            orig_find = repo.find_same_evaluation
            calls = [0]

            def _miss_first_then_find(*args, **kwargs):
                calls[0] += 1
                if calls[0] == 1:
                    return None
                return orig_find(*args, **kwargs)

            repo.find_same_evaluation = _miss_first_then_find  # type: ignore[method-assign]
            service = ConsistencyEvaluationService(
                repo,
                work_dir=tmp_path / "eval-work-conflict",
                comfy_client=EvalFakeComfyClient(),
                runtime_probe=_ready_runtime,
                process_runner=PassingRunner(),
            )
            settled, latest_job, created_new = service.submit_task(ids["batch_id"])
            assert created_new is False
            assert settled.status == ConsistencyEvaluationStatus.SUCCEEDED
            assert latest_job is not None and latest_job.id == second_job.id
            assert session.connection().connection.dbapi_connection.in_transaction is False
    finally:
        engine.dispose()


def test_reference_continue_racing_with_completion_rolls_back_uncommitted_job(
    tmp_path: Path,
) -> None:
    """参考图续跑在抢占 active_key 后发现任务已转为 SUCCEEDED 时，返回 409 且绝不残留孤儿 Job。"""

    from backend.models.enums import ReferenceSourceMode
    from backend.repositories.reference_generation_repository import (
        ReferenceGenerationRepository,
    )
    from backend.services.references.generation_service import ReferenceGenerationService

    engine, factory = _file_session_factory(tmp_path, "ref-continue-rollback.sqlite3")
    ids = _seed_reference_project(factory)
    try:
        with factory() as session:
            task, first_job = ReferenceGenerationService(
                ReferenceGenerationRepository(session)
            ).submit_reference_task(
                project_id=ids["project_id"],
                entity_type=VisualEntityType.CHARACTER,
                character_id=ids["character_id"],
                tool_preset_id=ids["tool_id"],
                roles=[VisualAssetRole.IDENTITY_FACE],
                source_mode=ReferenceSourceMode.NONE,
                candidate_count=1,
                prompts={"identity_face": {"positive": "face", "negative": ""}},
            )
            task_id, first_job_id = task.id, first_job.id
            job_repo = JobRepository(session)
            claimed = job_repo.claim_next(JobLane.RENDER, owner_id="w1", lease_seconds=30.0)
            assert claimed is not None and claimed.id == first_job_id
            assert job_repo.finish_job(
                first_job_id,
                run_token=str(claimed.run_token),
                status=JobStatus.SUSPENDED,
            )
            ReferenceGenerationRepository(session).update_task(
                task_id,
                status=GenerationTaskStatus.SUSPENDED,
            )

        with factory() as session:
            repo = ReferenceGenerationRepository(session)
            orig_rollback = repo.rollback
            raced = [False]

            def _complete_before_create_job():
                orig_rollback()
                if not raced[0]:
                    raced[0] = True
                    with factory() as other_session:
                        ReferenceGenerationRepository(other_session).update_task(
                            task_id,
                            status=GenerationTaskStatus.SUCCEEDED,
                        )

            repo.rollback = _complete_before_create_job  # type: ignore[method-assign]
            service = ReferenceGenerationService(repo)
            with pytest.raises(AppError) as exc_info:
                service.submit_continue_task(task_id)
            assert exc_info.value.status_code == 409
            assert exc_info.value.code == "reference_generation.task_state_invalid"

        with factory() as session:
            assert JobRepository(session).list_jobs(active=True) == []
            all_jobs = JobRepository(session).list_jobs()
            assert [job.id for job in all_jobs] == [first_job_id]
    finally:
        engine.dispose()


def test_concurrent_consistency_evaluation_update_config_and_commit_true_create_task_wal_recovery(
    tmp_path: Path,
) -> None:
    """并发 update_config 与 commit=True create_task 在持有 WAL 只读快照时均须安全恢复。"""

    from backend.evaluation.runtime import METRIC_VERSION
    from backend.repositories.consistency_evaluation_repository import (
        ConsistencyEvaluationRepository,
    )

    # 1) 并发 update_config 持有显式 BEGIN 只读快照，后写入者不得因 SQLITE_BUSY_SNAPSHOT 失败。
    engine1, factory1 = _file_session_factory(tmp_path, "concurrent-update-config-wal.sqlite3")
    with factory1() as session:
        ConsistencyEvaluationRepository(session).get_config()
    barrier1 = threading.Barrier(2)
    t0_updated = threading.Event()
    try:
        def _update_cfg(idx: int) -> float:
            with factory1() as session:
                repo = ConsistencyEvaluationRepository(session)
                orig_get = repo.get_config
                hooked = [False]

                def _synced_get():
                    if not hooked[0]:
                        hooked[0] = True
                        session.execute(text("BEGIN"))
                        cfg = orig_get()
                        barrier1.wait(timeout=5.0)
                        if idx == 1:
                            assert t0_updated.wait(timeout=5.0)
                        return cfg
                    return orig_get()

                repo.get_config = _synced_get  # type: ignore[method-assign]
                updated = repo.update_config(cids_cross_min=0.5 + idx * 0.1)
                if idx == 0:
                    t0_updated.set()
                return round(updated.cids_cross_min, 2)

        with ThreadPoolExecutor(max_workers=2) as pool:
            updated_values = list(pool.map(_update_cfg, range(2)))
        assert updated_values == [0.5, 0.6]
    finally:
        engine1.dispose()

    # 2) 并发 ConsistencyEvaluationRepository.create_task(..., commit=True) 持有显式 BEGIN 只读快照，
    #    必须由 OperationalError / IntegrityError 重试路径收敛到同一评测任务。
    engine2, factory2 = _file_session_factory(tmp_path, "concurrent-create-task-wal.sqlite3")
    ids2 = _seed_evaluation_project(factory2)
    with factory2() as session:
        readiness = ConsistencyEvaluationService(
            ConsistencyEvaluationRepository(session),
            work_dir=tmp_path / "eval-work-create",
            comfy_client=EvalFakeComfyClient(),
            runtime_probe=_ready_runtime,
            process_runner=PassingRunner(),
        ).batch_readiness(ids2["batch_id"])
        assert readiness["ready"] is True
        manifest = readiness["manifest"]
        source_hash = readiness["source_hash"]
        assert manifest is not None and source_hash is not None

    barrier2 = threading.Barrier(2)
    t0_created = threading.Event()
    try:
        def _create_direct(idx: int) -> int:
            with factory2() as session:
                repo = ConsistencyEvaluationRepository(session)
                session.execute(text("BEGIN"))
                # 先执行一次只读查询把 WAL 快照钉在旧帧，再并发进入 create_task(commit=True)。
                assert repo.find_same_evaluation(
                    batch_task_id=ids2["batch_id"],
                    source_hash=source_hash,
                    metric_version=METRIC_VERSION,
                ) is None
                barrier2.wait(timeout=5.0)
                if idx == 1:
                    assert t0_created.wait(timeout=5.0)
                task = repo.create_task(
                    batch_task_id=ids2["batch_id"],
                    script_id=int(manifest["script_id"]),
                    source_hash=source_hash,
                    thresholds=manifest["thresholds"],
                    manifest=manifest,
                    metric_version=METRIC_VERSION,
                    commit=True,
                )
                if idx == 0:
                    t0_created.set()
                return task.id

        with ThreadPoolExecutor(max_workers=2) as pool:
            task_ids = list(pool.map(_create_direct, range(2)))

        assert len(set(task_ids)) == 1
        with factory2() as session:
            assert len(list(session.scalars(select(ConsistencyEvaluationTask)))) == 1
    finally:
        engine2.dispose()
