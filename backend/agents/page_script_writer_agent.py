import logging
from typing import Any

from langchain_core.messages import HumanMessage

from backend.agents.agent_factory import create_structured_agent
from backend.agents.script_agent_models import PageScriptWriterResponse
from backend.agents.script_prompt_formatters import (
    format_outline_characters,
    format_pages,
    format_previous_context,
    format_scenes,
    format_section,
    format_section_characters,
)
from backend.agents.structured_output import ainvoke_structured_with_retries
from backend.llm_clients.prompt_cache import active_warmup_gate
from backend.llm_clients.resilience import current_cancel_token
from backend.models.enums import ResolvedOutputLanguage
from backend.utils.output_language import (
    build_output_language_protocol,
    coerce_resolved_output_language,
)
from backend.utils.prompt_loader import PromptLoader
from backend.models.script_review_rules import ScriptReviewRuleSnapshot
from backend.utils.script_review_rule_loader import get_script_review_rule_snapshot, render_script_review_rules


logger = logging.getLogger(__name__)


class PageScriptWriterAgent:
    """分页脚本编写 Agent：只生成当前已锁定分段的页面脚本，不生成视觉设定。"""

    def __init__(
        self,
        *,
        llm: Any | None = None,
        llm_config: Any | None = None,
        prompt_name: str = "script_writer_prompt.md",
        max_structured_retries: int = 3,
        rules_snapshot: ScriptReviewRuleSnapshot | None = None,
        output_language: ResolvedOutputLanguage | str = ResolvedOutputLanguage.CHINESE,
    ):
        """初始化页面脚本编写 Agent；输出由 response_format 约束为 pages。"""

        self.llm = llm if llm is not None else self._build_llm(llm_config)
        self.output_language = coerce_resolved_output_language(output_language)
        self.rules_snapshot = rules_snapshot if rules_snapshot is not None else get_script_review_rule_snapshot()
        self.max_structured_retries = max_structured_retries
        self.prompt = "\n\n".join([
            PromptLoader.load_system(prompt_name),
            PromptLoader.load("script_visual_context_protocol.md"),
            render_script_review_rules(self.rules_snapshot),
            build_output_language_protocol(self.output_language, scope="script_writer"),
        ])
        logger.info("Initializing PageScriptWriterAgent prompt=%s", prompt_name)
        self._agent = create_structured_agent(
            model=self.llm,
            system_prompt=self.prompt,
            response_model=PageScriptWriterResponse,
            name="page_script_writer_agent",
        )

    async def generate_page(
        self,
        *,
        outline: str,
        total_pages: int,
        current_section: dict,
        target_page_no: int,
        section_scenes: list[dict],
        section_characters: list[dict],
        previous_context: dict,
        outline_characters: list[dict],
        user_requirement: str = "",
        feedback: str = "",
        is_revision: bool = False,
        current_pages: list[dict] | None = None,
    ) -> list[dict]:
        """生成或修订单页脚本；调用方负责页码、引用和落库校验。"""

        logger.info(
            "PageScriptWriterAgent page generation started section_no=%s page_no=%s is_revision=%s feedback_chars=%s",
            current_section.get("section_no"),
            target_page_no,
            is_revision,
            len(feedback),
        )
        async def _invoke_page():
            return await ainvoke_structured_with_retries(
                self._agent,
                messages=[
                    HumanMessage(
                        content=self._build_section_input(
                            outline=outline,
                            total_pages=total_pages,
                            current_section=current_section,
                            target_page_no=target_page_no,
                            section_scenes=section_scenes,
                            section_characters=section_characters,
                            previous_context=previous_context,
                            outline_characters=outline_characters,
                            user_requirement=user_requirement,
                            feedback=feedback,
                            is_revision=is_revision,
                            current_pages=current_pages or [],
                        )
                    )
                ],
                response_model=PageScriptWriterResponse,
                operation=f"page_script_writer_section_{current_section.get('section_no')}",
                max_retries=self.max_structured_retries,
                validator=lambda value: self._validate_response(
                    value, require_conditions=bool(section_scenes)
                ),
            )

        warmup_gate = active_warmup_gate()
        if warmup_gate is not None:
            async with warmup_gate.enter(current_cancel_token()):
                response = await _invoke_page()
        else:
            response = await _invoke_page()
        pages = [page.model_dump() for page in response.pages]
        logger.info(
            "PageScriptWriterAgent page generation completed section_no=%s page_no=%s page_count=%s",
            current_section.get("section_no"),
            target_page_no,
            len(pages),
        )
        return pages

    @staticmethod
    def _validate_response(response: PageScriptWriterResponse, *, require_conditions: bool = False) -> None:
        """页面编写至少需要返回一页；具体页码范围由 Service 做权威校验。"""

        if not response.pages:
            raise ValueError("PageScriptWriterAgent structured_response contains no pages.")
        if require_conditions and any(page.scene_conditions is None for page in response.pages):
            raise ValueError("New page scripts must include scene_conditions.")

    @staticmethod
    def _build_section_input(
        *,
        outline: str,
        total_pages: int,
        current_section: dict,
        target_page_no: int,
        section_scenes: list[dict],
        section_characters: list[dict],
        previous_context: dict,
        outline_characters: list[dict],
        user_requirement: str,
        feedback: str,
        is_revision: bool,
        current_pages: list[dict],
    ) -> str:
        """构造单页脚本输入；用自然语言说明替代原始 JSON。"""

        allowed_scene_keys = [
            str(scene.get("scene_key", "")).strip()
            for scene in section_scenes
            if isinstance(scene, dict) and str(scene.get("scene_key", "")).strip()
        ]
        allowed_character_keys = [
            str(character.get("character_key", "")).strip()
            for character in section_characters
            if isinstance(character, dict)
            and str(character.get("character_key", "")).strip()
        ]

        if is_revision:
            mode_text = "监督修订：只输出当前目标页的修订稿。"
            current_pages_text = (
                format_pages(current_pages)
                if current_pages
                else "没有可用的最近页面上下文。"
            )
        else:
            mode_text = "逐页生成：只输出当前目标页。"
            current_pages_text = (
                format_pages(current_pages)
                if current_pages
                else "当前分段还没有已生成的前序页面。"
            )

        # 按稳定性从高到低排布：全剧本共享前缀 -> 段内共享设定 -> 逐页变动字段，最大化服务端前缀缓存命中。
        return "\n\n".join(
            [
                "任务模式：batch_single_page",
                f"总页数：{total_pages}",
                "用户补充要求：",
                user_requirement or "无",
                "漫画大纲：",
                outline,
                "大纲阶段已确认的角色基准设定：",
                format_outline_characters(outline_characters),
                "先前已完成分段上下文：",
                format_previous_context(previous_context),
                "当前需要生成的已锁定分段：",
                format_section(current_section),
                "当前分段可引用的中心化场景设定：",
                format_scenes(section_scenes),
                "当前分段可引用的角色细化设定：",
                format_section_characters(section_characters),
                "本页 scene_key 允许值（只能逐字复制其中一个）："
                + ("、".join(allowed_scene_keys) or "无"),
                "本页 character_keys 允许值（只能逐字复制，或无角色时返回空数组）："
                + ("、".join(allowed_character_keys) or "无"),
                "当前分段最近页面上下文（最多 5 页，用于当前页衔接参考，禁止重复输出这些页面）：",
                current_pages_text,
                f"当前模式：{mode_text}",
                f"本次唯一允许输出页码：{target_page_no}",
                "上一次校验或监督反馈：",
                feedback or "无",
            ]
        )

    @staticmethod
    def _build_llm(llm_config: Any | None) -> Any:
        """按调用方注入的配置快照创建脚本生成 ChatModel。"""

        from backend.llm_clients.factory import create_chat_model

        if llm_config is None:
            raise ValueError("PageScriptWriterAgent requires either llm or llm_config.")
        return create_chat_model(llm_config)
