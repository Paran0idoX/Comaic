"""内置后台 Job Handler 注册入口。"""

from __future__ import annotations

from backend.jobs.handlers.character_extraction import CharacterExtractionHandler
from backend.jobs.handlers.consistency_evaluation import ConsistencyEvaluationHandler
from backend.jobs.handlers.image_generation import ImageGenerationHandler
from backend.jobs.handlers.image_spec_compile import ImageSpecCompileHandler
from backend.jobs.handlers.reference_generation import ReferenceGenerationHandler
from backend.jobs.handlers.reference_prompt_batch import ReferencePromptBatchHandler
from backend.jobs.handlers.script_planning import ScriptPlanningHandler
from backend.jobs.handlers.script_review import ScriptReviewHandler
from backend.jobs.handlers.script_writing import ScriptWritingHandler
from backend.jobs.registry import JobRegistry


def register_builtin_handlers(registry: JobRegistry) -> None:
    """把全部内置业务任务处理器注册到默认 JobRegistry。"""

    registry.register(CharacterExtractionHandler())
    registry.register(ScriptPlanningHandler())
    registry.register(ScriptWritingHandler())
    registry.register(ScriptReviewHandler())
    registry.register(ReferencePromptBatchHandler())
    registry.register(ImageSpecCompileHandler())
    registry.register(ReferenceGenerationHandler())
    registry.register(ImageGenerationHandler())
    registry.register(ConsistencyEvaluationHandler())


__all__ = [
    "CharacterExtractionHandler",
    "ConsistencyEvaluationHandler",
    "ImageGenerationHandler",
    "ImageSpecCompileHandler",
    "ReferenceGenerationHandler",
    "ReferencePromptBatchHandler",
    "ScriptPlanningHandler",
    "ScriptReviewHandler",
    "ScriptWritingHandler",
    "register_builtin_handlers",
]
