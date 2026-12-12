"""内置后台 Job Handler 注册入口。"""

from __future__ import annotations

from backend.jobs.handlers.consistency_evaluation import ConsistencyEvaluationHandler
from backend.jobs.handlers.reference_generation import ReferenceGenerationHandler
from backend.jobs.registry import JobRegistry


def register_builtin_handlers(registry: JobRegistry) -> None:
    """把已迁移的业务任务处理器注册到默认 JobRegistry。"""

    registry.register(ReferenceGenerationHandler())
    registry.register(ConsistencyEvaluationHandler())


__all__ = [
    "ConsistencyEvaluationHandler",
    "ReferenceGenerationHandler",
    "register_builtin_handlers",
]
