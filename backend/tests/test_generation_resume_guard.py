"""后台出图 Job 互斥、暂停保护与遗留外部请求恢复测试；全部使用模拟 Provider。"""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
import hashlib
import threading

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from backend.tests.job_test_helpers import preview_generation
from backend.db.base import Base
from backend.db.engine import create_db_engine
from backend.i18n.errors import AppError, error_payload
from backend.jobs.repository import JobRepository
from backend.models.comic import ComicImage, GenerationRun, GenerationTask
from backend.models.enums import (
    GenerationRunStatus,
    GenerationTaskStatus,
    ImageGenerationProvider,
    JobStatus,
)
from backend.models.time import utc_now
from backend.repositories.comic_repository import ComicRepository
from backend.repositories.generation_repository import GenerationRepository
from backend.services.image_generation_service import ImageGenerationService
from backend.services.renderer_backends import ComfyUIBackend
from backend.storage import get_object_store
from backend.storage.ingest import ImageIngestService
from backend.tests.job_test_helpers import make_image_generation_handler, run_submitted_job
from backend.tests.test_reference_batch_snapshot import _setup_batch


def continue_batch_via_service(service: ImageGenerationService, batch_id: int, preset_id: int):
    return service.submit_continue_for_batch(
        batch_task_id=batch_id,
        tool_preset_id=preset_id,
        candidates_per_page=1,
    )


async def run_continue_batch(
    session: Session,
    service: ImageGenerationService,
    client,
    batch_id: int,
    preset_id: int,
):
    _batch, job = continue_batch_via_service(service, batch_id, preset_id)
    final_job, events = await run_submitted_job(
        session,
        job.id,
        make_image_generation_handler(client),
    )
    session.expire_all()
    return final_job, events


def assert_already_active(exc: Exception) -> None:
    assert isinstance(exc, AppError)
    assert exc.code == "job.already_active"
    assert exc.status_code == 409


def assert_batch_busy_messages() -> None:
    err = AppError("image_generation.batch_busy", status_code=409)
    assert error_payload(err, "zh")["message"] == "当前批次仍在处理页面，请等待当前页面完成后再继续。"
    assert "Wait for the current page" in error_payload(err, "en")["message"]


def _reconcile_expired_job(session: Session, job_id: int, client) -> None:
    """模拟原 worker 失联导致租约过期，并执行真实回收与领域对账。"""

    factory = sessionmaker(bind=session.get_bind(), future=True)
    with factory() as reconcile_session:
        job_repo = JobRepository(reconcile_session)
        job = job_repo.get_job(job_id)
        assert job is not None
        job.lease_expires_at = utc_now() - timedelta(seconds=5)
        expected_run_token = str(job.run_token or "")
        reconcile_session.commit()

        handler = make_image_generation_handler(client)
        reconciled = job_repo.reconcile_expired_job(
            job_id,
            expected_run_token=expected_run_token,
            now=utc_now(),
            on_interrupted=lambda s, j: handler.reconcile_interrupted(s, j),
        )
        assert reconciled is not None and reconciled.id == job_id
    session.expire_all()


