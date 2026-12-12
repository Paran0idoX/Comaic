"""后台 Job 执行上下文：隔离短会话数据库访问、事件追加、取消信号与对象存储。"""

from __future__ import annotations

import asyncio
from copy import deepcopy
from typing import Any, Callable, TypeVar

from sqlalchemy.orm import Session, sessionmaker

from backend.jobs.notifier import EventNotifier
from backend.jobs.repository import JobRepository
from backend.models.enums import JobKind, JobLane
from backend.storage.base import ObjectStore


T = TypeVar("T")


class JobCancelledError(Exception):
    """后台任务收到用户暂停或租约失效信号时主动中止执行的受控异常。"""


class JobContext:
    """注入到 JobHandler.run() 的运行上下文；禁止跨协程共享 SQLAlchemy Session。"""

    def __init__(
        self,
        *,
        job_id: int,
        kind: JobKind,
        lane: JobLane,
        project_id: int | None,
        target_type: str,
        target_id: int,
        params: dict[str, Any],
        run_token: str,
        cancel_token: asyncio.Event,
        session_factory: sessionmaker[Session],
        notifier: EventNotifier,
        store: ObjectStore,
    ) -> None:
        self.job_id = job_id
        self.kind = kind
        self.lane = lane
        self.project_id = project_id
        self.target_type = target_type
        self.target_id = target_id
        self.params = deepcopy(params)
        self.run_token = run_token
        self.cancel_token = cancel_token
        self.store = store
        self._session_factory = session_factory
        self._notifier = notifier

    @property
    def is_cancelled(self) -> bool:
        """当前任务是否已收到暂停请求或租约失效通知。"""

        return self.cancel_token.is_set()

    def raise_if_cancelled(self) -> None:
        """若已取消则抛出受控异常，供 handler 在安全检查点提前退出。"""

        if self.cancel_token.is_set():
            raise JobCancelledError(f"Job {self.job_id} was cancelled")

    async def db(self, fn: Callable[[Session], T]) -> T:
        """在工作线程中打开独立短会话执行数据库读写；回调应只返回不可变快照或基础值。"""

        def _execute() -> T:
            with self._session_factory() as session:
                try:
                    return fn(session)
                except Exception:
                    session.rollback()
                    raise

        return await asyncio.to_thread(_execute)

    async def emit(self, event_type: str, data: dict[str, Any]) -> int:
        """把结构化事件持久化到 job_event 并唤醒订阅者；payload 仅存结构化数据与错误码。"""

        payload = deepcopy(data)

        def _append(session: Session) -> int:
            event = JobRepository(session).append_event(
                self.job_id,
                event_type=event_type,
                data=payload,
                commit=True,
            )
            return event.seq

        seq = await self.db(_append)
        self._notifier.notify(self.job_id)
        return seq

    async def progress(self, data: dict[str, Any]) -> int:
        """推送标准 progress 事件。"""

        return await self.emit("progress", data)
