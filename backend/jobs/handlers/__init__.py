"""内置后台 Job Handler 注册入口。"""

from __future__ import annotations

from backend.jobs.handlers.consistency_evaluation import ConsistencyEvaluationHandler
from backend.jobs.handlers.image_generation import ImageGenerationHandler
from backend.jobs.handlers.image_spec_compile import ImageSpecCompileHandler
from backend.jobs.handlers.outline_snapshot import OutlineSnapshotHandler
from backend.jobs.handlers.reference_generation import ReferenceGenerationHandler
from backend.jobs.handlers.reference_prompt_batch import ReferencePromptBatchHandler
from backend.jobs.handlers.script_generation import ScriptGenerationHandler
from backend.jobs.handlers.script_review import ScriptReviewHandler
from backend.jobs.registry import JobRegistry


def register_builtin_handlers(registry: JobRegistry) -> None:
    """把全部内置业务任务处理器注册到默认 JobRegistry。"""

    registry.register(ReferenceGenerationHandler())
    registry.register(ReferencePromptBatchHandler())
    registry.register(ConsistencyEvaluationHandler())
    registry.register(ImageSpecCompileHandler())
    registry.register(ImageGenerationHandler())
    registry.register(ScriptGenerationHandler())
    registry.register(ScriptReviewHandler())
    registry.register(OutlineSnapshotHandler())


__all__ = [
    "ConsistencyEvaluationHandler",
    "ImageGenerationHandler",
    "ImageSpecCompileHandler",
    "OutlineSnapshotHandler",
    "ReferenceGenerationHandler",
    "ReferencePromptBatchHandler",
    "ScriptGenerationHandler",
    "ScriptReviewHandler",
    "register_builtin_handlers",
]