@pytest.mark.asyncio
async def test_pause_during_request_rejects_continue_without_resubmission(tmp_path, monkeypatch):
    assert_batch_busy_messages()
    session, task, pages, preset, client, service = await _setup_batch(tmp_path, monkeypatch)
    entered, release = asyncio.Event(), asyncio.Event()
    original_wait = ComfyUIBackend.wait

    async def waiting(backend, submission, **kwargs):
        entered.set()
        await release.wait()
        return await original_wait(backend, submission, **kwargs)

    monkeypatch.setattr(ComfyUIBackend, "wait", waiting)
    batch, first_job = service.submit_generate_for_script(
        **preview_generation(service, preset.id, script_id=task.id),
        script_id=task.id,
        tool_preset_id=preset.id,
        candidates_per_page=1,
    )
    cancel_token = asyncio.Event()
    runner_task = asyncio.create_task(
        run_submitted_job(
            session,
            first_job.id,
            make_image_generation_handler(client),
            cancel_token=cancel_token,
        )
    )
    other_session = Session(session.get_bind())
    other = ImageGenerationService(ComicRepository(other_session), comfy_client=client)
    try:
        await asyncio.wait_for(entered.wait(), 2)
        JobRepository(other_session).request_suspend(first_job.id)
        cancel_token.set()

        runs_before = other_session.scalars(select(GenerationRun)).all()
        assert len(runs_before) == 1
        run_id = runs_before[0].id
        before = (len(client.uploads), len(client.queued), len(runs_before))

        with pytest.raises(AppError) as caught:
            continue_batch_via_service(other, batch.id, preset.id)
        assert_already_active(caught.value)
        assert before == (
            len(client.uploads),
            len(client.queued),
            len(other_session.scalars(select(GenerationRun)).all()),
        )

        # 放行当前已提交到 ComfyUI 的页面：完成后合作暂停，不再提交第 2 页。
        release.set()
        final_job, _events = await runner_task
        assert final_job.status == JobStatus.SUSPENDED
        other_session.expire_all()
        assert other_session.get(GenerationTask, batch.id).status == GenerationTaskStatus.SUSPENDED
        assert other_session.get(GenerationRun, run_id).status == GenerationRunStatus.SUCCEEDED
        assert len(client.queued) == 1

        # 暂停完成后允许继续：仅补跑第 2 页。
        resumed_job, resumed_events = await run_continue_batch(
            other_session, other, client, batch.id, preset.id
        )
        assert resumed_job.status == JobStatus.SUCCEEDED
        page_done_ids = [
            event.data["page_id"]
            for event in resumed_events
            if event.type == "progress" and event.data.get("stage") == "page_done"
        ]
        assert page_done_ids == [pages[1].id]
        assert len(client.queued) == 2
        assert other_session.get(GenerationRun, run_id).status == GenerationRunStatus.SUCCEEDED
    finally:
        release.set()
        if not runner_task.done():
            await runner_task
        other_session.close()
        session.close()


@pytest.mark.asyncio
async def test_simultaneous_continues_claim_once_and_cancel_releases(tmp_path, monkeypatch):
    # 使用真实文件型 SQLite WAL，验证多线程并发续跑时的原子 active_key 互斥。
    from backend.tests import test_image_spec_service as spec_fixtures

    db_path = tmp_path / "concurrent_continue.db"
    engine = create_db_engine(f"sqlite:///{db_path}")
    Base.metadata.create_all(engine)
    monkeypatch.setattr(
        "backend.tests.test_reference_batch_snapshot._session",
        lambda: Session(engine),
    )
    del spec_fixtures
    session, task, _pages, preset, client, service = await _setup_batch(tmp_path, monkeypatch)
    batch, initial_job = service.submit_generate_for_script(
        **preview_generation(service, preset.id, script_id=task.id),
        script_id=task.id,
        tool_preset_id=preset.id,
    )
    cancel_token = asyncio.Event()
    cancel_token.set()
    suspended_job, _ = await run_submitted_job(
        session,
        initial_job.id,
        make_image_generation_handler(client),
        cancel_token=cancel_token,
    )
    assert suspended_job.status == JobStatus.SUSPENDED
    session.expire_all()
    assert session.get(GenerationTask, batch.id).status == GenerationTaskStatus.SUSPENDED
    assert client.queued == []

    # 并发续跑提交：仅一个拿到 active_key，其余返回 409 job.already_active。
    # 在线程启动前读取会触发延迟加载的标识，避免四个线程共享主会话上的过期 ORM 实例。
    batch_id, preset_id = batch.id, preset.id
    barrier = threading.Barrier(4)

    def _try_continue(_index: int):
        local_session = Session(engine)
        try:
            local_service = ImageGenerationService(ComicRepository(local_session), comfy_client=client)
            barrier.wait()
            _b, job = continue_batch_via_service(local_service, batch_id, preset_id)
            return job.id
        except AppError as exc:
            return exc
        finally:
            local_session.close()

    with ThreadPoolExecutor(max_workers=4) as executor:
        results = list(executor.map(_try_continue, range(4)))

    winners = [item for item in results if isinstance(item, int)]
    errors = [item for item in results if isinstance(item, AppError)]
    assert len(winners) == 1
    assert len(errors) == 3
    for err in errors:
        assert_already_active(err)
    assert client.queued == []

    # 取消排队中的续跑 Job 后释放 active_key，再次续跑可顺利完成两页。
    claimed_job_id = winners[0]
    handler = make_image_generation_handler(client)
    cancelled, immediate = JobRepository(session).request_suspend(
        claimed_job_id,
        on_queued_suspended=lambda s, j: handler.on_finish(s, j, JobStatus.SUSPENDED),
    )
    assert immediate is True
    assert cancelled.status == JobStatus.SUSPENDED
    assert JobRepository(session).get_active_job("generation_task", batch.id) is None

    resumed_job, _events = await run_continue_batch(session, service, client, batch.id, preset.id)
    assert resumed_job.status == JobStatus.SUCCEEDED
    assert len(client.queued) == 2
    session.close()
    engine.dispose()


