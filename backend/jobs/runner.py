"""后台 LaneRunner 与 JobRuntime：每条 lane 独立线程 + 长驻事件循环，负责认领、续租与对账。"""

from __future__ import annotations

import asyncio
from contextlib import suppress
import logging
import os
import socket
import threading
import time
from typing import Any, Callable
from uuid import uuid4

from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from backend.config import get_settings
from backend.db.session import get_session_factory
from backend.i18n.errors import app_error_from_exception, log_api_exception
from backend.jobs.context import JobCancelledError, JobContext
from backend.jobs.models import BackgroundJob
from backend.jobs.notifier import EventNotifier, InMemoryEventNotifier
from backend.jobs.registry import JobHandler, JobRegistry, JobRunOutcome
from backend.jobs.repository import JobRepository
from backend.models.enums import JobLane, JobStatus
from backend.storage.base import ObjectStore
from backend.storage.factory import get_object_store


logger = logging.getLogger(__name__)

DEFAULT_LEASE_SECONDS = 30.0
DEFAULT_LEASE_RENEW_SECONDS = 10.0
DEFAULT_POLL_INTERVAL_SECONDS = 2.0
DEFAULT_RECONCILE_INTERVAL_SECONDS = 15.0
DEFAULT_EVENT_RETENTION_DAYS = 7
EVENT_PURGE_INTERVAL_SECONDS = 3600.0


def _default_owner_id() -> str:
    return f"{socket.gethostname()}:{os.getpid()}:{uuid4().hex[:8]}"


