"""一致性评估配置、任务、轨道结果和一键采用的数据访问层。"""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime
import time
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session, selectinload

from backend.i18n.errors import AppError
from backend.models.comic import (
    ComicImage,
    ComicPage,
    ConsistencyEvaluationConfig,
    ConsistencyEvaluationTask,
    ConsistencyEvaluationTrack,
    GenerationRun,
    GenerationTask,
    VisualAsset,
    VersionPage,
)
from backend.models.enums import (
    ApprovalStatus,
    ComicPageStatus,
    ConsistencyEvaluationStatus,
    ConsistencyTrackStatus,
    GenerationRunStatus,
    VisualAssetRole,
    VisualEntityType,
)
from backend.models.time import utc_now


FACE_VISIBLE_IDENTITY_ASSET_ROLES = (
    VisualAssetRole.IDENTITY_FACE,
    VisualAssetRole.IDENTITY_FULL_BODY,
    VisualAssetRole.IDENTITY_SIDE,
)
IDENTITY_ASSET_ROLES = FACE_VISIBLE_IDENTITY_ASSET_ROLES


class ConsistencyEvaluationRepository:
    """只负责一致性评估相关数据库读写，不调用模型或 ComfyUI。"""

    def __init__(self, session: Session):
        self.session = session

    def get_config(self) -> ConsistencyEvaluationConfig:
        config = self.session.get(ConsistencyEvaluationConfig, 1)
        if config is not None:
            return config
        if not self.session.new and not self.session.dirty and not self.session.deleted:
            self.session.rollback()
        for attempt in range(5):
            try:
                config = ConsistencyEvaluationConfig(id=1)
                self.session.add(config)
                self.session.commit()
                self.session.refresh(config)
                return config
            except (IntegrityError, OperationalError):
                self.session.rollback()
                config = self.session.get(ConsistencyEvaluationConfig, 1)
                if config is not None:
                    return config
                if attempt == 4:
                    raise
                self.session.rollback()
                time.sleep(0.01 * (attempt + 1))
        raise RuntimeError("Failed to initialize ConsistencyEvaluationConfig")

    def update_config(self, **values: float) -> ConsistencyEvaluationConfig:
        normalized = {field_name: float(value) for field_name, value in values.items()}
        if not normalized:
            return self.get_config()
        for attempt in range(5):
            try:
                self.get_config()
                self.session.rollback()
                result = self.session.execute(
                    update(ConsistencyEvaluationConfig)
                    .where(ConsistencyEvaluationConfig.id == 1)
                    .values(**normalized)
                )
                if int(result.rowcount or 0) != 1:
                    self.session.rollback()
                    continue
                self.session.commit()
                return self.get_config()
            except (IntegrityError, OperationalError):
                self.session.rollback()
                if attempt == 4:
                    raise
                time.sleep(0.01 * (attempt + 1))
        raise RuntimeError("Failed to update ConsistencyEvaluationConfig")

    def list_approved_identity_assets(
        self,
        *,
        project_id: int,
        character_ids: set[int],
    ) -> list[VisualAsset]:
        if not character_ids:
            return []
        statement = (
            select(VisualAsset)
            .where(
                VisualAsset.project_id == project_id,
                VisualAsset.entity_type == VisualEntityType.CHARACTER,
                VisualAsset.character_id.in_(character_ids),
                VisualAsset.role.in_(IDENTITY_ASSET_ROLES),
                VisualAsset.status == ApprovalStatus.APPROVED,
            )
            .options(selectinload(VisualAsset.stored_object))
            .order_by(VisualAsset.character_id, VisualAsset.version, VisualAsset.id)
        )
        return list(self.session.scalars(statement))

    def find_same_evaluation(
        self,
        *,
        batch_task_id: int,
        source_hash: str,
        metric_version: str,
    ) -> ConsistencyEvaluationTask | None:
        statement = (
            select(ConsistencyEvaluationTask)
            .where(
                ConsistencyEvaluationTask.batch_task_id == batch_task_id,
                ConsistencyEvaluationTask.source_hash == source_hash,
                ConsistencyEvaluationTask.metric_version == metric_version,
            )
            .options(selectinload(ConsistencyEvaluationTask.tracks))
            .order_by(ConsistencyEvaluationTask.id.desc())
            .limit(1)
        )
        return self.session.scalar(statement)

    def create_task_or_existing(
        self,
        *,
        batch_task_id: int,
        script_id: int,
        source_hash: str,
        thresholds: dict[str, float],
        manifest: dict[str, Any],
        metric_version: str,
        commit: bool = True,
    ) -> tuple[ConsistencyEvaluationTask, bool]:
        max_attempts = 5 if commit else 1
        for attempt in range(max_attempts):
            task = ConsistencyEvaluationTask(
                batch_task_id=batch_task_id,
                script_id=script_id,
                status=ConsistencyEvaluationStatus.PENDING,
                source_hash=source_hash,
                thresholds=deepcopy(thresholds),
                manifest=deepcopy(manifest),
                metric_version=metric_version,
                progress={"phase": "pending", "completed": 0},
            )
            try:
                with self.session.begin_nested():
                    self.session.add(task)
                    self.session.flush()
                    for track in manifest["tracks"]:
                        self.session.add(
                            ConsistencyEvaluationTrack(
                                evaluation_task_id=task.id,
                                candidate_index=int(track["candidate_index"]),
                                status=ConsistencyTrackStatus.PENDING,
                                image_ids={
                                    str(image["page_id"]): image["image_id"]
                                    for image in track["images"]
                                },
                            )
                        )
                    self.session.flush()
                task_id = task.id
                if commit:
                    self.session.commit()
                return self.get_task(task_id), True  # type: ignore[return-value]
            except IntegrityError:
                if commit:
                    self.session.rollback()
                existing = self.find_same_evaluation(
                    batch_task_id=batch_task_id,
                    source_hash=source_hash,
                    metric_version=metric_version,
                )
                if existing is not None:
                    return existing, False
                raise
            except OperationalError:
                if not commit:
                    raise
                self.session.rollback()
                existing = self.find_same_evaluation(
                    batch_task_id=batch_task_id,
                    source_hash=source_hash,
                    metric_version=metric_version,
                )
                if existing is not None:
                    return existing, False
                if attempt == max_attempts - 1:
                    raise
                self.session.rollback()
                time.sleep(0.01 * (attempt + 1))
        raise RuntimeError(
            f"Failed to create ConsistencyEvaluationTask for batch {batch_task_id}"
        )

    def create_task(
        self,
        *,
        batch_task_id: int,
        script_id: int,
        source_hash: str,
        thresholds: dict[str, float],
        manifest: dict[str, Any],
        metric_version: str,
        commit: bool = True,
    ) -> ConsistencyEvaluationTask:
        task, _ = self.create_task_or_existing(
            batch_task_id=batch_task_id,
            script_id=script_id,
            source_hash=source_hash,
            thresholds=thresholds,
            manifest=manifest,
            metric_version=metric_version,
            commit=commit,
        )
        return task

    def get_task(self, task_id: int) -> ConsistencyEvaluationTask | None:
        statement = (
            select(ConsistencyEvaluationTask)
            .where(ConsistencyEvaluationTask.id == task_id)
            .options(selectinload(ConsistencyEvaluationTask.tracks))
        )
        return self.session.scalar(statement)

    def reset_failed_task(
        self, task_id: int, *, commit: bool = True
    ) -> ConsistencyEvaluationTask:
        task = self.session.get(ConsistencyEvaluationTask, task_id)
        if task is None:
            raise ValueError(f"ConsistencyEvaluationTask not found: {task_id}")
        if task.status not in {
            ConsistencyEvaluationStatus.FAILED,
            ConsistencyEvaluationStatus.SUSPENDED,
        }:
            return self.get_task(task_id)  # type: ignore[return-value]
        task.status = ConsistencyEvaluationStatus.PENDING
        task.progress = {"phase": "pending", "completed": 0}
        task.error_code = None
        task.error_message = None
        task.finished_at = None
        for track in task.tracks:
            track.status = ConsistencyTrackStatus.PENDING
            track.passed = False
            track.metrics = {}
            track.details = {}
            track.error_code = None
            track.error_message = None
            track.adopted_at = None
        if commit:
            self.session.commit()
        else:
            self.session.flush()
        return self.get_task(task_id)  # type: ignore[return-value]

    def list_batch_tasks(self, batch_task_id: int) -> list[ConsistencyEvaluationTask]:
        statement = (
            select(ConsistencyEvaluationTask)
            .where(ConsistencyEvaluationTask.batch_task_id == batch_task_id)
            .options(selectinload(ConsistencyEvaluationTask.tracks))
            .order_by(ConsistencyEvaluationTask.id.desc())
        )
        return list(self.session.scalars(statement))

    def get_track(self, track_id: int) -> ConsistencyEvaluationTrack | None:
        statement = (
            select(ConsistencyEvaluationTrack)
            .where(ConsistencyEvaluationTrack.id == track_id)
            .options(selectinload(ConsistencyEvaluationTrack.task))
        )
        return self.session.scalar(statement)

    def update_task(
        self,
        *,
        task_id: int,
        status: ConsistencyEvaluationStatus | None = None,
        progress: dict[str, Any] | None = None,
        error_code: str | None = None,
        error_message: str | None = None,
        clear_error: bool = False,
        commit: bool = True,
    ) -> ConsistencyEvaluationTask:
        task = self.session.get(ConsistencyEvaluationTask, task_id)
        if task is None:
            raise ValueError(f"ConsistencyEvaluationTask not found: {task_id}")
        if status is not None:
            task.status = status
            if status in {
                ConsistencyEvaluationStatus.WAITING_RESOURCE,
                ConsistencyEvaluationStatus.RUNNING,
            }:
                task.finished_at = None
                task.error_code = None
                task.error_message = None
            if status in {
                ConsistencyEvaluationStatus.SUCCEEDED,
                ConsistencyEvaluationStatus.FAILED,
                ConsistencyEvaluationStatus.SUSPENDED,
            }:
                task.finished_at = utc_now()
        if progress is not None:
            task.progress = deepcopy(progress)
        if clear_error:
            task.error_code = None
            task.error_message = None
        if error_code is not None:
            task.error_code = error_code
        if error_message is not None:
            task.error_message = error_message
        if commit:
            self.session.commit()
        else:
            self.session.flush()
        return self.get_task(task_id)  # type: ignore[return-value]

    def update_track(
        self,
        *,
        track_id: int,
        status: ConsistencyTrackStatus,
        metrics: dict[str, Any] | None = None,
        details: dict[str, Any] | None = None,
        error_code: str | None = None,
        error_message: str | None = None,
        commit: bool = True,
    ) -> ConsistencyEvaluationTrack:
        track = self.session.get(ConsistencyEvaluationTrack, track_id)
        if track is None:
            raise ValueError(f"ConsistencyEvaluationTrack not found: {track_id}")
        track.status = status
        track.passed = status == ConsistencyTrackStatus.PASSED
        if metrics is not None:
            track.metrics = deepcopy(metrics)
        if details is not None:
            track.details = deepcopy(details)
        track.error_code = error_code
        track.error_message = error_message
        if commit:
            self.session.commit()
            self.session.refresh(track)
        else:
            self.session.flush()
        return track

    def book_run_batches(self, script_id: int) -> dict[tuple[int, int], int | None]:
        """整本评测只允许使用本剧本对应页的成功记录，包括独立重画。"""
        rows = self.session.execute(
            select(GenerationRun.id, GenerationRun.page_id, GenerationRun.batch_task_id)
            .join(GenerationTask, GenerationRun.generation_task_id == GenerationTask.id)
            .where(
                GenerationTask.script_id == script_id,
                GenerationRun.status == GenerationRunStatus.SUCCEEDED,
            )
        )
        return {(run_id, page_id): batch_id for run_id, page_id, batch_id in rows}

    def adopt_track(self, track_id: int) -> ConsistencyEvaluationTrack:
        track = self.get_track(track_id)
        if track is None:
            raise ValueError(f"ConsistencyEvaluationTrack not found: {track_id}")
        if track.status not in {
            ConsistencyTrackStatus.PASSED,
            ConsistencyTrackStatus.FAILED,
        }:
            raise ValueError(f"Consistency track has not been evaluated: {track_id}")
        image_ids = dict(track.image_ids or {})
        snapshot = track.task.manifest["selection_snapshot"]
        if not image_ids or set(snapshot) != set(image_ids):
            raise AppError("consistency.result_stale", status_code=409)
        try:
            # 服务层核对快照后仍可能有其他窗口换图。逐行条件写，任意冲突整套回滚。
            for key in sorted(image_ids, key=int):
                page_id, image_id = int(key), int(image_ids[key])
                previous = snapshot[key]
                image = self.session.get(ComicImage, image_id)
                if image is None or image.page_id != page_id:
                    raise AppError("consistency.result_stale", status_code=409)
                result = self.session.execute(
                    update(ComicPage)
                    .where(
                        ComicPage.id == page_id,
                        ComicPage.script_id == track.task.script_id,
                        ComicPage.selected_image_id == previous["selected_image_id"],
                        ComicPage.status == ComicPageStatus(previous["status"]),
                        ComicPage.selection_revision == previous["selection_revision"],
                        ComicPage.updated_at == datetime.fromisoformat(previous["updated_at"]),
                    )
                    .values(selected_image_id=image_id, status=ComicPageStatus.IMAGE_SELECTED,
                            selection_revision=ComicPage.selection_revision + 1)
                    .execution_options(synchronize_session=False)
                )
                if result.rowcount != 1:
                    raise AppError("consistency.result_stale", status_code=409)
                self.session.execute(update(VersionPage).where(
                    VersionPage.render_page_id == page_id,
                ).values(needs_review=False))
                self.session.execute(
                    update(ComicImage)
                    .where(ComicImage.page_id == page_id)
                    .values(is_selected=ComicImage.id == image_id)
                    .execution_options(synchronize_session=False)
                )
            track.adopted_at = utc_now()
            self.session.commit()
        except Exception:
            self.session.rollback()
            raise
        self.session.expire_all()
        self.session.refresh(track)
        return track

    def commit(self) -> None:
        self.session.commit()

    def rollback(self) -> None:
        self.session.rollback()
