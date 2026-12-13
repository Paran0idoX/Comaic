"""参考图正向提示词直出 Agent：按实体类型、格式与语言单次调用直出各视角正向提示词。"""

from __future__ import annotations

import json
import logging
from typing import Any

from langchain_core.messages import HumanMessage

from backend.agents.agent_factory import create_structured_agent
from backend.agents.structured_output import ainvoke_structured_with_retries
from backend.models.enums import (
    ImagePromptType,
    ResolvedOutputLanguage,
    VisualEntityType,
)
from backend.models.reference_prompt import (
    CharacterReferencePromptsOutput,
    PropReferencePromptOutput,
    SceneReferencePromptOutput,
)
from backend.utils.output_language import (
    append_output_language_protocol,
    coerce_resolved_output_language,
)
from backend.utils.prompt_loader import PromptLoader


logger = logging.getLogger(__name__)
MAX_REFERENCE_PROMPT_LENGTH = 30_000

_RESPONSE_MODELS = {
    VisualEntityType.CHARACTER: CharacterReferencePromptsOutput,
    VisualEntityType.SCENE: SceneReferencePromptOutput,
    VisualEntityType.PROP: PropReferencePromptOutput,
}

_FORMAT_GUIDANCE = {
    ImagePromptType.NATURAL_LANGUAGE: "natural_language（自然语言描述段落，流畅具体，不使用标签堆砌）",
    ImagePromptType.TAG: "tag（逗号分隔的精炼视觉标签短语，不含长句）",
    ImagePromptType.HYBRID: "hybrid（第一段为自然语言描述，换行后附一行逗号分隔的核心视觉标签）",
}


class ReferencePromptAgent:
    """根据实体设定、目标 prompt_type 与输出语言，直接产出可编辑的各视角正向参考图提示词。"""

    def __init__(
        self,
        *,
        llm: Any | None = None,
        llm_config: Any | None = None,
        prompt_name: str = "reference_prompt_generation_prompt.md",
        system_prompt: str | None = None,
        max_structured_retries: int = 3,
        output_language: ResolvedOutputLanguage | str = ResolvedOutputLanguage.CHINESE,
    ) -> None:
        self.llm = llm if llm is not None else self._build_llm(llm_config)
        self.output_language = coerce_resolved_output_language(output_language)
        self.max_structured_retries = max_structured_retries
        base_prompt = (
            system_prompt
            if system_prompt is not None
            else PromptLoader.load_system(prompt_name)
        )
        self.prompt = append_output_language_protocol(
            base_prompt,
            language=self.output_language,
            scope="reference_prompt",
        )

    async def generate(
        self,
        *,
        entity_type: VisualEntityType,
        source_fields: dict[str, Any],
        prompt_type: ImagePromptType,
    ) -> dict[str, str]:
        """单次结构化调用生成指定实体全部标准视角的正向提示词字典。"""

        response_model = _RESPONSE_MODELS[entity_type]
        agent = create_structured_agent(
            model=self.llm,
            system_prompt=self.prompt,
            response_model=response_model,
            name=f"reference_prompt_agent_{entity_type.value}",
        )
        payload = {
            "entity_type": entity_type.value,
            "prompt_type": prompt_type.value,
            "prompt_format_guidance": _FORMAT_GUIDANCE[prompt_type],
            "output_language": self.output_language.value,
            "source": source_fields,
        }
        result = await ainvoke_structured_with_retries(
            agent,
            messages=[HumanMessage(content=json.dumps(payload, ensure_ascii=False, indent=2))],
            response_model=response_model,
            operation=f"reference_prompt_{entity_type.value}",
            max_retries=self.max_structured_retries,
            validator=self._validate_output,
        )
        dumped = result.model_dump()
        prompts = {key: str(value).strip() for key, value in dumped.items()}
        logger.info(
            "ReferencePromptAgent generated entity_type=%s prompt_type=%s views=%s",
            entity_type.value,
            prompt_type.value,
            sorted(prompts.keys()),
        )
        return prompts

    @staticmethod
    def _validate_output(response: Any) -> None:
        dumped = response.model_dump()
        for role, text in dumped.items():
            cleaned = str(text or "").strip()
            if not cleaned:
                raise ValueError(f"reference prompt for {role} cannot be empty")
            if len(cleaned) > MAX_REFERENCE_PROMPT_LENGTH:
                raise ValueError(f"reference prompt for {role} exceeds max length")

    @staticmethod
    def _build_llm(llm_config: Any | None) -> Any:
        from backend.llm_clients.factory import create_chat_model

        if llm_config is None:
            raise ValueError("ReferencePromptAgent requires either llm or llm_config.")
        return create_chat_model(llm_config)
