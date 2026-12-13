"""一致性评估配置、任务、轨道结果和一键采用的数据访问层。"""

from __future__ import annotations

from copy import deepcopy
import time
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session, selectinload

from backend.models.comic import (
    ComicImage,
    ComicPage,
    ConsistencyEvaluationConfig,
    ConsistencyEvaluationTask,
    ConsistencyEvaluationTrack,
    VisualAsset,
)
from backend.models.enums import (
    ApprovalStatus,
    ComicPageStatus,
    ConsistencyEvaluationStatus,
    ConsistencyTrackStatus,
    VisualAssetRole,
    VisualAssetStorageKind,
    VisualEntityType,
)
from backend.models.time import utc_now


# 人脸身份编码只能使用有机会显示脸部的视角；背面图仍供生图选图使用。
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
        """读取或幂等初始化全局一致性阈值单例，并发首次写入冲突时回滚重读。"""

        config = self.session.get(ConsistencyEvaluationConfig, 1)
        if config is not None:
            return config
        # 若当前会话没有待提交修改，先释放只读快照再进入写事务，避免首次初始化直接触发 SQLite WAL 读转写冲突。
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
                # 释放刚打开的只读快照再退避重试，避免下次写触发 SQLite WAL 读转写锁冲突。
                self.session.rollback()
                time.sleep(0.01 * (attempt + 1))
        raise RuntimeError("Failed to initialize ConsistencyEvaluationConfig")

    def update_config(self, **values: float) -> ConsistencyEvaluationConfig:
        """幂等更新全局一致性阈值单例，并发写入冲突或 WAL 快照升级失败时回滚重试。"""

        normalized = {field_name: float(value) for field_name, value in values.items()}
        if not normalized:
            return self.get_config()
        for attempt in range(5):
            try:
                self.get_config()
                # 释放 get_config 留下的只读快照，以写优先 UPDATE 避免并发更新触发 SQLITE_BUSY_SNAPSHOT。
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
        outline_character_ids: set[int],
    ) -> list[VisualAsset]:
        if not outline_character_ids:
            return []
        statement = (
            select(VisualAsset)
            .where(
                VisualAsset.project_id == project_id,
                VisualAsset.entity_type == VisualEntityType.CHARACTER,
                VisualAsset.entity_id.in_(outline_character_ids),
                VisualAsset.role.in_(IDENTITY_ASSET_ROLES),
                VisualAsset.status == ApprovalStatus.APPROVED,
                VisualAsset.storage_kind == VisualAssetStorageKind.LOCAL_FILE,
                VisualAsset.object_id.is_not(None),
            )
            .options(selectinload(VisualAsset.stored_object))
            .order_by(VisualAsset.entity_id, VisualAsset.version, VisualAsset.id)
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
        script_task_id: int,
        source_hash: str,
        thresholds: dict[str, float],
        manifest: dict[str, Any],
        metric_version: str,
        commit: bool = True,
    ) -> tuple[ConsistencyEvaluationTask, bool]:
        """按输入快照幂等创建评测任务并返回 (task, created)；commit=False 时保留外层事务边界由调用方统一回滚重试。"""

        max_attempts = 5 if commit else 1
        for attempt in range(max_attempts):
            task = ConsistencyEvaluationTask(
                batch_task_id=batch_task_id,
                script_task_id=script_task_id,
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
                # commit=False 且外层快照陈旧查不到已提交行时，向上抛出由外层服务整事务回滚重试。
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
        raise RuntimeError(f"Failed to create ConsistencyEvaluationTask for batch {batch_task_id}")

    def create_task(
        self,
        *,
        batch_task_id: int,
        script_task_id: int,
        source_hash: str,
        thresholds: dict[str, float],
        manifest: dict[str, Any],
        metric_version: str,
        commit: bool = True,
    ) -> ConsistencyEvaluationTask:
        """按输入快照幂等创建评测任务；commit=False 时保留外层事务边界由调用方统一回滚重试。"""

        task, _ = self.create_task_or_existing(
            batch_task_id=batch_task_id,
            script_task_id=script_task_id,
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
        self,
        task_id: int,
        *,
        commit: bool = True,
    ) -> ConsistencyEvaluationTask:
        """同一输入快照失败或中断暂停后复用任务记录重试，保持并发幂等唯一约束。"""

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

    def adopt_track(self, track_id: int) -> ConsistencyEvaluationTrack:
        """事务性采用整条轨道；任一图片不匹配时整次操作回滚。"""

        track = self.get_track(track_id)
        if track is None:
            raise ValueError(f"ConsistencyEvaluationTrack not found: {track_id}")
        if track.status not in {ConsistencyTrackStatus.PASSED, ConsistencyTrackStatus.FAILED}:
            raise ValueError(f"Consistency track has not been evaluated: {track_id}")
        image_ids = dict(track.image_ids or {})
        try:
            for raw_page_id, image_id in image_ids.items():
                page_id = int(raw_page_id)
                page = self.session.get(ComicPage, page_id)
                image = self.session.get(ComicImage, int(image_id))
                if page is None or image is None or image.page_id != page_id:
                    raise ValueError(
                        f"Consistency track image does not belong to page {page_id}: {image_id}"
                    )
                for candidate in page.images:
                    candidate.is_selected = candidate.id == image.id
                page.selected_image_id = image.id
                page.status = ComicPageStatus.IMAGE_SELECTED
            track.adopted_at = utc_now()
            self.session.commit()
        except Exception:
            self.session.rollback()
            raise
        self.session.refresh(track)
        return track

    def commit(self) -> None:
        self.session.commit()

    def rollback(self) -> None:
        self.session.rollback()
