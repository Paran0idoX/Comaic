"""生图阶段统一负向词解析：漫画出图与参考图出图共用全局负向词预设与本次临时覆盖。"""

from __future__ import annotations

from sqlalchemy.orm import Session

from backend.i18n.errors import AppError
from backend.models.comic import ImageGenerationToolPreset, ImagePromptPreset
from backend.models.enums import ImageGenerationProvider, ImagePromptPresetKind, ImagePromptType
from backend.repositories.image_spec_repository import ImageSpecRepository
from backend.services.workflow_compiler import parse_bindings

MAX_NEGATIVE_PROMPT_LENGTH = 8000


def supports_negative_prompt(tool: ImageGenerationToolPreset | None) -> bool:
    """判断生图工具是否声明了负向词消费入口（CFG=1 工作流或无负向字段的外部 API 返回 False）。"""

    if tool is None:
        return True
    if tool.provider == ImageGenerationProvider.COMFYUI:
        return any(
            binding.source == "prompt.negative"
            for binding in parse_bindings(tool.bindings).bindings
        )
    return bool((tool.negative_prompt_field_name or "").strip())


def render_negative_preset_for_prompt_type(
    preset: ImagePromptPreset | None,
    prompt_type: ImagePromptType,
) -> str:
    """按目标工具的 prompt_type 从负向词预设提取对应文本。"""

    if preset is None:
        return ""
    tag_text = (preset.tag_content or "").strip()
    natural_text = (preset.natural_language_content or "").strip()
    if prompt_type == ImagePromptType.TAG:
        return tag_text
    if prompt_type == ImagePromptType.NATURAL_LANGUAGE:
        return natural_text
    # HYBRID：自然语言与标签换行拼接，保留非空部分
    parts = [part for part in (natural_text, tag_text) if part]
    return "\n".join(parts)


def resolve_unified_negative_prompt(
    session: Session,
    *,
    prompt_type: ImagePromptType,
    negative_prompt: str | None = None,
    negative_prompt_preset_id: int | None = None,
    tool: ImageGenerationToolPreset | None = None,
) -> tuple[int | None, str]:
    """解析本次生图使用的负向词。

    - negative_prompt 不为 None（含空字符串 ""）：直接采用本次提交的覆盖文本（清空即本次不发负向词），
      仅作用于本次任务，不改写全局预设。
    - negative_prompt 为 None 且工具不消费负向词（未绑定 prompt.negative / negative_prompt_field_name）
      且未显式指定预设：返回空串，避免给 CFG=1 等工具制造误导性降级警告。
    - 其余情况：按 negative_prompt_preset_id 或全局默认 ImagePromptPreset(kind=NEGATIVE_PROMPT)
      与当前工具的 prompt_type 解析。
    """

    repo = ImageSpecRepository(session)
    preset: ImagePromptPreset | None = None
    if negative_prompt_preset_id is not None:
        preset = repo.get_prompt_preset(negative_prompt_preset_id)
        if preset is None:
            raise AppError("image_spec.preset_not_found", status_code=404)
        if preset.kind != ImagePromptPresetKind.NEGATIVE_PROMPT:
            raise AppError("image_spec.preset_kind_invalid", status_code=400)

    if negative_prompt is not None:
        cleaned = negative_prompt.strip()
        if len(cleaned) > MAX_NEGATIVE_PROMPT_LENGTH:
            raise AppError(
                "common.validation_error",
                status_code=400,
                debug_message="negative_prompt exceeds maximum length",
            )
        return (preset.id if preset is not None else None), cleaned

    if preset is None and tool is not None and not supports_negative_prompt(tool):
        return None, ""

    if preset is None:
        preset = repo.get_default_prompt_preset(ImagePromptPresetKind.NEGATIVE_PROMPT)

    if preset is None:
        return None, ""
    return preset.id, render_negative_preset_for_prompt_type(preset, prompt_type)
