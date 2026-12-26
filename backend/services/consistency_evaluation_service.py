"""基于 ViStoryBench 的旁路一致性评测，不限制人工选图。"""

from __future__ import annotations

from collections import defaultdict
import asyncio
from copy import deepcopy
import hashlib
import math
from pathlib import Path
import shutil
import time
from typing import Any, Callable

from sqlalchemy.exc import IntegrityError, OperationalError

from backend.evaluation import REFERENCE_BASELINE_MODE
from backend.config import get_settings
from backend.evaluation.runtime import (
    METRIC_VERSION,
    RuntimeReadiness,
    ViStoryBenchProcessRunner,
    probe_runtime,
)
from backend.i18n.errors import AppError
from backend.jobs.context import JobCancelledError
from backend.jobs.models import BackgroundJob
from backend.jobs.repository import JobRepository
from backend.models.comic import (
    ComicImage,
    ComicPage,
    ConsistencyEvaluationConfig,
    ConsistencyEvaluationTask,
    ConsistencyEvaluationTrack,
    GenerationRun,
    ProjectCharacter,
    StoredObject,
)
from backend.models.enums import (
    ComicPageStatus,
    ConsistencyEvaluationStatus,
    ConsistencyTrackStatus,
    GenerationRunStatus,
    GenerationTaskStatus,
    ImageGenerationProvider,
    JobKind,
    JobLane,
    JobTargetType,
    VisualAssetRole,
)
from backend.repositories.comic_repository import ComicRepository
from backend.repositories.consistency_evaluation_repository import (
    ConsistencyEvaluationRepository,
    FACE_VISIBLE_IDENTITY_ASSET_ROLES,
)
from backend.repositories.generation_repository import GenerationRepository
from backend.storage.base import ObjectStorageError, ObjectStore
from backend.storage.factory import get_object_store
from backend.tools.comfyui_client import ComfyUIClient
from backend.utils.json_utils import canonical_hash


THRESHOLD_FIELDS = (
    "cids_cross_min",
    "cids_self_min",
    "csd_cross_min",
    "csd_self_min",
    "occm_min",
    "copy_paste_max",
)