@pytest.mark.asyncio
async def test_preflight_failure_leaves_no_active_job(tmp_path, monkeypatch):
    session, task, _pages, preset, client, service = await _setup_batch(tmp_path, monkeypatch)
    batch, initial_job = service.submit_generate_for_script(
        **preview_generation(service, preset.id, script_id=task.id),
        script_id=task.id,
        tool_preset_id=preset.id,
    )
    cancel_token = asyncio.Event()
    cancel_token.set()
    await run_submitted_job(
        session,
        initial_job.id,
        make_image_generation_handler(client),
        cancel_token=cancel_token,
    )
    original = service._get_tool_preset

    def fail(_preset_id):
        raise ValueError("preflight failure")

    monkeypatch.setattr(service, "_get_tool_preset", fail)
    with pytest.raises(ValueError, match="preflight failure"):
        continue_batch_via_service(service, batch.id, preset.id)
    assert JobRepository(session).get_active_job("generation_task", batch.id) is None
    assert client.queued == []

    monkeypatch.setattr(service, "_get_tool_preset", original)
    resumed_job, _events = await run_continue_batch(session, service, client, batch.id, preset.id)
    assert resumed_job.status == JobStatus.SUCCEEDED
    session.close()


async def interrupted_batch(tmp_path, monkeypatch, *, after_image: bool = False):
    """构造第一页外部请求已提交但在等待完成阶段因进程失联中断的批次。"""

    session, task, pages, preset, client, service = await _setup_batch(tmp_path, monkeypatch)
    entered = asyncio.Event()
    original_wait = ComfyUIBackend.wait

    async def hanging_wait(_backend, _submission, **_kwargs):
        entered.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(ComfyUIBackend, "wait", hanging_wait)
    batch, first_job = service.submit_generate_for_script(
        **preview_generation(service, preset.id, script_id=task.id),
        script_id=task.id,
        tool_preset_id=preset.id,
        candidates_per_page=1,
    )
    runner_task = asyncio.create_task(
        run_submitted_job(
            session,
            first_job.id,
            make_image_generation_handler(client),
        )
    )
    await asyncio.wait_for(entered.wait(), 2)
    runner_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await runner_task

    monkeypatch.setattr(ComfyUIBackend, "wait", original_wait)
    _reconcile_expired_job(session, first_job.id, client)

    session.expire_all()
    run = session.scalar(select(GenerationRun))
    assert run is not None
    assert run.external_request_id is not None

    if after_image:
        # 模拟产物已写入对象存储和 comic_image，但 run 尚未推进到 SUCCEEDED 时崩溃。
        history = client.get_history(run.external_request_id)
        image_info = client.extract_output_images(history, run.external_request_id)[0]
        content = client.download_view_image(
            filename=image_info["filename"],
            subfolder=image_info.get("subfolder", ""),
            folder_type=image_info.get("type", "output"),
        )
        ingested = ImageIngestService(session, get_object_store()).ingest(content)
        GenerationRepository(session).add_image(
            run_id=run.id,
            page_id=pages[0].id,
            object_id=ingested.stored_object.id,
            seed=int(run.seed or 0),
            workflow_name=preset.name,
            prompt=run.applied_spec["prompt"]["positive"],
            negative_prompt=run.applied_spec["prompt"].get("negative", ""),
            sha256=hashlib.sha256(content).hexdigest(),
            width=ingested.width,
            height=ingested.height,
            artifact_index=1,
            commit=True,
        )
        session.expire_all()
        run = session.get(GenerationRun, run.id)
        assert run is not None

    return session, pages, preset, client, service, batch.id, run


