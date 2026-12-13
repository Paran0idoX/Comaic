"""JobHandler 协议与 JobKind -> JobHandler 注册表。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol

from sqlalchemy.orm import Session

from backend.jobs.context import JobContext
from backend.jobs.models import BackgroundJob
from backend.models.enums import JobKind, JobLane, JobStatus


@dataclass(frozen=True, slots=True)
class JobRunOutcome:
    """Handler 执行结束时返回的终态描述；终态落库由 Runner 持 run_token 统一完成。"""

    status: JobStatus
    error_code: str | None = None
    error_params: dict[str, Any] = field(default_factory=dict)
    result: dict[str, Any] = field(default_factory=dict)


class JobHandler(Protocol):
    """单类后台任务的编排接口：业务逻辑保留在 Service 中，handler 负责生命周期同步。"""

    kind: JobKind
    lane: JobLane

    def on_start(self, session: Session, job: BackgroundJob) -> None:
        """Job 认领进入 running 时同步业务任务表状态。"""
        ...

    async def run(self, ctx: JobContext) -> JobRunOutcome | None:
        """执行核心业务流程，通过 ctx.db/ctx.emit/ctx.cancel_token 协作。"""
        ...

    def on_finish(
        self,
        session: Session,
        job: BackgroundJob,
        status: JobStatus,
        *,
        error_code: str | None = None,
        error_params: dict[str, Any] | None = None,
    ) -> None:
        """Job 到达终态（succeeded/failed/suspended）时同步业务任务表状态。"""
        ...

    def reconcile_interrupted(self, session: Session, job: BackgroundJob) -> None:
        """租约超时对账把 Job 转为 suspended 时同步业务任务表状态。"""
        ...


class JobRegistry:
    """维护 JobKind 到 JobHandler 的显式映射。"""

    def __init__(self) -> None:
        self._handlers: dict[JobKind, JobHandler] = {}

    def register(self, handler: JobHandler, *, overwrite: bool = False) -> None:
        if handler.kind in self._handlers and not overwrite:
            raise ValueError(f"Handler already registered for job kind: {handler.kind.value}")
        self._handlers[handler.kind] = handler

    def get(self, kind: JobKind) -> JobHandler | None:
        return self._handlers.get(kind)

    def has(self, kind: JobKind) -> bool:
        return kind in self._handlers

    def handlers(self) -> dict[JobKind, JobHandler]:
        return dict(self._handlers)