class ConsistencyEvaluationService:
    """检查评测自身的输入并执行官方指标，阈值仅供参考。"""

    def __init__(
        self,
        repository: ConsistencyEvaluationRepository,
        *,
        work_dir: str | Path | None = None,
        store: ObjectStore | None = None,
        comfy_client: ComfyUIClient | None = None,
        runtime_probe: Callable[[], RuntimeReadiness] = probe_runtime,
        process_runner: ViStoryBenchProcessRunner | None = None,
    ):
        self.repository = repository
        self.session = repository.session
        self.comic_repository = ComicRepository(self.session)
        self.generation_repository = GenerationRepository(self.session)
        self.work_dir = Path(work_dir) if work_dir is not None else get_settings().resolved_work_dir
        self.store = store or get_object_store()
        self._comfy_client_override = comfy_client
        self.comfy_client = comfy_client or ComfyUIClient(
            get_settings().comfyui_base_url
        )
        self.runtime_probe = runtime_probe
        self.process_runner = process_runner or ViStoryBenchProcessRunner()

    def get_config(self) -> ConsistencyEvaluationConfig:
        return self.repository.get_config()

    def update_config(self, **values: float) -> ConsistencyEvaluationConfig:
        for field_name in THRESHOLD_FIELDS:
            if field_name not in values:
                raise AppError(
                    code="consistency.threshold_invalid",
                    debug_message=f"Missing threshold field: {field_name}",
                )
        for field_name, value in values.items():
            upper = 100.0 if field_name == "occm_min" else 1.0
            if not 0.0 <= float(value) <= upper:
                raise AppError(
                    code="consistency.threshold_invalid",
                    debug_message=f"{field_name} must be between 0 and {upper}",
                )
        return self.repository.update_config(**values)

    def runtime_readiness(self) -> dict[str, Any]:
        return self.runtime_probe().to_dict()

    def batch_readiness(
        self,
        batch_task_id: int,
        *,
        include_runtime: bool = True,
        whole_book: bool = False,
        include_previews: bool = False,
    ) -> dict[str, Any]:
        errors: list[dict[str, Any]] = []
        warnings: list[dict[str, Any]] = []
        manifest = self._build_manifest(
            batch_task_id, errors=errors, warnings=warnings,
            whole_book=whole_book, include_previews=include_previews,
        )
        runtime = self.runtime_probe().to_dict() if include_runtime else None
        if include_runtime and runtime and not runtime["ready"]:
            errors.append(
                {
                    "code": "consistency.runtime_not_ready",
                    "message": "ViStoryBench runtime, weights, or CUDA is not ready.",
                    "details": runtime,
                }
            )
        return {
            "ready": not errors and manifest is not None,
            "batch_task_id": batch_task_id,
            "metric_version": METRIC_VERSION,
            "errors": errors,
            "warnings": warnings,
            "runtime": runtime,
            "track_count": len(manifest["tracks"]) if manifest else 0,
            "incomplete_tracks": manifest.get("incomplete_tracks", [])
            if manifest
            else [],
            "source_hash": canonical_hash(manifest) if manifest else None,
            "reference_baseline": (
                manifest.get("reference_baseline") if manifest else None
            ),
            "book_pages": [
                {key: row[key] for key in ("page_id", "page_no", "image_id", "batch_task_id", "temporary")}
                for row in manifest["tracks"][0]["images"]
            ] if whole_book and manifest else [],
            "manifest": manifest,
        }

    def create_task(
        self, batch_task_id: int, *, whole_book: bool = False, include_previews: bool = False,
    ) -> ConsistencyEvaluationTask:
        readiness = self.batch_readiness(
            batch_task_id, whole_book=whole_book, include_previews=include_previews,
        )
        if not readiness["ready"]:
            first = readiness["errors"][0]
            raise AppError(
                code=first["code"],
                status_code=409,
                debug_message=first["message"],
            )
        manifest = readiness["manifest"]
        source_hash = readiness["source_hash"]
        assert manifest is not None and source_hash is not None
        self.repository.rollback()
        existing = self.repository.find_same_evaluation(
            batch_task_id=batch_task_id,
            source_hash=source_hash,
            metric_version=METRIC_VERSION,
        )
        if existing is not None:
            if existing.status in {
                ConsistencyEvaluationStatus.FAILED,
                ConsistencyEvaluationStatus.SUSPENDED,
            }:
                task_id = existing.id
                self.repository.rollback()
                return self.repository.reset_failed_task(task_id)
            return existing
        self.repository.rollback()
        return self.repository.create_task(
            batch_task_id=batch_task_id,
            script_id=int(manifest["script_id"]),
            source_hash=source_hash,
            thresholds=manifest["thresholds"],
            manifest=manifest,
            metric_version=METRIC_VERSION,
        )

    def submit_task(
        self,
        batch_task_id: int,
        *,
        whole_book: bool = False,
        include_previews: bool = False,
        expected_source_hash: str | None = None,
    ) -> tuple[ConsistencyEvaluationTask, BackgroundJob | None, bool]:
        """单事务校验、创建/重置评测任务并提交后台 Job；已有活跃任务返回 409，已成功快照幂等返回。"""

        readiness = self.batch_readiness(
            batch_task_id, whole_book=whole_book, include_previews=include_previews,
        )
        if whole_book and (not expected_source_hash or expected_source_hash != readiness["source_hash"]):
            raise AppError("consistency.result_stale", status_code=409)
        if not readiness["ready"]:
            first = readiness["errors"][0]
            raise AppError(
                code=first["code"],
                status_code=409,
                debug_message=first["message"],
            )
        manifest = readiness["manifest"]
        source_hash = readiness["source_hash"]
        assert manifest is not None and source_hash is not None
        project_id = int(manifest["project_id"])
        script_id = int(manifest["script_id"])
        thresholds = manifest["thresholds"]
        job_repo = JobRepository(self.session)

        # 结束 batch_readiness 留下的只读快照，避免 SQLite WAL 读转写升级触发 SQLITE_BUSY_SNAPSHOT。
        self.repository.rollback()

        for attempt in range(5):
            try:
                existing = self.repository.find_same_evaluation(
                    batch_task_id=batch_task_id,
                    source_hash=source_hash,
                    metric_version=METRIC_VERSION,
                )
                if existing is None:
                    # 释放 find_same_evaluation 留下的只读快照，确保以干净写事务尝试插入任务。
                    self.repository.rollback()
                    task, created = self.repository.create_task_or_existing(
                        batch_task_id=batch_task_id,
                        script_id=script_id,
                        source_hash=source_hash,
                        thresholds=thresholds,
                        manifest=manifest,
                        metric_version=METRIC_VERSION,
                        commit=False,
                    )
                    if created:
                        task_id = task.id
                        job = job_repo.create_job(
                            kind=JobKind.CONSISTENCY_EVALUATION,
                            lane=JobLane.EVAL,
                            project_id=project_id,
                            target_type=JobTargetType.CONSISTENCY_EVALUATION_TASK.value,
                            target_id=task_id,
                            params={"task_id": task_id},
                            commit=False,
                        )
                        job_id = job.id
                        self.repository.commit()
                        return self.get_task(task_id), job_repo.get_job(job_id), True
                    existing = task

                # 统一已有任务路径（包含首次查到与并发唯一冲突回收）：
                # 先释放外层只读/冲突事务，再按最新状态幂等返回或以写优先事务抢占 active_key。
                task_id = existing.id
                if existing.status == ConsistencyEvaluationStatus.SUCCEEDED:
                    self.repository.rollback()
                    settled = self.get_task(task_id)
                    latest_job = job_repo.get_latest_job_for_target(
                        JobTargetType.CONSISTENCY_EVALUATION_TASK.value,
                        task_id,
                    )
                    return settled, latest_job, False
                # 先释放只读快照/冲突事务，再以 INSERT background_job 开写事务抢占 active_key，
                # 防止并发提交触发 SQLITE_BUSY_SNAPSHOT 并确保冲突严格返回 409。
                self.repository.rollback()
                job = job_repo.create_job(
                    kind=JobKind.CONSISTENCY_EVALUATION,
                    lane=JobLane.EVAL,
                    project_id=project_id,
                    target_type=JobTargetType.CONSISTENCY_EVALUATION_TASK.value,
                    target_id=task_id,
                    params={"task_id": task_id},
                    commit=False,
                )
                latest = self.repository.get_task(task_id)
                if latest is None:
                    self.repository.rollback()
                    continue
                if latest.status == ConsistencyEvaluationStatus.SUCCEEDED:
                    self.repository.rollback()
                    settled = self.get_task(task_id)
                    latest_job = job_repo.get_latest_job_for_target(
                        JobTargetType.CONSISTENCY_EVALUATION_TASK.value,
                        task_id,
                    )
                    return settled, latest_job, False
                if latest.status in {
                    ConsistencyEvaluationStatus.FAILED,
                    ConsistencyEvaluationStatus.SUSPENDED,
                }:
                    self.repository.reset_failed_task(task_id, commit=False)
                job_id = job.id
                self.repository.commit()
                return self.get_task(task_id), job_repo.get_job(job_id), True
            except AppError:
                self.repository.rollback()
                raise
            except IntegrityError:
                # 并发插入命中唯一键且外层事务处于旧快照时，整事务回滚后在新快照上重试收敛到 409/幂等。
                self.repository.rollback()
                if attempt == 4:
                    raise
            except OperationalError:
                self.repository.rollback()
                if attempt == 4:
                    raise
                time.sleep(0.01 * (attempt + 1))
            except Exception:
                self.repository.rollback()
                raise
        raise RuntimeError(
            f"Failed to submit consistency evaluation for batch {batch_task_id}"
        )

    def get_task(self, task_id: int) -> ConsistencyEvaluationTask:
        task = self.repository.get_task(task_id)
        if task is None:
            raise AppError(
                code="consistency.task_not_found",
                status_code=404,
                debug_message=f"ConsistencyEvaluationTask not found: {task_id}",
            )
        return task

    def load_execution_snapshot(self, task_id: int) -> dict[str, Any]:
        """在短会话内提取评测执行所需的不可变快照，禁止跨协程传递 ORM 对象。"""

        task = self.get_task(task_id)
        manifest = deepcopy(task.manifest or {})
        comfy_client = self._comfy_client_for_batch(task.batch_task_id)
        return {
            "task_id": task.id,
            "batch_task_id": task.batch_task_id,
            "already_succeeded": task.status == ConsistencyEvaluationStatus.SUCCEEDED,
            "metric_version": task.metric_version,
            "thresholds": dict(task.thresholds or {}),
            "manifest": manifest,
            "object_keys": self._manifest_object_keys(manifest),
            "track_count": len(task.tracks),
            "comfy_base_url": getattr(comfy_client, "base_url", None),
        }

    def apply_worker_result(
        self,
        task_id: int,
        *,
        manifest: dict[str, Any],
        thresholds: dict[str, float],
        result: dict[str, Any],
        comfy_result: dict[str, Any],
        commit: bool = True,
    ) -> dict[str, Any]:
        """校验子进程指标版本、单事务判定全部轨道并持久化完成进度快照。"""

        task = self.get_task(task_id)
        if result.get("metric_version") != task.metric_version:
            raise RuntimeError(
                "ViStoryBench worker metric version does not match task snapshot"
            )
        result_by_candidate = {
            int(item["candidate_index"]): item for item in result["tracks"]
        }
        total = len(task.tracks)
        for track in task.tracks:
            raw = result_by_candidate.get(track.candidate_index)
            if raw is None:
                self.repository.update_track(
                    track_id=track.id,
                    status=ConsistencyTrackStatus.ERROR,
                    error_code="consistency.worker_result_missing",
                    error_message=None,
                    commit=False,
                )
            else:
                track_status, checks = self._gate_track(raw, thresholds)
                details = dict(raw.get("details") or {})
                # 基准溯源以数据库中的不可变任务快照为准，不信任 worker 回传路径。
                details["reference_baseline"] = manifest.get("reference_baseline", {})
                details["applicability"] = raw.get("applicability") or {}
                details["checks"] = checks
                self.repository.update_track(
                    track_id=track.id,
                    status=track_status,
                    metrics=raw.get("metrics") or {},
                    details=details,
                    commit=False,
                )
        final_progress = {
            "phase": "complete",
            "completed": total,
            "total": total,
            "comfyui": comfy_result,
        }
        self.repository.update_task(
            task_id=task.id,
            progress=final_progress,
            commit=commit,
        )
        return final_progress

    def sync_task_status_from_job(
        self,
        task_id: int,
        *,
        status: ConsistencyEvaluationStatus,
        progress: dict[str, Any] | None = None,
        error_code: str | None = None,
        commit: bool = True,
    ) -> None:
        """由 JobHandler 生命周期钩子同步业务任务状态，只持久化错误码。"""

        task = self.repository.get_task(task_id)
        if task is None:
            return
        self.repository.update_task(
            task_id=task.id,
            status=status,
            progress=progress,
            error_code=error_code,
            error_message=None,
            clear_error=(error_code is None),
            commit=commit,
        )

    @staticmethod
    async def wait_and_release_comfyui_async(
        *,
        comfy_client: ComfyUIClient,
        cancel_token: asyncio.Event | None = None,
        on_waiting: Callable[[], Any] | None = None,
    ) -> dict[str, Any]:
        """异步等待 ComfyUI 队列空闲再释放显存，期间响应 cancel_token，绝不中断正在进行的出图。"""

        timeout_seconds = get_settings().consistency_comfyui_wait_timeout
        started = time.monotonic()
        reachable = False
        while True:
            if cancel_token is not None and cancel_token.is_set():
                raise JobCancelledError("Consistency evaluation cancelled while waiting for ComfyUI")
            try:
                queue = await asyncio.to_thread(comfy_client.get_queue)
                reachable = True
            except Exception as exc:  # noqa: BLE001 - 未运行 ComfyUI 时可依赖 CUDA readiness 继续
                return {"reachable": False, "released": False, "detail": str(exc)[:500]}
            if comfy_client.queue_is_idle(queue):
                break
            if time.monotonic() - started >= timeout_seconds:
                raise AppError(
                    code="consistency.comfyui_busy_timeout",
                    status_code=409,
                    debug_message="Timed out waiting for the ComfyUI queue to become idle.",
                )
            if on_waiting is not None:
                maybe_awaitable = on_waiting()
                if asyncio.iscoroutine(maybe_awaitable):
                    await maybe_awaitable
            if cancel_token is not None:
                try:
                    await asyncio.wait_for(cancel_token.wait(), timeout=2.0)
                    raise JobCancelledError("Consistency evaluation cancelled while waiting for ComfyUI")
                except asyncio.TimeoutError:
                    pass
            else:
                await asyncio.sleep(2.0)
        await asyncio.to_thread(comfy_client.free_memory, unload_models=True)
        return {"reachable": reachable, "released": True}

    def run_task(self, task_id: int) -> ConsistencyEvaluationTask:
        """单会话同步执行入口（供离线单测复用）；生产流程由 ConsistencyEvaluationHandler 编排。"""

        task = self.get_task(task_id)
        if task.status == ConsistencyEvaluationStatus.SUCCEEDED:
            return task
        try:
            self.repository.update_task(
                task_id=task.id,
                status=ConsistencyEvaluationStatus.WAITING_RESOURCE,
                progress={"phase": "waiting_comfyui", "completed": 0},
            )
            comfy_result = self._wait_and_release_comfyui(
                task.id,
                batch_task_id=task.batch_task_id,
            )
            self.repository.update_task(
                task_id=task.id,
                status=ConsistencyEvaluationStatus.RUNNING,
                progress={
                    "phase": "vistorybench",
                    "completed": 0,
                    "comfyui": comfy_result,
                },
            )
            task = self.get_task(task.id)
            manifest = deepcopy(task.manifest or {})
            attempt = int(time.time() * 1000)
            work_dir = (
                self.work_dir
                / "consistency_evaluations"
                / f"task-{task.id}"
                / f"attempt-{attempt}"
            )
            keys = self._manifest_object_keys(manifest)
            with self.store.materialize(keys) as materialized:
                runtime_manifest = self._bind_materialized_paths(manifest, materialized)
                result = self.process_runner.run(manifest=runtime_manifest, work_dir=work_dir)
            final_progress = self.apply_worker_result(
                task.id,
                manifest=manifest,
                thresholds=dict(task.thresholds or {}),
                result=result,
                comfy_result=comfy_result,
            )
            # 评测成功后清理中间数据集目录；失败时保留目录便于排障。
            shutil.rmtree(work_dir, ignore_errors=True)
            return self.repository.update_task(
                task_id=task.id,
                status=ConsistencyEvaluationStatus.SUCCEEDED,
                progress=final_progress,
            )
        except Exception as exc:  # noqa: BLE001 - 必须持久化外部评估失败
            code = (
                exc.code
                if isinstance(exc, AppError)
                else "consistency.evaluation_failed"
            )
            return self.repository.update_task(
                task_id=task.id,
                status=ConsistencyEvaluationStatus.FAILED,
                progress={"phase": "failed"},
                error_code=code,
                error_message=None,
            )

    def adopt_track(self, track_id: int) -> ConsistencyEvaluationTrack:
        track = self.repository.get_track(track_id)
        if track is None:
            raise AppError(
                code="consistency.track_not_found",
                status_code=404,
                debug_message=f"ConsistencyEvaluationTrack not found: {track_id}",
            )
        if (
            track.status not in {ConsistencyTrackStatus.PASSED, ConsistencyTrackStatus.FAILED}
            or track.task.status != ConsistencyEvaluationStatus.SUCCEEDED
        ):
            raise AppError(
                code="consistency.track_not_ready",
                status_code=409,
                debug_message=f"Consistency track has not been evaluated: {track_id}",
            )
        manifest = track.task.manifest
        current = self.batch_readiness(
            track.task.batch_task_id, include_runtime=False,
            whole_book=manifest["whole_book"],
            include_previews=manifest["include_previews"],
        )
        if not current["ready"] or current["source_hash"] != track.task.source_hash:
            raise AppError(
                code="consistency.result_stale",
                status_code=409,
                debug_message=f"Consistency result is stale: {track_id}",
            )
        return self.repository.adopt_track(track_id)

    def _book_tracks(
        self, script_id: int, pages: list[ComicPage], *, include_previews: bool,
        errors: list[dict[str, Any]],
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """沿用批次作为历史入口，从本剧本各批次逐页取图。预览补位不得改写终稿。"""
        runs = self.repository.book_run_batches(script_id)
        images: list[dict[str, Any]] = []
        missing: list[int] = []
        for page in pages:
            final_id = (
                page.selected_image_id if page.status == ComicPageStatus.IMAGE_SELECTED else None
            )
            candidates = [
                image for image in page.images
                if (image.generation_run_id, page.id) in runs
            ]
            chosen = next((item for item in candidates if item.id == final_id), None)
            if final_id is None and include_previews:
                chosen = max(candidates, key=lambda item: (item.created_at, item.id), default=None)
            if chosen is None or chosen.generation_run_id is None:
                missing.append(page.page_no)
                continue
            verified = self._validate_stored_image(
                chosen.stored_object, expected_sha=chosen.sha256,
                issue_prefix="generated", identifier=chosen.id, errors=errors,
            )
            if verified is None:
                missing.append(page.page_no)
                continue
            object_key, actual_sha = verified
            images.append({
                "page_id": page.id,
                "page_no": page.page_no,
                "image_id": chosen.id,
                "generation_run_id": chosen.generation_run_id,
                "batch_task_id": runs[(chosen.generation_run_id, page.id)],
                "temporary": final_id is None,
                "object_id": chosen.object_id,
                "object_key": object_key,
                "sha256": actual_sha,
            })
        if missing or not images:
            return [], [{"candidate_index": 1, "missing_pages": missing}]
        return [{"candidate_index": 1, "images": images}], []

    def _build_manifest(
        self,
        batch_task_id: int,
        *,
        errors: list[dict[str, Any]],
        warnings: list[dict[str, Any]],
        whole_book: bool = False,
        include_previews: bool = False,
    ) -> dict[str, Any] | None:
        batch = self.comic_repository.get_generation_batch(batch_task_id)
        if batch is None:
            errors.append(
                self._issue(
                    "consistency.batch_not_found", "Generation batch not found."
                )
            )
            return None
        if batch.script_id is None:
            errors.append(
                self._issue(
                    "consistency.script_task_not_found",
                    "Batch has no script identity.",
                )
            )
            return None
        if not whole_book and batch.status != GenerationTaskStatus.SUCCEEDED:
            errors.append(
                self._issue(
                    "consistency.batch_not_complete",
                    "Generation batch is not complete.",
                )
            )
        script = self.comic_repository.get_script(batch.script_id)
        if script is None:
            errors.append(
                self._issue(
                    "consistency.script_task_not_found", "Script not found."
                )
            )
            return None
        pages = self.comic_repository.list_script_pages(script.id)
        expected_page_nos = set(range(1, script.total_pages + 1))
        actual_page_nos = {page.page_no for page in pages}
        if actual_page_nos != expected_page_nos:
            errors.append(
                self._issue(
                    "consistency.script_pages_incomplete",
                    "Script does not contain the complete page range.",
                    missing_pages=sorted(expected_page_nos - actual_page_nos),
                )
            )
        if whole_book:
            tracks, incomplete_tracks = self._book_tracks(
                script.id, pages, include_previews=include_previews, errors=errors,
            )
        else:
            runs = [
                run
                for run in self.generation_repository.list_batch_runs(batch.id)
                if run.status == GenerationRunStatus.SUCCEEDED
            ]
            latest_runs: dict[tuple[int, int], GenerationRun] = {}
            for run in runs:
                latest_runs[(run.candidate_index, run.page_id)] = run
            tracks: list[dict[str, Any]] = []
            incomplete_tracks: list[dict[str, Any]] = []
            for candidate_index in range(1, batch.candidate_count + 1):
                images: list[dict[str, Any]] = []
                missing_pages: list[int] = []
                for page in pages:
                    run = latest_runs.get((candidate_index, page.id))
                    image = self._primary_image(run) if run else None
                    if image is None:
                        missing_pages.append(page.page_no)
                        continue
                    verified = self._validate_stored_image(
                        image.stored_object,
                        expected_sha=image.sha256,
                        issue_prefix="generated",
                        identifier=image.id,
                        errors=errors,
                    )
                    if verified is None:
                        missing_pages.append(page.page_no)
                        continue
                    object_key, actual_sha = verified
                    images.append(
                        {
                            "page_id": page.id,
                            "page_no": page.page_no,
                            "image_id": image.id,
                            "generation_run_id": run.id,
                            "object_id": image.object_id,
                            "object_key": object_key,
                            "sha256": actual_sha,
                        }
                    )
                if missing_pages:
                    incomplete_tracks.append(
                        {"candidate_index": candidate_index, "missing_pages": missing_pages}
                    )
                else:
                    tracks.append({"candidate_index": candidate_index, "images": images})
        if not tracks:
            errors.append(
                self._issue(
                    "consistency.no_complete_track",
                    "No candidate track covers every script page.",
                    incomplete_tracks=incomplete_tracks,
                )
            )

        character_by_id: dict[int, ProjectCharacter] = {}
        page_character_ids: dict[int, list[int]] = defaultdict(list)
        for page in pages:
            for section_char in page.visual_characters:
                project_character = section_char.character
                if project_character is None:
                    errors.append(
                        self._issue(
                            "consistency.character_binding_missing",
                            "Page character cannot be traced to a project character.",
                            page_no=page.page_no,
                            section_character_id=section_char.id,
                        )
                    )
                    continue
                character_by_id[project_character.id] = project_character
                if project_character.id not in page_character_ids[page.id]:
                    page_character_ids[page.id].append(project_character.id)
        if not character_by_id:
            errors.append(
                self._issue(
                    "consistency.characters_missing",
                    "The script has no structured character bindings.",
                )
            )
        assets = self.repository.list_approved_identity_assets(
            project_id=script.project_id,
            character_ids=set(character_by_id),
        )
        assets_by_character: dict[int, list[Any]] = defaultdict(list)
        for asset in assets:
            if asset.character_id is not None and asset.role in FACE_VISIBLE_IDENTITY_ASSET_ROLES:
                assets_by_character[asset.character_id].append(asset)
        role_priority = {
            VisualAssetRole.IDENTITY_FACE: 0,
            VisualAssetRole.IDENTITY_FULL_BODY: 1,
            VisualAssetRole.IDENTITY_SIDE: 2,
        }
        for char_assets in assets_by_character.values():
            # 固定将正面 identity_face 排在 01.jpg 首位，避免侧脸或旧版本全身图误充当镜像基准放大 Copy-paste 偏置。
            char_assets.sort(
                key=lambda item: (
                    role_priority.get(item.role, 99),
                    -int(item.version or 1),
                    -int(item.id or 0),
                )
            )
        characters: list[dict[str, Any]] = []
        baseline_characters: list[dict[str, Any]] = []
        character_key_by_id: dict[int, str] = {}
        for character_id, character in sorted(character_by_id.items()):
            references: list[dict[str, Any]] = []
            for asset in assets_by_character.get(character_id, []):
                verified = self._validate_stored_image(
                    asset.stored_object,
                    expected_sha=asset.sha256,
                    issue_prefix="reference",
                    identifier=asset.id,
                    errors=errors,
                )
                if verified is not None:
                    object_key, actual_sha = verified
                    references.append(
                        {
                            "asset_id": asset.id,
                            "object_id": asset.object_id,
                            "object_key": object_key,
                            "sha256": actual_sha,
                            "role": asset.role.value,
                            "version": asset.version,
                        }
                    )
            if not references:
                errors.append(
                    self._issue(
                        "consistency.reference_missing",
                        "An on-stage character has no approved local face-visible identity reference.",
                        character_id=character.id,
                        character_name=character.name,
                    )
                )
            key = f"char_{character.id}"
            character_key_by_id[character.id] = key
            characters.append(
                {
                    "id": character.id,
                    "key": key,
                    "name": character.name or character.character_key,
                    "visual_type": character.visual_type.value,
                    "vistorybench_tag": self._vistorybench_tag(
                        character.visual_type.value
                    ),
                    "prompt": character.appearance,
                    "references": references,
                }
            )
            baseline_characters.append(
                {
                    "character_id": character.id,
                    "character_key": key,
                    "character_name": character.name or character.character_key,
                    "reference_count": len(references),
                    "references": [
                        {
                            "asset_id": reference["asset_id"],
                            "role": reference["role"],
                            "version": reference["version"],
                            "sha256": reference["sha256"],
                        }
                        for reference in references
                    ],
                }
            )
        page_payloads = [
            {
                "page_id": page.id,
                "page_no": page.page_no,
                "summary": page.visual_description or "",
                "scene": (
                    (page.bound_scene.environment_details if page.bound_scene else None)
                    or (page.planned_scene.environment_details if page.planned_scene else None)
                    or ""
                ),
                "composition": page.composition or "",
                "description": "\n".join(
                    value
                    for value in (page.visual_description, page.temporary_state, page.dialogue)
                    if value
                ),
                "character_keys": [
                    character_key_by_id[character_id]
                    for character_id in page_character_ids.get(page.id, [])
                    if character_id in character_key_by_id
                ],
            }
            for page in pages
        ]
        project_id = script.project_id
        script_id = script.id
        resolved_batch_id = batch.id
        config = self.repository.get_config()
        thresholds = {
            field: float(getattr(config, field)) for field in THRESHOLD_FIELDS
        }
        if errors:
            return None
        reference_baseline = {
            "mode": REFERENCE_BASELINE_MODE,
            "reference_count": sum(
                item["reference_count"] for item in baseline_characters
            ),
            "characters": baseline_characters,
        }
        return {
            "schema_version": 3,
            "whole_book": whole_book,
            "include_previews": whole_book and include_previews,
            "metric_version": METRIC_VERSION,
            "project_id": project_id,
            "script_id": script_id,
            "batch_task_id": resolved_batch_id,
            "thresholds": thresholds,
            # 即使又换回同一张图，也应保留评测期间发生的人工修改。
            "selection_snapshot": {
                str(page.id): {
                    "selected_image_id": page.selected_image_id,
                    "status": page.status.value,
                    "updated_at": page.updated_at.isoformat(),
                    "selection_revision": page.selection_revision,
                }
                for page in pages
            },
            "pages": page_payloads,
            "characters": characters,
            "reference_baseline": reference_baseline,
            "tracks": tracks,
            "incomplete_tracks": incomplete_tracks,
        }

    def _comfy_client_for_batch(self, batch_task_id: int) -> ComfyUIClient:
        """优先释放该批次实际使用的 ComfyUI；测试注入始终保持最高优先级。"""

        if self._comfy_client_override is not None:
            return self._comfy_client_override
        batch = self.comic_repository.get_generation_batch(batch_task_id)
        if batch is not None and batch.tool_preset_id is not None:
            preset = self.comic_repository.get_image_generation_tool_preset(
                batch.tool_preset_id
            )
            if (
                preset is not None
                and preset.provider == ImageGenerationProvider.COMFYUI
                and (preset.comfy_base_url or "").strip()
            ):
                return ComfyUIClient(preset.comfy_base_url or "")
        return self.comfy_client

    def _wait_and_release_comfyui(
        self,
        task_id: int,
        *,
        batch_task_id: int,
    ) -> dict[str, Any]:
        timeout_seconds = get_settings().consistency_comfyui_wait_timeout
        started = time.monotonic()
        reachable = False
        comfy_client = self._comfy_client_for_batch(batch_task_id)
        while True:
            try:
                queue = comfy_client.get_queue()
                reachable = True
            except Exception as exc:  # noqa: BLE001 - 未运行 ComfyUI 时可依赖 CUDA readiness 继续
                return {"reachable": False, "released": False, "detail": str(exc)[:500]}
            if comfy_client.queue_is_idle(queue):
                break
            if time.monotonic() - started >= timeout_seconds:
                raise AppError(
                    code="consistency.comfyui_busy_timeout",
                    status_code=409,
                    debug_message="Timed out waiting for the ComfyUI queue to become idle.",
                )
            self.repository.update_task(
                task_id=task_id,
                progress={"phase": "waiting_comfyui", "completed": 0},
            )
            time.sleep(2)
        comfy_client.free_memory(unload_models=True)
        return {"reachable": reachable, "released": True}

    @staticmethod
    def _gate_track(
        raw: dict[str, Any],
        thresholds: dict[str, float],
    ) -> tuple[ConsistencyTrackStatus, dict[str, Any]]:
        metrics = raw.get("metrics") or {}
        applicability = raw.get("applicability") or {}
        rules = {
            "cids_cross": ("min", thresholds["cids_cross_min"]),
            "cids_self": ("min", thresholds["cids_self_min"]),
            "csd_cross": ("min", thresholds["csd_cross_min"]),
            "csd_self": ("min", thresholds["csd_self_min"]),
            "occm": ("min", thresholds["occm_min"]),
            "copy_paste": ("max", thresholds["copy_paste_max"]),
        }
        checks: dict[str, Any] = {}
        invalid = False
        passed = True
        for metric, (operator, threshold) in rules.items():
            applicable = applicability.get(metric, True) is not False
            value = metrics.get(metric)
            if not applicable:
                checks[metric] = {
                    "applicable": False,
                    "passed": True,
                    "value": None,
                    "operator": operator,
                    "threshold": threshold,
                }
                continue
            if not isinstance(value, (int, float)) or not math.isfinite(float(value)):
                invalid = True
                metric_passed = False
            else:
                metric_passed = (
                    float(value) >= threshold
                    if operator == "min"
                    else float(value) <= threshold
                )
            passed = passed and metric_passed
            checks[metric] = {
                "applicable": True,
                "passed": metric_passed,
                "value": value,
                "operator": operator,
                "threshold": threshold,
            }
        if invalid:
            return ConsistencyTrackStatus.ERROR, checks
        return (
            ConsistencyTrackStatus.PASSED if passed else ConsistencyTrackStatus.FAILED,
            checks,
        )

    @staticmethod
    def _primary_image(run: GenerationRun | None) -> ComicImage | None:
        if run is None:
            return None
        return next(
            (
                image
                for image in sorted(run.images, key=lambda item: item.id)
                if image.artifact_index == 1
            ),
            None,
        )

    @staticmethod
    def _manifest_object_keys(manifest: dict[str, Any]) -> list[str]:
        keys: list[str] = []
        for track in manifest.get("tracks", []):
            for item in track.get("images", []):
                if item.get("object_key"):
                    keys.append(str(item["object_key"]))
        for character in manifest.get("characters", []):
            for ref in character.get("references", []):
                if ref.get("object_key"):
                    keys.append(str(ref["object_key"]))
        return list(dict.fromkeys(keys))

    @staticmethod
    def _bind_materialized_paths(
        manifest: dict[str, Any],
        materialized: dict[str, Path],
    ) -> dict[str, Any]:
        """仅在子进程执行期注入物化路径，数据库快照仍保持与本地路径无关。"""

        runtime_manifest = deepcopy(manifest)
        for track in runtime_manifest.get("tracks", []):
            for item in track.get("images", []):
                key = item.get("object_key")
                if key:
                    item["path"] = str(materialized[str(key)])
        for character in runtime_manifest.get("characters", []):
            for ref in character.get("references", []):
                key = ref.get("object_key")
                if key:
                    ref["path"] = str(materialized[str(key)])
        return runtime_manifest

    def _validate_stored_image(
        self,
        stored_object: StoredObject | None,
        *,
        expected_sha: str | None,
        issue_prefix: str,
        identifier: int,
        errors: list[dict[str, Any]],
    ) -> tuple[str, str] | None:
        if stored_object is None or not stored_object.key:
            errors.append(
                self._issue(
                    f"consistency.{issue_prefix}_file_missing",
                    "A required stored image object is missing.",
                    id=identifier,
                )
            )
            return None
        try:
            content = self.store.read_bytes(stored_object.key)
        except (ObjectStorageError, OSError):
            errors.append(
                self._issue(
                    f"consistency.{issue_prefix}_file_missing",
                    "A required stored image object does not exist.",
                    id=identifier,
                    object_id=stored_object.id,
                )
            )
            return None
        actual_sha = hashlib.sha256(content).hexdigest()
        if expected_sha and actual_sha.lower() != expected_sha.lower():
            errors.append(
                self._issue(
                    f"consistency.{issue_prefix}_hash_mismatch",
                    "A required image changed after it was registered.",
                    id=identifier,
                )
            )
            return None
        return stored_object.key, actual_sha

    @staticmethod
    def _vistorybench_tag(visual_type: str) -> str:
        return {
            "realistic_human": "realistic_human",
            "stylized_human": "unrealistic_human",
            "non_human": "non_human",
        }[visual_type]

    @staticmethod
    def _issue(code: str, message: str, **details: Any) -> dict[str, Any]:
        return {"code": code, "message": message, "details": details}