@pytest.mark.asyncio
@pytest.mark.parametrize("stale_status", [GenerationTaskStatus.RUNNING, GenerationTaskStatus.SUSPENDED])
async def test_stale_orphan_waits_for_external_completion_then_recovers_original_run(
    tmp_path, monkeypatch, stale_status
):
    session, _pages, preset, client, service, batch_id, run = await interrupted_batch(
        tmp_path, monkeypatch
    )
    assert session.get(GenerationTask, batch_id).status == GenerationTaskStatus.SUSPENDED
    assert session.get(GenerationTask, batch_id).error_code == "image_generation.runtime_interrupted"
    assert session.get(GenerationTask, batch_id).error_message is None
    assert run.status == GenerationRunStatus.RUNNING

    run.generation_task.status = stale_status
    session.commit()

    # ComfyUI 队列中仍能看到原外部请求：恢复保护必须拒绝续跑且不重发。
    monkeypatch.setattr(
        client,
        "get_queue",
        lambda: {"queue_running": [[0, run.external_request_id, {}, {}]], "queue_pending": []},
    )
    busy_job, _ = await run_continue_batch(session, service, client, batch_id, preset.id)
    assert busy_job.status == JobStatus.FAILED
    assert busy_job.error_code == "image_generation.batch_busy"
    assert len(client.queued) == 1
    assert session.get(GenerationTask, batch_id).status == GenerationTaskStatus.SUSPENDED
    assert JobRepository(session).get_active_job("generation_task", batch_id) is None

    # ComfyUI 队列清空且 history 可确认成功：续跑复用原 run 并仅补发第 2 页。
    monkeypatch.setattr(client, "get_queue", lambda: {"queue_running": [], "queue_pending": []})
    resumed_job, _ = await run_continue_batch(session, service, client, batch_id, preset.id)
    assert resumed_job.status == JobStatus.SUCCEEDED
    assert len(client.queued) == 2
    assert session.get(GenerationRun, run.id).status == GenerationRunStatus.SUCCEEDED
    assert len(session.scalars(select(GenerationRun)).all()) == 2
    assert JobRepository(session).get_active_job("generation_task", batch_id) is None
    session.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure",
    ["unreachable", "malformed_queue", "missing_history", "incomplete_history", "pending"],
)
async def test_unknown_or_pending_external_request_never_resubmits(tmp_path, monkeypatch, failure):
    session, _pages, preset, client, service, batch_id, run = await interrupted_batch(
        tmp_path, monkeypatch
    )
    if failure == "unreachable":
        def unavailable():
            raise ConnectionError("offline")

        monkeypatch.setattr(client, "get_queue", unavailable)
    elif failure == "malformed_queue":
        monkeypatch.setattr(client, "get_queue", lambda: {})
    elif failure == "missing_history":
        monkeypatch.setattr(client, "get_history", lambda _key: {})
    elif failure == "incomplete_history":
        monkeypatch.setattr(
            client,
            "get_history",
            lambda key: {key: {"status": {"completed": False, "status_str": "success"}}},
        )
    else:
        monkeypatch.setattr(
            client,
            "get_queue",
            lambda: {"queue_running": [], "queue_pending": [[1, run.external_request_id, {}, {}]]},
        )
    before = (len(client.uploads), len(client.queued))
    failed_job, _ = await run_continue_batch(session, service, client, batch_id, preset.id)
    assert failed_job.status == JobStatus.FAILED
    assert failed_job.error_code == (
        "image_generation.batch_busy"
        if failure == "pending"
        else "image_generation.batch_recovery_unavailable"
    )
    assert before == (len(client.uploads), len(client.queued))
    assert session.get(GenerationRun, run.id).status == GenerationRunStatus.RUNNING
    assert session.get(GenerationTask, batch_id).status == GenerationTaskStatus.SUSPENDED
    assert JobRepository(session).get_active_job("generation_task", batch_id) is None
    session.close()


