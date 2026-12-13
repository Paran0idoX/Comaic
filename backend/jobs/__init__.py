"""统一后台 Job 框架：持久化队列、通道隔离执行、租约对账与可重放事件流。"""

from backend.jobs.context import JobCancelledError, JobContext
from backend.jobs.models import BackgroundJob, JobEvent, make_active_key
from backend.jobs.notifier import EventNotifier, InMemoryEventNotifier
from backend.jobs.registry import JobHandler, JobRegistry, JobRunOutcome
from backend.jobs.repository import JobRepository
from backend.jobs.runner import (
    JobRuntime,
    LaneRunner,
    build_default_registry,
    configure_job_runtime,
    get_job_runtime,
    reset_job_runtime,
)

__all__ = [
    "BackgroundJob",
    "EventNotifier",
    "InMemoryEventNotifier",
    "JobCancelledError",
    "JobContext",
    "JobEvent",
    "JobHandler",
    "JobRegistry",
    "JobRepository",
    "JobRunOutcome",
    "JobRuntime",
    "LaneRunner",
    "build_default_registry",
    "configure_job_runtime",
    "get_job_runtime",
    "make_active_key",
    "reset_job_runtime",
]
