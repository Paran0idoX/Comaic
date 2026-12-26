"""后台 Job 与事件流的持久化仓储：原子认领、租约续期、事件追加、暂停与过期对账。"""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timedelta
import time
from typing import Any, Callable
from uuid import uuid4

from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

from backend.i18n.errors import AppError
from backend.jobs.models import BackgroundJob, JobEvent, make_active_key
from backend.models.enums import (
    ACTIVE_JOB_STATUSES,
    JobKind,
    JobLane,
    JobStatus,
    TERMINAL_JOB_STATUSES,
)
from backend.models.time import utc_now


def active_job_error_params(job: BackgroundJob | None) -> dict[str, Any]:
    """构造 409 任务占用错误的结构化参数，便于前端展示并跳转或暂停占用任务。"""

    if job is None:
        return {}
    return {
        "active_job_id": job.id,
        "active_job_kind": job.kind.value,
        "active_job_status": job.status.value,
    }


class JobRepository:
    """只负责 background_job / job_event 的跨方言数据库读写，不执行业务逻辑。"""

    def __init__(self, session: Session) -> None:
        self.session = session

    def get_job(self, job_id: int) -> BackgroundJob | None:
        return self.session.get(BackgroundJob, job_id)

    def get_active_job(self, target_type: str, target_id: int) -> BackgroundJob | None:
        return self.session.scalar(
            select(BackgroundJob)
            .where(
                BackgroundJob.target_type == target_type,
                BackgroundJob.target_id == target_id,
                BackgroundJob.status.in_(ACTIVE_JOB_STATUSES),
            )
            .order_by(BackgroundJob.id.desc())
            .limit(1)
        )

    def get_active_job_by_key(self, active_key: str) -> BackgroundJob | None:
        return self.session.scalar(
            select(BackgroundJob)
            .where(BackgroundJob.active_key == active_key)
            .limit(1)
        )

    def get_latest_job_for_target(
        self,
        target_type: str,
        target_id: int,
    ) -> BackgroundJob | None:
        return self.session.scalar(
            select(BackgroundJob)
            .where(
                BackgroundJob.target_type == target_type,
                BackgroundJob.target_id == target_id,
            )
            .order_by(BackgroundJob.created_at.desc(), BackgroundJob.id.desc())
            .limit(1)
        )

    def list_jobs(
        self,
        *,
        project_id: int | None = None,
        target_type: str | None = None,
        target_id: int | None = None,
        active: bool | None = None,
        kind: JobKind | None = None,
        limit: int = 200,
    ) -> list[BackgroundJob]:
        statement = select(BackgroundJob)
        if project_id is not None:
            statement = statement.where((BackgroundJob.project_id == project_id) | (BackgroundJob.source_project_id == project_id))
        if target_type is not None:
            statement = statement.where(BackgroundJob.target_type == target_type)
        if target_id is not None:
            statement = statement.where(BackgroundJob.target_id == target_id)
        if kind is not None:
            statement = statement.where(BackgroundJob.kind == kind)
        if active is True:
            statement = statement.where(BackgroundJob.status.in_(ACTIVE_JOB_STATUSES))
        elif active is False:
            statement = statement.where(BackgroundJob.status.in_(TERMINAL_JOB_STATUSES))
        statement = statement.order_by(
            BackgroundJob.created_at.desc(),
            BackgroundJob.id.desc(),
        ).limit(limit)
        return list(self.session.scalars(statement))

    def create_job(
        self,
        *,
        kind: JobKind,
        lane: JobLane,
        project_id: int | None,
        target_type: str,
        target_id: int,
        active_key: str | None = None,
        params: dict[str, Any] | None = None,
        commit: bool = True,
    ) -> BackgroundJob:
        """创建 queued 状态 Job；同一互斥键已有活跃任务时抛出 409 job.already_active。"""

        now = utc_now()
        resolved_active_key = active_key or make_active_key(target_type, target_id)
        job = BackgroundJob(
            kind=kind,
            lane=lane,
            project_id=project_id,
            target_type=target_type,
            target_id=target_id,
            active_key=resolved_active_key,
            status=JobStatus.QUEUED,
            cancel_requested=False,
            params=deepcopy(params or {}),
            error_code=None,
            error_params={},
            attempt=0,
            created_at=now,
            updated_at=now,
        )
        try:
            with self.session.begin_nested():
                self.session.add(job)
                self.session.flush()
            if commit:
                self.session.commit()
                self.session.refresh(job)
            return job
        except IntegrityError as exc:
            if commit:
                self.session.rollback()
            existing_active: BackgroundJob | None = None
            try:
                existing_active = self.get_active_job_by_key(resolved_active_key)
            except Exception:
                existing_active = None
            is_active_conflict = (
                "active_key" in str(exc.orig or exc).lower()
                or existing_active is not None
            )
            if is_active_conflict:
                raise AppError(
                    code="job.already_active",
                    status_code=409,
                    params=active_job_error_params(existing_active),
                    debug_message=(
                        f"Active background job already exists for {resolved_active_key}"
                    ),
                ) from exc
            raise

    def claim_next(
        self,
        lane: JobLane,
        *,
        owner_id: str,
        lease_seconds: float,
    ) -> BackgroundJob | None:
        """原子认领指定 lane 最早的 queued Job；多实例/多线程并发下仅有一个成功。"""

        for retry in range(5):
            try:
                candidate_ids = list(
                    self.session.scalars(
                        select(BackgroundJob.id)
                        .where(
                            BackgroundJob.lane == lane,
                            BackgroundJob.status == JobStatus.QUEUED,
                            BackgroundJob.cancel_requested.is_(False),
                        )
                        .order_by(BackgroundJob.created_at.asc(), BackgroundJob.id.asc())
                        .limit(5)
                    )
                )
                # 先结束只读事务，避免 SQLite WAL 在高并发下把读快照升级为写锁时触发 SQLITE_BUSY。
                self.session.rollback()
                if not candidate_ids:
                    return None

                now = utc_now()
                run_token = uuid4().hex
                lease_expires_at = now + timedelta(seconds=lease_seconds)
                for job_id in candidate_ids:
                    result = self.session.execute(
                        update(BackgroundJob)
                        .where(
                            BackgroundJob.id == job_id,
                            BackgroundJob.status == JobStatus.QUEUED,
                            BackgroundJob.cancel_requested.is_(False),
                        )
                        .values(
                            status=JobStatus.RUNNING,
                            run_token=run_token,
                            owner_id=owner_id,
                            lease_expires_at=lease_expires_at,
                            attempt=BackgroundJob.attempt + 1,
                            started_at=now,
                            updated_at=now,
                        )
                    )
                    if int(result.rowcount or 0) == 1:
                        self.session.commit()
                        return self.get_job(job_id)
                    self.session.rollback()
            except OperationalError:
                self.session.rollback()
                if retry == 4:
                    raise
                time.sleep(0.01 * (retry + 1))
        return None

    def has_active_lease(
        self,
        job_id: int,
        run_token: str,
        *,
        for_update: bool = False,
    ) -> bool:
        """校验当前执行者是否仍持有 RUNNING 状态的 run_token 租约，防止失租 worker 覆写数据。"""

        statement = select(BackgroundJob.id).where(
            BackgroundJob.id == job_id,
            BackgroundJob.status == JobStatus.RUNNING,
            BackgroundJob.run_token == run_token,
        )
        if for_update:
            statement = statement.with_for_update()
        return self.session.scalar(statement.limit(1)) is not None

    def renew_lease(
        self,
        job_id: int,
        *,
        run_token: str,
        lease_seconds: float,
    ) -> tuple[bool, bool]:
        """续期当前 run_token 持有的租约，并顺带读取跨实例暂停标记。"""

        now = utc_now()
        lease_expires_at = now + timedelta(seconds=lease_seconds)
        result = self.session.execute(
            update(BackgroundJob)
            .where(
                BackgroundJob.id == job_id,
                BackgroundJob.status == JobStatus.RUNNING,
                BackgroundJob.run_token == run_token,
            )
            .values(
                lease_expires_at=lease_expires_at,
                updated_at=now,
            )
        )
        if int(result.rowcount or 0) != 1:
            self.session.rollback()
            return False, True
        cancel_requested = bool(
            self.session.scalar(
                select(BackgroundJob.cancel_requested).where(BackgroundJob.id == job_id)
            )
        )
        self.session.commit()
        return True, cancel_requested

    def finish_job(
        self,
        job_id: int,
        *,
        run_token: str,
        status: JobStatus,
        error_code: str | None = None,
        error_params: dict[str, Any] | None = None,
        commit: bool = True,
    ) -> bool:
        """带 run_token 围栏推进 Job 到终态并释放 active_key；失租执行者写入会被拒绝。"""

        if status not in TERMINAL_JOB_STATUSES:
            raise ValueError(f"Expected terminal job status, got {status.value}")
        now = utc_now()
        result = self.session.execute(
            update(BackgroundJob)
            .where(
                BackgroundJob.id == job_id,
                BackgroundJob.status == JobStatus.RUNNING,
                BackgroundJob.run_token == run_token,
            )
            .values(
                status=status,
                active_key=None,
                lease_expires_at=None,
                error_code=error_code,
                error_params=deepcopy(error_params or {}),
                finished_at=now,
                updated_at=now,
            )
        )
        updated = int(result.rowcount or 0) == 1
        if commit:
            if updated:
                self.session.commit()
            else:
                self.session.rollback()
        return updated

    def request_suspend(
        self,
        job_id: int,
        *,
        on_queued_suspended: Callable[[Session, BackgroundJob], None] | None = None,
    ) -> tuple[BackgroundJob, bool]:
        """暂停 Job：queued 直接转 suspended 并同步业务表；running 仅标记 cancel_requested。"""

        now = utc_now()
        queued_result = self.session.execute(
            update(BackgroundJob)
            .where(
                BackgroundJob.id == job_id,
                BackgroundJob.status == JobStatus.QUEUED,
            )
            .values(
                status=JobStatus.SUSPENDED,
                active_key=None,
                cancel_requested=True,
                lease_expires_at=None,
                finished_at=now,
                updated_at=now,
            )
        )
        if int(queued_result.rowcount or 0) == 1:
            job = self.get_job(job_id)
            assert job is not None
            if on_queued_suspended is not None:
                on_queued_suspended(self.session, job)
            self.append_event(
                job_id,
                event_type="status",
                data={"status": JobStatus.SUSPENDED.value},
                commit=False,
            )
            self.session.commit()
            self.session.refresh(job)
            return job, True

        running_result = self.session.execute(
            update(BackgroundJob)
            .where(
                BackgroundJob.id == job_id,
                BackgroundJob.status == JobStatus.RUNNING,
            )
            .values(
                cancel_requested=True,
                updated_at=now,
            )
        )
        if int(running_result.rowcount or 0) == 1:
            self.session.commit()
            job = self.get_job(job_id)
            assert job is not None
            return job, False

        self.session.rollback()
        existing = self.get_job(job_id)
        if existing is None:
            raise AppError(
                code="job.not_found",
                status_code=404,
                debug_message=f"BackgroundJob not found: {job_id}",
            )
        raise AppError(
            code="job.state_invalid",
            status_code=409,
            debug_message=f"Cannot suspend job {job_id} from status {existing.status.value}",
        )

    def append_event(
        self,
        job_id: int,
        *,
        event_type: str,
        data: dict[str, Any],
        commit: bool = True,
        expected_run_token: str | None = None,
    ) -> JobEvent | None:
        """按 job_id 递增 seq 追加结构化事件；提供 expected_run_token 时对失租写入做围栏拦截。"""

        payload = deepcopy(data)
        for attempt in range(10):
            try:
                if expected_run_token is not None and not self.has_active_lease(
                    job_id,
                    expected_run_token,
                    for_update=True,
                ):
                    if commit:
                        self.session.rollback()
                    return None
                max_seq = self.session.scalar(
                    select(func.coalesce(func.max(JobEvent.seq), 0)).where(
                        JobEvent.job_id == job_id
                    )
                )
                event = JobEvent(
                    job_id=job_id,
                    seq=int(max_seq or 0) + 1,
                    type=event_type,
                    data=payload,
                    created_at=utc_now(),
                )
                with self.session.begin_nested():
                    self.session.add(event)
                    self.session.flush()
                if commit:
                    self.session.commit()
                return event
            except IntegrityError:
                if commit:
                    self.session.rollback()
                if attempt == 9:
                    raise
                if commit:
                    time.sleep(0.005 * (attempt + 1))
            except OperationalError:
                if commit:
                    self.session.rollback()
                if attempt == 9 or not commit:
                    raise
                time.sleep(0.01 * (attempt + 1))
        raise RuntimeError(f"Failed to allocate event sequence for job {job_id}")

    def list_events(
        self,
        job_id: int,
        *,
        after_seq: int = 0,
        limit: int = 500,
    ) -> list[JobEvent]:
        statement = (
            select(JobEvent)
            .where(
                JobEvent.job_id == job_id,
                JobEvent.seq > after_seq,
            )
            .order_by(JobEvent.seq.asc())
            .limit(limit)
        )
        return list(self.session.scalars(statement))

    def list_review_progress_events_for_targets(
        self,
        *,
        target_type: str,
        target_ids: list[int],
        kinds: tuple[JobKind, ...] = (JobKind.SCRIPT_WRITING, JobKind.SCRIPT_REVIEW),
    ) -> list[tuple[BackgroundJob, JobEvent]]:
        """按最新 Job 与事件倒序读取目标任务的 progress 事件，用于只读聚合逐规则审查批注。"""

        if not target_ids:
            return []
        statement = (
            select(BackgroundJob, JobEvent)
            .join(JobEvent, JobEvent.job_id == BackgroundJob.id)
            .where(
                BackgroundJob.target_type == target_type,
                BackgroundJob.target_id.in_(target_ids),
                BackgroundJob.kind.in_(kinds),
                JobEvent.type == "progress",
            )
            .order_by(BackgroundJob.id.desc(), JobEvent.seq.desc())
        )
        return [(job, event) for job, event in self.session.execute(statement).all()]

    def list_expired_running_candidates(
        self,
        *,
        now: datetime | None = None,
        limit: int = 100,
    ) -> list[tuple[int, str]]:
        cutoff = now or utc_now()
        rows = self.session.execute(
            select(BackgroundJob.id, BackgroundJob.run_token)
            .where(
                BackgroundJob.status == JobStatus.RUNNING,
                BackgroundJob.lease_expires_at.is_not(None),
                BackgroundJob.lease_expires_at < cutoff,
                BackgroundJob.run_token.is_not(None),
            )
            .order_by(BackgroundJob.lease_expires_at.asc(), BackgroundJob.id.asc())
            .limit(limit)
        ).all()
        return [(int(job_id), str(run_token)) for job_id, run_token in rows]

    def reconcile_expired_job(
        self,
        job_id: int,
        *,
        expected_run_token: str,
        now: datetime | None = None,
        on_interrupted: Callable[[Session, BackgroundJob], None] | None = None,
    ) -> BackgroundJob | None:
        """原子把租约过期的 running Job 转为 suspended(job.interrupted)，不自动续跑。"""

        cutoff = now or utc_now()
        result = self.session.execute(
            update(BackgroundJob)
            .where(
                BackgroundJob.id == job_id,
                BackgroundJob.status == JobStatus.RUNNING,
                BackgroundJob.run_token == expected_run_token,
                BackgroundJob.lease_expires_at.is_not(None),
                BackgroundJob.lease_expires_at < cutoff,
            )
            .values(
                status=JobStatus.SUSPENDED,
                active_key=None,
                lease_expires_at=None,
                error_code="job.interrupted",
                error_params={},
                finished_at=cutoff,
                updated_at=cutoff,
            )
        )
        if int(result.rowcount or 0) != 1:
            self.session.rollback()
            return None
        job = self.get_job(job_id)
        assert job is not None
        self.append_event(
            job_id,
            event_type="status",
            data={
                "status": JobStatus.SUSPENDED.value,
                "error_code": "job.interrupted",
                "error_params": {},
            },
            commit=False,
        )
        if on_interrupted is not None:
            on_interrupted(self.session, job)
        self.session.commit()
        self.session.refresh(job)
        return job

    def purge_old_events(
        self,
        *,
        older_than_days: int = 7,
        now: datetime | None = None,
    ) -> int:
        """清理终态超过指定天数的 Job 事件流，避免 job_event 表无限膨胀。"""

        cutoff = (now or utc_now()) - timedelta(days=older_than_days)
        expired_job_ids = select(BackgroundJob.id).where(
            BackgroundJob.status.in_(TERMINAL_JOB_STATUSES),
            BackgroundJob.finished_at.is_not(None),
            BackgroundJob.finished_at < cutoff,
        )
        result = self.session.execute(
            delete(JobEvent).where(JobEvent.job_id.in_(expired_job_ids))
        )
        self.session.commit()
        return int(result.rowcount or 0)