@pytest.mark.asyncio
async def test_success_history_reuses_partial_artifact_and_frozen_address(tmp_path, monkeypatch):
    session, pages, preset, client, service, batch_id, run = await interrupted_batch(
        tmp_path, monkeypatch, after_image=True
    )
    original_image = session.scalar(select(ComicImage))
    assert original_image is not None
    original_image_id = original_image.id
    original_uploads = len(client.uploads)
    preset.comfy_base_url = "http://different-service.invalid"
    session.commit()
    calls = []
    original_history = client.get_history

    def history(key):
        calls.append((client.base_url, key))
        return original_history(key)

    monkeypatch.setattr(client, "get_history", history)
    resumed_job, _ = await run_continue_batch(session, service, client, batch_id, preset.id)
    assert resumed_job.status == JobStatus.SUCCEEDED
    assert calls[0] == ("http://mock-comfy.invalid", run.external_request_id)
    assert session.get(GenerationRun, run.id).applied_spec["renderer_config"]["comfy_base_url"] == client.base_url
    assert len(client.queued) == 2
    assert len(client.uploads) == original_uploads + 3  # 只上传第二页的原图。
    images = session.scalars(select(ComicImage).where(ComicImage.page_id == pages[0].id)).all()
    assert [image.id for image in images] == [original_image_id]
    assert images[0].generation_run_id == run.id
    session.close()


def failed_history(key: str):
    return {
        key: {
            "status": {
                "completed": False,
                "status_str": "error",
                "messages": [["execution_error", {"exception_message": "failed"}]],
            }
        }
    }


@pytest.mark.asyncio
async def test_confirmed_execution_failure_allows_retry(tmp_path, monkeypatch):
    session, _pages, preset, client, service, batch_id, run = await interrupted_batch(
        tmp_path, monkeypatch
    )
    original_history = client.get_history
    external_id = run.external_request_id
    monkeypatch.setattr(
        client,
        "get_history",
        lambda key: failed_history(key) if key == external_id else original_history(key),
    )
    resumed_job, _ = await run_continue_batch(session, service, client, batch_id, preset.id)
    assert resumed_job.status == JobStatus.SUCCEEDED
    assert len(client.queued) == 3  # 原请求确认失败后才允许补发第一页。
    assert session.get(GenerationRun, run.id).status == GenerationRunStatus.FAILED
    assert session.get(GenerationRun, run.id).error_code == "image_generation.comfyui_execution_failed"
    assert session.get(GenerationRun, run.id).error_message is None
    session.close()