class LaneRunner:
    """单条资源通道执行器：持有一个后台线程与长驻事件循环，按并发上限认领数据库任务。"""

    def __init__(
        self,
        *,
        lane: JobLane,
        concurrency: int,
        owner_id: str,
        session_factory_getter: Callable[[], sessionmaker[Session]],
        registry: JobRegistry,
        notifier: EventNotifier,
        store_getter: Callable[[], ObjectStore],
        lease_seconds: float = DEFAULT_LEASE_SECONDS,
        lease_renew_seconds: float = DEFAULT_LEASE_RENEW_SECONDS,
        poll_interval_seconds: float = DEFAULT_POLL_INTERVAL_SECONDS,
    ) -> None:
        self.lane = lane
        self.concurrency = max(1, int(concurrency))
        self.owner_id = owner_id
        self._session_factory_getter = session_factory_getter
        self._registry = registry
        self._notifier = notifier
        self._store_getter = store_getter
        self.lease_seconds = lease_seconds
        self.lease_renew_seconds = lease_renew_seconds
        self.poll_interval_seconds = poll_interval_seconds

        self._lock = threading.RLock()
        self._thread: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._wakeup: asyncio.Event | None = None
        self._stop_async: asyncio.Event | None = None
        self._started_event = threading.Event()
        self._stopping = False
        self._wake_pending = False
        self._grace_seconds = 2.0
        self._active: dict[int, tuple[asyncio.Task[None], asyncio.Event]] = {}

    def start(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stopping = False
            self._grace_seconds = 2.0
            self._started_event.clear()
            self._thread = threading.Thread(
                target=self._thread_main,
                name=f"comaic-job-lane-{self.lane.value}",
                daemon=True,
            )
            self._thread.start()
        self._started_event.wait(timeout=5.0)

    def request_stop(self, *, grace_seconds: float = 2.0) -> None:
        """非阻塞触发本通道优雅停机信号，便于多通道并行收尾。"""

        with self._lock:
            self._stopping = True
            self._grace_seconds = max(0.0, float(grace_seconds))
            loop = self._loop
            stop_async = self._stop_async
            wakeup = self._wakeup
        if loop is not None and not loop.is_closed():
            try:
                if stop_async is not None:
                    loop.call_soon_threadsafe(stop_async.set)
                if wakeup is not None:
                    loop.call_soon_threadsafe(wakeup.set)
            except RuntimeError:
                pass

    def join(self, *, grace_seconds: float = 2.0) -> None:
        """等待通道线程退出（预留子进程 SIGTERM->SIGKILL 回收窗口），退出后清理引用。"""

        with self._lock:
            thread = self._thread
            effective_grace = max(self._grace_seconds, max(0.0, float(grace_seconds)))
        if thread is not None and thread.is_alive():
            thread.join(timeout=max(effective_grace + 7.0, 8.0))
        with self._lock:
            if thread is not None and thread.is_alive():
                logger.warning(
                    "Lane %s thread did not exit within shutdown timeout",
                    self.lane.value,
                )
                return
            self._thread = None
            self._loop = None
            self._wakeup = None
            self._stop_async = None
            self._active.clear()

    def stop(self, *, grace_seconds: float = 2.0) -> None:
        self.request_stop(grace_seconds=grace_seconds)
        self.join(grace_seconds=grace_seconds)

    def wake(self) -> None:
        """新任务入队后即时唤醒本通道认领循环，不必等待兜底轮询周期。"""

        with self._lock:
            loop = self._loop
            wakeup = self._wakeup
            if loop is None or wakeup is None or loop.is_closed():
                self._wake_pending = True
                return
        try:
            loop.call_soon_threadsafe(wakeup.set)
        except RuntimeError:
            pass

    def signal_cancel(self, job_id: int) -> bool:
        """进程内暂停请求即时置位 cancel_token，无需轮询数据库。"""

        with self._lock:
            loop = self._loop
            entry = self._active.get(job_id)
        if loop is None or entry is None or loop.is_closed():
            return False
        _, cancel_token = entry
        try:
            loop.call_soon_threadsafe(cancel_token.set)
            return True
        except RuntimeError:
            return False

    def _thread_main(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            loop.run_until_complete(self._loop_main(loop))
        finally:
            pending = asyncio.all_tasks(loop)
            for task in pending:
                task.cancel()
            if pending:
                with suppress(Exception):
                    loop.run_until_complete(
                        asyncio.gather(*pending, return_exceptions=True)
                    )
            with suppress(Exception):
                loop.run_until_complete(loop.shutdown_asyncgens())
            loop.close()

    async def _loop_main(self, loop: asyncio.AbstractEventLoop) -> None:
        wakeup = asyncio.Event()
        stop_async = asyncio.Event()
        with self._lock:
            self._loop = loop
            self._wakeup = wakeup
            self._stop_async = stop_async
            if self._wake_pending:
                wakeup.set()
                self._wake_pending = False
            already_stopping = self._stopping
        self._started_event.set()
        if already_stopping:
            stop_async.set()

        while not stop_async.is_set():
            wakeup.clear()
            while not stop_async.is_set():
                with self._lock:
                    active_count = len(self._active)
                if active_count >= self.concurrency:
                    break
                try:
                    claimed = await asyncio.to_thread(self._claim_one)
                except Exception:  # noqa: BLE001 - 单轮数据库故障不能终止通道线程
                    logger.exception("Lane %s failed to claim next job", self.lane.value)
                    break
                if claimed is None:
                    break
                cancel_token = asyncio.Event()
                task = asyncio.create_task(
                    self._execute_job(claimed, cancel_token),
                    name=f"job-{claimed['id']}-{claimed['kind'].value}",
                )
                with self._lock:
                    self._active[claimed["id"]] = (task, cancel_token)

            if stop_async.is_set():
                break
            try:
                await asyncio.wait_for(
                    wakeup.wait(),
                    timeout=self.poll_interval_seconds,
                )
            except asyncio.TimeoutError:
                pass

        # 优雅停机：先给短任务留出收尾窗口，超时后取消以释放子进程与事件循环。
        with self._lock:
            remaining = [task for task, _ in self._active.values()]
            grace_timeout = self._grace_seconds
        if remaining:
            if grace_timeout > 0:
                _, still_pending = await asyncio.wait(remaining, timeout=grace_timeout)
            else:
                still_pending = set(remaining)
            for task in still_pending:
                task.cancel()
            if still_pending:
                await asyncio.gather(*still_pending, return_exceptions=True)

    def _claim_one(self) -> dict[str, Any] | None:
        session_factory = self._session_factory_getter()
        with session_factory() as session:
            job = JobRepository(session).claim_next(
                self.lane,
                owner_id=self.owner_id,
                lease_seconds=self.lease_seconds,
            )
            if job is None:
                return None
            return {
                "id": job.id,
                "kind": job.kind,
                "lane": job.lane,
                "project_id": job.project_id,
                "target_type": job.target_type,
                "target_id": job.target_id,
                "params": dict(job.params or {}),
                "run_token": str(job.run_token or ""),
                "attempt": job.attempt,
            }

    async def _lease_renew_loop(
        self,
        job_id: int,
        run_token: str,
        cancel_token: asyncio.Event,
    ) -> None:
        while True:
            await asyncio.sleep(self.lease_renew_seconds)
            try:
                renewed, cancel_requested = await asyncio.to_thread(
                    self._renew_lease_once,
                    job_id,
                    run_token,
                )
            except Exception:  # noqa: BLE001 - 单次续租失败等待下轮或由租约超时兜底
                logger.exception("Failed to renew lease for job_id=%s", job_id)
                continue
            if not renewed:
                logger.warning(
                    "Job lease lost or job already finalized job_id=%s run_token=%s",
                    job_id,
                    run_token,
                )
                cancel_token.set()
                return
            if cancel_requested:
                cancel_token.set()

    def _renew_lease_once(self, job_id: int, run_token: str) -> tuple[bool, bool]:
        session_factory = self._session_factory_getter()
        with session_factory() as session:
            return JobRepository(session).renew_lease(
                job_id,
                run_token=run_token,
                lease_seconds=self.lease_seconds,
            )

    def _mark_started(
        self,
        job_snapshot: dict[str, Any],
        handler: JobHandler,
    ) -> tuple[bool, bool]:
        """校验租约仍处于 RUNNING 后同步业务启动态；若认领到启动窗口内已被暂停则直接返回取消信号。"""

        session_factory = self._session_factory_getter()
        for attempt in range(3):
            try:
                with session_factory() as session:
                    repo = JobRepository(session)
                    job = repo.get_job(job_snapshot["id"])
                    if (
                        job is None
                        or job.status != JobStatus.RUNNING
                        or job.run_token != job_snapshot["run_token"]
                    ):
                        return False, True
                    if job.cancel_requested:
                        return True, True
                    handler.on_start(session, job)
                    appended = repo.append_event(
                        job.id,
                        event_type="status",
                        data={"status": JobStatus.RUNNING.value, "attempt": job.attempt},
                        commit=False,
                        expected_run_token=job_snapshot["run_token"],
                    )
                    if appended is None:
                        session.rollback()
                        return False, True
                    session.commit()
                self._notifier.notify(job_snapshot["id"])
                return True, False
            except OperationalError:
                if attempt == 2:
                    raise
                time.sleep(0.05 * (attempt + 1))
        return False, True

    def _finalize_job(
        self,
        *,
        job_id: int,
        run_token: str,
        handler: JobHandler | None,
        status: JobStatus,
        error_code: str | None = None,
        error_params: dict[str, Any] | None = None,
        result: dict[str, Any] | None = None,
    ) -> bool:
        session_factory = self._session_factory_getter()
        for attempt in range(3):
            try:
                with session_factory() as session:
                    repo = JobRepository(session)
                    updated = repo.finish_job(
                        job_id,
                        run_token=run_token,
                        status=status,
                        error_code=error_code,
                        error_params=error_params,
                        commit=False,
                    )
                    if not updated:
                        session.rollback()
                        return False
                    job = repo.get_job(job_id)
                    assert job is not None
                    if handler is not None:
                        handler.on_finish(
                            session,
                            job,
                            status,
                            error_code=error_code,
                            error_params=error_params,
                        )
                    if status == JobStatus.FAILED and error_code:
                        repo.append_event(
                            job_id,
                            event_type="error",
                            data={
                                "error_code": error_code,
                                "error_params": dict(error_params or {}),
                            },
                            commit=False,
                        )
                    status_payload: dict[str, Any] = {
                        "status": status.value,
                        "error_code": error_code,
                        "error_params": dict(error_params or {}),
                    }
                    if result:
                        status_payload["result"] = dict(result)
                    repo.append_event(
                        job_id,
                        event_type="status",
                        data=status_payload,
                        commit=False,
                    )
                    session.commit()
                self._notifier.notify(job_id)
                return True
            except OperationalError:
                if attempt == 2:
                    raise
                time.sleep(0.05 * (attempt + 1))
        return False

    async def _safe_finalize_job(
        self,
        *,
        job_id: int,
        run_token: str,
        handler: JobHandler | None,
        status: JobStatus,
        error_code: str | None = None,
        error_params: dict[str, Any] | None = None,
        result: dict[str, Any] | None = None,
    ) -> bool:
        try:
            return await asyncio.to_thread(
                self._finalize_job,
                job_id=job_id,
                run_token=run_token,
                handler=handler,
                status=status,
                error_code=error_code,
                error_params=error_params,
                result=result,
            )
        except Exception:  # noqa: BLE001 - 终态落库异常须记录日志，不能静默遗失
            logger.exception(
                "Failed to finalize job_id=%s status=%s",
                job_id,
                status.value,
            )
            return False

    async def _execute_job(
        self,
        job_snapshot: dict[str, Any],
        cancel_token: asyncio.Event,
    ) -> None:
        job_id = int(job_snapshot["id"])
        run_token = str(job_snapshot["run_token"])
        kind: JobKind = job_snapshot["kind"]
        handler = self._registry.get(kind)
        renew_task: asyncio.Task[None] | None = None
        try:
            if handler is None:
                logger.error("No handler registered for job kind=%s id=%s", kind.value, job_id)
                await self._safe_finalize_job(
                    job_id=job_id,
                    run_token=run_token,
                    handler=None,
                    status=JobStatus.FAILED,
                    error_code="job.handler_not_found",
                )
                return

            renew_task = asyncio.create_task(
                self._lease_renew_loop(job_id, run_token, cancel_token),
                name=f"job-lease-{job_id}",
            )
            lease_active, already_cancelled = await asyncio.to_thread(
                self._mark_started,
                job_snapshot,
                handler,
            )
            if not lease_active:
                return
            if already_cancelled or cancel_token.is_set():
                cancel_token.set()
                await self._safe_finalize_job(
                    job_id=job_id,
                    run_token=run_token,
                    handler=handler,
                    status=JobStatus.SUSPENDED,
                )
                return
            ctx = JobContext(
                job_id=job_id,
                kind=kind,
                lane=job_snapshot["lane"],
                project_id=job_snapshot["project_id"],
                target_type=job_snapshot["target_type"],
                target_id=job_snapshot["target_id"],
                params=job_snapshot["params"],
                run_token=run_token,
                cancel_token=cancel_token,
                session_factory=self._session_factory_getter(),
                notifier=self._notifier,
                store=self._store_getter(),
            )
            outcome = await handler.run(ctx)
            if outcome is None:
                if cancel_token.is_set():
                    outcome = JobRunOutcome(status=JobStatus.SUSPENDED)
                else:
                    outcome = JobRunOutcome(status=JobStatus.SUCCEEDED)
            await self._safe_finalize_job(
                job_id=job_id,
                run_token=run_token,
                handler=handler,
                status=outcome.status,
                error_code=outcome.error_code,
                error_params=outcome.error_params,
                result=outcome.result,
            )
        except JobCancelledError:
            await self._safe_finalize_job(
                job_id=job_id,
                run_token=run_token,
                handler=handler,
                status=JobStatus.SUSPENDED,
            )
        except asyncio.CancelledError:
            if cancel_token.is_set():
                await self._safe_finalize_job(
                    job_id=job_id,
                    run_token=run_token,
                    handler=handler,
                    status=JobStatus.SUSPENDED,
                )
            else:
                # 进程停机导致的协程取消不写入失败态，保留租约由重启后的对账机制转 suspended。
                raise
        except Exception as exc:  # noqa: BLE001 - 单任务异常必须落库失败，不能拖垮整个通道
            error = app_error_from_exception(exc)
            log_api_exception(exc, error, source=f"job {kind.value}#{job_id}")
            await self._safe_finalize_job(
                job_id=job_id,
                run_token=run_token,
                handler=handler,
                status=JobStatus.FAILED,
                error_code=error.code,
                error_params=dict(error.params),
            )
        finally:
            if renew_task is not None:
                renew_task.cancel()
                with suppress(asyncio.CancelledError):
                    await renew_task
            with self._lock:
                self._active.pop(job_id, None)
            self.wake()


class JobRuntime:
    """统一管理全部 LaneRunner、租约对账线程与进程内事件唤醒器。"""

    def __init__(
        self,
        *,
        session_factory: sessionmaker[Session] | None = None,
        registry: JobRegistry | None = None,
        notifier: EventNotifier | None = None,
        store_factory: Callable[[], ObjectStore] | None = None,
        lane_concurrencies: dict[JobLane, int] | None = None,
        lease_seconds: float = DEFAULT_LEASE_SECONDS,
        lease_renew_seconds: float = DEFAULT_LEASE_RENEW_SECONDS,
        poll_interval_seconds: float = DEFAULT_POLL_INTERVAL_SECONDS,
        reconcile_interval_seconds: float = DEFAULT_RECONCILE_INTERVAL_SECONDS,
        event_retention_days: int = DEFAULT_EVENT_RETENTION_DAYS,
        owner_id: str | None = None,
    ) -> None:
        self._explicit_session_factory = session_factory
        self.registry = registry or build_default_registry()
        self.notifier: EventNotifier = notifier or InMemoryEventNotifier()
        self._store_factory = store_factory or get_object_store
        self.owner_id = owner_id or _default_owner_id()
        self.lease_seconds = lease_seconds
        self.lease_renew_seconds = lease_renew_seconds
        self.poll_interval_seconds = poll_interval_seconds
        self.reconcile_interval_seconds = reconcile_interval_seconds
        self.event_retention_days = event_retention_days

        settings = get_settings()
        concurrencies = {
            JobLane.LLM: settings.job_lane_llm_concurrency,
            JobLane.RENDER: settings.job_lane_render_concurrency,
            JobLane.EVAL: settings.job_lane_eval_concurrency,
        }
        if lane_concurrencies:
            concurrencies.update(lane_concurrencies)

        self._lanes: dict[JobLane, LaneRunner] = {
            lane: LaneRunner(
                lane=lane,
                concurrency=concurrencies[lane],
                owner_id=self.owner_id,
                session_factory_getter=self.get_session_factory,
                registry=self.registry,
                notifier=self.notifier,
                store_getter=self._store_factory,
                lease_seconds=self.lease_seconds,
                lease_renew_seconds=self.lease_renew_seconds,
                poll_interval_seconds=self.poll_interval_seconds,
            )
            for lane in JobLane
        }
        self._lock = threading.RLock()
        self._reconcile_stop = threading.Event()
        self._reconcile_thread: threading.Thread | None = None
        self._last_purge_monotonic = 0.0

    def get_session_factory(self) -> sessionmaker[Session]:
        return self._explicit_session_factory or get_session_factory()

    def start(self) -> None:
        """启动全部通道执行线程与租约对账线程。"""

        with self._lock:
            self._reconcile_stop.clear()
            # 启动时先对账一次，确保重启遗留的超时任务在首个周期即得到处理。
            try:
                self.reconcile_once()
            except Exception:  # noqa: BLE001 - 首次对账异常不能阻塞应用启动
                logger.exception("Initial job reconciliation failed")
            for runner in self._lanes.values():
                runner.start()
            if self._reconcile_thread is None or not self._reconcile_thread.is_alive():
                self._reconcile_thread = threading.Thread(
                    target=self._reconcile_loop,
                    name="comaic-job-reconciler",
                    daemon=True,
                )
                self._reconcile_thread.start()
        logger.info("Job runtime started owner_id=%s", self.owner_id)

    def stop(self, *, grace_seconds: float = 2.0) -> None:
        """停止租约对账并并行收尾全部通道线程。"""

        with self._lock:
            self._reconcile_stop.set()
            reconcile_thread = self._reconcile_thread
            self._reconcile_thread = None
        for runner in self._lanes.values():
            runner.request_stop(grace_seconds=grace_seconds)
        for runner in self._lanes.values():
            runner.join(grace_seconds=grace_seconds)
        if reconcile_thread is not None and reconcile_thread.is_alive():
            reconcile_thread.join(timeout=3.0)
        logger.info("Job runtime stopped owner_id=%s", self.owner_id)

    def wake_lane(self, lane: JobLane) -> None:
        """通知指定 lane 立即检查新提交的任务。"""

        runner = self._lanes.get(lane)
        if runner is not None:
            runner.wake()

    def signal_cancel(self, job_id: int) -> bool:
        """向进程内正在执行该 Job 的通道发送立即取消信号。"""

        for runner in self._lanes.values():
            if runner.signal_cancel(job_id):
                return True
        return False

    def suspend_job(self, session: Session, job_id: int) -> BackgroundJob:
        """统一暂停入口：queued 直接转 suspended 并同步业务表；running 置位 cancel_requested 并立即唤醒取消令牌。"""

        repo = JobRepository(session)

        def _sync_queued(db: Session, job: BackgroundJob) -> None:
            handler = self.registry.get(job.kind)
            if handler is not None:
                handler.on_finish(db, job, JobStatus.SUSPENDED)

        job, transitioned_from_queued = repo.request_suspend(
            job_id,
            on_queued_suspended=_sync_queued,
        )
        if transitioned_from_queued:
            self.notifier.notify(job.id)
        else:
            self.signal_cancel(job.id)
        return job

    def reconcile_once(self) -> list[int]:
        """扫描并把所有租约过期的 running Job 转为 suspended(job.interrupted)。"""

        session_factory = self.get_session_factory()
        with session_factory() as session:
            candidates = JobRepository(session).list_expired_running_candidates()
        reconciled_ids: list[int] = []
        for job_id, run_token in candidates:
            try:
                with session_factory() as session:
                    repo = JobRepository(session)

                    def _sync_interrupted(db: Session, job: BackgroundJob) -> None:
                        handler = self.registry.get(job.kind)
                        if handler is not None:
                            handler.reconcile_interrupted(db, job)

                    reconciled = repo.reconcile_expired_job(
                        job_id,
                        expected_run_token=run_token,
                        on_interrupted=_sync_interrupted,
                    )
                    if reconciled is not None:
                        reconciled_ids.append(reconciled.id)
                        self.notifier.notify(reconciled.id)
            except Exception:  # noqa: BLE001 - 单条对账失败不影响其它过期任务
                logger.exception("Failed to reconcile expired job_id=%s", job_id)
        if reconciled_ids:
            logger.warning("Reconciled expired jobs ids=%s", reconciled_ids)
        return reconciled_ids

    def _reconcile_loop(self) -> None:
        while not self._reconcile_stop.wait(self.reconcile_interval_seconds):
            try:
                self.reconcile_once()
            except Exception:  # noqa: BLE001 - 对账线程不能因单轮异常退出
                logger.exception("Job reconciliation cycle failed")
            now_mono = time.monotonic()
            if now_mono - self._last_purge_monotonic >= EVENT_PURGE_INTERVAL_SECONDS:
                self._last_purge_monotonic = now_mono
                try:
                    with self.get_session_factory()() as session:
                        purged = JobRepository(session).purge_old_events(
                            older_than_days=self.event_retention_days
                        )
                        if purged:
                            logger.info("Purged %s expired job_event rows", purged)
                except Exception:  # noqa: BLE001 - 事件清理失败不影响对账
                    logger.exception("Failed to purge expired job events")


def build_default_registry() -> JobRegistry:
    """构建默认注册表并挂载已迁移的业务 handler。"""

    from backend.jobs.handlers import register_builtin_handlers

    registry = JobRegistry()
    register_builtin_handlers(registry)
    return registry


_runtime_lock = threading.RLock()
_job_runtime: JobRuntime | None = None


def get_job_runtime() -> JobRuntime:
    """返回进程级共享 JobRuntime（懒初始化；线程由 FastAPI lifespan 显式启停）。"""

    global _job_runtime
    with _runtime_lock:
        if _job_runtime is None:
            _job_runtime = JobRuntime()
        return _job_runtime


def configure_job_runtime(runtime: JobRuntime) -> JobRuntime:
    """替换全局 JobRuntime，供测试隔离使用。"""

    global _job_runtime
    with _runtime_lock:
        _job_runtime = runtime
        return runtime


def reset_job_runtime() -> None:
    """停止并清空全局 JobRuntime，供测试清理。"""

    global _job_runtime
    with _runtime_lock:
        runtime = _job_runtime
        _job_runtime = None
    if runtime is not None:
        runtime.stop()