@pytest.mark.asyncio
async def test_older_successful_history_is_not_overridden_by_newer_failure(tmp_path, monkeypatch):
    session, _pages, preset, client, service, batch_id, run = await interrupted_batch(
        tmp_path, monkeypatch
    )
    fields = (
        "generation_task_id",
        "batch_task_id",
        "page_id",
        "image_spec_id",
        "tool_preset_id",
        "provider",
        "prompt_type",
        "candidate_index",
        "seed",
        "seed_strategy",
        "bindings",
        "resolved_assets",
        "degradations",
        "applied_spec",
    )
    newer = GenerationRun(
        **{key: getattr(run, key) for key in fields},
        status=GenerationRunStatus.QUEUED,
        external_request_id="newer-failed",
    )
    session.add(newer)
    session.commit()
    original_history = client.get_history
    monkeypatch.setattr(
        client,
        "get_history",
        lambda key: failed_history(key) if key == "newer-failed" else original_history(key),
    )
    resumed_job, _ = await run_continue_batch(session, service, client, batch_id, preset.id)
    assert resumed_job.status == JobStatus.SUCCEEDED
    assert len(client.queued) == 2
    assert session.get(GenerationRun, run.id).status == GenerationRunStatus.SUCCEEDED
    assert session.get(GenerationRun, newer.id).status == GenerationRunStatus.FAILED
    session.close()


@pytest.mark.asyncio
async def test_provider_without_request_lookup_preserves_orphan(tmp_path, monkeypatch):
    session, _pages, preset, client, service, batch_id, run = await interrupted_batch(
        tmp_path, monkeypatch
    )
    run.provider = ImageGenerationProvider.OPENAI_IMAGES_COMPATIBLE
    session.commit()
    failed_job, _ = await run_continue_batch(session, service, client, batch_id, preset.id)
    assert failed_job.status == JobStatus.FAILED
    assert failed_job.error_code == "image_generation.batch_recovery_unsupported"
    assert len(client.queued) == 1
    assert session.get(GenerationRun, run.id).status == GenerationRunStatus.RUNNING
    session.close()


@pytest.mark.asyncio
async def test_timed_out_run_still_running_externally_is_not_retried(tmp_path, monkeypatch):
    session, _pages, preset, client, service, batch_id, run = await interrupted_batch(
        tmp_path, monkeypatch
    )
    run.status = GenerationRunStatus.FAILED
    run.error_code = "image_generation.comfyui_timeout"
    session.commit()
    monkeypatch.setattr(
        client,
        "get_queue",
        lambda: {"queue_running": [[1, run.external_request_id, {}, {}]], "queue_pending": []},
    )
    failed_job, _ = await run_continue_batch(session, service, client, batch_id, preset.id)
    assert failed_job.status == JobStatus.FAILED
    assert failed_job.error_code == "image_generation.batch_busy"
    assert len(client.queued) == 1
    session.close()


@pytest.mark.asyncio
async def test_orphan_without_recorded_external_id_is_not_guessed_safe(tmp_path, monkeypatch):
    session, _pages, preset, client, service, batch_id, run = await interrupted_batch(
        tmp_path, monkeypatch
    )
    run.status = GenerationRunStatus.PENDING
    run.external_request_id = None
    session.commit()
    failed_job, _ = await run_continue_batch(session, service, client, batch_id, preset.id)
    assert failed_job.status == JobStatus.FAILED
    assert failed_job.error_code == "image_generation.batch_recovery_unavailable"
    assert len(client.queued) == 1
    session.close()


@pytest.mark.asyncio
async def test_timeout_with_success_history_recovers_without_stale_error(tmp_path, monkeypatch):
    session, _pages, preset, client, service, batch_id, run = await interrupted_batch(
        tmp_path, monkeypatch
    )
    run.status = GenerationRunStatus.FAILED
    run.error_code = "image_generation.comfyui_timeout"
    run.error_message = "old timeout"
    run.finished_at = utc_now()
    session.commit()
    resumed_job, _ = await run_continue_batch(session, service, client, batch_id, preset.id)
    assert resumed_job.status == JobStatus.SUCCEEDED
    recovered = session.get(GenerationRun, run.id)
    assert recovered is not None
    assert recovered.status == GenerationRunStatus.SUCCEEDED
    assert recovered.error_code is recovered.error_message is None
    assert len(client.queued) == 2
    session.close()
