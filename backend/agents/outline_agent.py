from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
import logging
from typing import Any

from langchain.agents import create_agent
from langchain_core.messages import AIMessage, AIMessageChunk, BaseMessage, HumanMessage
from langchain_core.tools import StructuredTool

from backend.agents.ask_user import (
    ASK_USER_TOOL_NAME,
    AskUserQuestionInput,
    AskUserToolInput,
    build_ask_user_payload,
    encode_ask_user_tool_message,
    extract_pending_ask_from_messages,
)
from backend.agents.outline_update_agent import OutlineUpdateAgent
from backend.db.checkpointer import open_checkpointer, repair_dangling_tool_calls
from backend.llm_clients.factory import LLMConfigInput, create_chat_model
from backend.models.enums import ResolvedOutputLanguage
from backend.utils.output_language import (
    append_output_language_protocol,
    coerce_resolved_output_language,
)
from backend.utils.prompt_loader import PromptLoader


USER_PROMPT_START = "<user_prompt>"
USER_PROMPT_END = "</user_prompt>"
logger = logging.getLogger(__name__)


class OutlineAgent:
    """大纲主 Agent：负责对话，并按需调用子 Agent 更新大纲。"""

    def __init__(
        self,
        *,
        llm: Any | None = None,
        llm_config: LLMConfigInput | None = None,
        checkpointer: Any | None = None,
        checkpointer_factory: Callable[[], AbstractAsyncContextManager[Any]] | None = None,
        checkpoint_database_url: str | None = None,
        conversation_prompt_name: str = "outline_conversation_prompt.md",
        output_language: ResolvedOutputLanguage | str = ResolvedOutputLanguage.CHINESE,
    ):
        """初始化 Agent 配置；checkpointer 由外部或工厂注入，不硬编码本地路径。"""

        self.llm = llm if llm is not None else self._build_llm(llm_config)
        self.output_language = coerce_resolved_output_language(output_language)
        self._current_output_language = self.output_language
        self._injected_checkpointer = checkpointer
        self._checkpointer_factory = checkpointer_factory or (
            lambda: open_checkpointer(checkpoint_database_url)
        )
        logger.info("Initializing OutlineAgent")
        self.conversation_prompt = PromptLoader.load_system(conversation_prompt_name)
        self._memory_context: AbstractAsyncContextManager[Any] | None = None
        self._checkpointer: Any | None = None
        self._agent = None
        self._tools = []
        self._current_outline = ""
        self._current_characters: list[dict[str, Any]] = []
        self._current_user_prompt = ""
        self._last_updated_outline: str | None = None
        self._last_ask_user: dict[str, Any] | None = None
        self._inside_update_tool = False

    async def __aenter__(self) -> "OutlineAgent":
        """打开注入或工厂创建的 checkpointer，并基于 create_agent 构建可对话 Agent。"""

        if self._injected_checkpointer is not None:
            self._checkpointer = self._injected_checkpointer
        else:
            self._memory_context = self._checkpointer_factory()
            self._checkpointer = await self._memory_context.__aenter__()
        self._tools = [
            StructuredTool.from_function(
                coroutine=self._update_outline_tool,
                name="update_outline",
                description=(
                    "当用户提供新设定、修改、确认或纠偏，会改变漫画大纲时调用。"
                    "输入 update_reason，说明为什么需要更新以及本轮要改什么。"
                ),
            ),
            StructuredTool.from_function(
                coroutine=self._ask_user_tool,
                name=ASK_USER_TOOL_NAME,
                args_schema=AskUserToolInput,
                description=(
                    "当信息不足、需要向用户确认 1 到 3 个关键创作方向（题材基调、主角动机、核心冲突、预期篇幅或结局方向）时调用。"
                    "为每个问题提供 2 到 5 个具体且有区分度的选项，可标注 recommended 推荐项或开启 multi_select 多选。"
                    "用户会看到交互式问答卡片并点选作答，因此调用后只需用一句简短自然的话引导用户作答，不要重复罗列选项。"
                ),
            ),
        ]
        self._agent = self._create_agent()
        logger.info("OutlineAgent ready tools=%s", [tool.name for tool in self._tools])
        return self

    async def __aexit__(self, exc_type, exc_value, traceback) -> None:
        """退出上下文时关闭由工厂打开的 checkpointer 连接。"""

        if self._memory_context is not None:
            await self._memory_context.__aexit__(exc_type, exc_value, traceback)
            self._memory_context = None
        logger.info("OutlineAgent checkpoint closed")

    async def chat(
        self,
        *,
        thread_id: str,
        user_message: str,
        current_outline: str = "",
        current_characters: list[dict[str, Any]] | None = None,
        output_language: ResolvedOutputLanguage | str | None = None,
    ) -> AsyncIterator[str]:
        """继续大纲讨论，并以 token/chunk 的形式流式返回回复。"""

        self._current_outline = current_outline
        self._current_characters = list(current_characters or [])
        self._current_user_prompt = user_message
        self._current_output_language = (
            coerce_resolved_output_language(output_language)
            if output_language is not None
            else self.output_language
        )
        self._last_updated_outline = None
        self._last_ask_user = None
        logger.info(
            "OutlineAgent chat started thread_id=%s user_message_chars=%s current_outline_chars=%s character_count=%s output_language=%s",
            thread_id,
            len(user_message),
            len(current_outline),
            len(self._current_characters),
            self._current_output_language.value,
        )
        # 当前大纲、项目角色基准与输出语言作为本轮临时 system context 注入，不写入 checkpoint。
        self._agent = self._create_agent(
            current_outline=current_outline,
            current_characters=self._current_characters,
            output_language=self._current_output_language,
        )

        chunk_count = 0
        async for chunk in self._stream(thread_id=thread_id, user_message=user_message):
            chunk_count += 1
            yield chunk
        logger.info(
            "OutlineAgent chat completed thread_id=%s chunks=%s outline_updated=%s",
            thread_id,
            chunk_count,
            self._last_updated_outline is not None,
        )

    def consume_updated_outline(self) -> str | None:
        """取出本轮子 Agent 生成的大纲；取出后清空，避免跨轮误用。"""

        updated_outline = self._last_updated_outline
        self._last_updated_outline = None
        logger.info("OutlineAgent consumed updated outline present=%s", updated_outline is not None)
        return updated_outline

    def consume_ask_user(self) -> dict[str, Any] | None:
        """取出本轮向用户展示的结构化问答卡片；取出后清空，避免跨轮误用。"""

        pending_ask = self._last_ask_user
        self._last_ask_user = None
        logger.info("OutlineAgent consumed ask_user card present=%s", pending_ask is not None)
        return pending_ask

    def _create_agent(
        self,
        *,
        current_outline: str = "",
        current_characters: list[dict[str, Any]] | None = None,
        output_language: ResolvedOutputLanguage | None = None,
    ):
        """创建主 Agent；当前大纲、角色基准与输出语言只作为临时 system prompt 上下文传入。"""

        self._ensure_checkpointer_ready()
        resolved_language = output_language or self._current_output_language
        system_prompt = self.conversation_prompt
        if current_outline:
            system_prompt = (
                f"{system_prompt}\n\n"
                "当前大纲如下，请结合本轮用户输入判断是否需要调用 update_outline：\n"
                f"{current_outline}"
            )
        else:
            system_prompt = (
                f"{system_prompt}\n\n"
                "当前大纲：暂无。请结合本轮用户输入判断是否需要调用 update_outline 创建第一版阶段性大纲。"
            )
        if current_characters:
            character_lines = [
                f"- {item.get('name', '')} ({item.get('character_key', '')})："
                f"{item.get('role', '')}；样貌：{item.get('appearance', '')}"
                for item in current_characters
            ]
            system_prompt = (
                f"{system_prompt}\n\n"
                "项目当前已维护的角色基准设定（可能包含用户手工修改，更新大纲时请尊重这些设定，不要擅自改名或推翻）：\n"
                + "\n".join(character_lines)
            )
        system_prompt = append_output_language_protocol(
            system_prompt,
            language=resolved_language,
            scope="outline_conversation",
        )
        return create_agent(
            model=self.llm,
            tools=self._tools,
            system_prompt=system_prompt,
            checkpointer=self._checkpointer,
            name="outline_agent",
        )

    async def get_conversation_messages(self, *, thread_id: str) -> list[dict[str, str]]:
        """读取 checkpoint 中的历史对话，供前端重新进入页面时恢复聊天记录。"""

        self._ensure_ready()
        logger.info("OutlineAgent loading conversation messages thread_id=%s", thread_id)
        messages = await self._get_thread_messages(thread_id=thread_id)
        conversation_messages = self._conversation_messages(messages)
        logger.info(
            "OutlineAgent loaded conversation messages thread_id=%s count=%s",
            thread_id,
            len(conversation_messages),
        )
        return conversation_messages

    @classmethod
    async def load_conversation_messages(
        cls,
        *,
        thread_id: str,
        checkpoint_database_url: str | None = None,
        checkpointer_factory: Callable[[], AbstractAsyncContextManager[Any]] | None = None,
    ) -> list[dict[str, str]]:
        """不创建 LLM Agent，直接通过 checkpointer 工厂读取对话记忆，避免要求 API Key。"""

        factory = checkpointer_factory or (lambda: open_checkpointer(checkpoint_database_url))
        logger.info("Loading OutlineAgent checkpoint messages thread_id=%s", thread_id)
        async with factory() as checkpointer:
            checkpoint = await checkpointer.aget(
                {"configurable": {"thread_id": thread_id}},
            )

        channel_values = checkpoint.get("channel_values", {}) if checkpoint else {}
        raw_messages = channel_values.get("messages", []) if isinstance(channel_values, dict) else []
        messages = [message for message in raw_messages if isinstance(message, BaseMessage)]
        conversation_messages = cls._conversation_messages(messages)
        logger.info(
            "Loaded OutlineAgent checkpoint messages thread_id=%s count=%s",
            thread_id,
            len(conversation_messages),
        )
        return conversation_messages

    @classmethod
    async def load_pending_ask_user(
        cls,
        *,
        thread_id: str,
        checkpoint_database_url: str | None = None,
        checkpointer_factory: Callable[[], AbstractAsyncContextManager[Any]] | None = None,
    ) -> dict[str, Any] | None:
        """从 checkpoint 恢复尚未回答的结构化问答卡片；若之后已有新用户消息则返回 None。"""

        factory = checkpointer_factory or (lambda: open_checkpointer(checkpoint_database_url))
        async with factory() as checkpointer:
            checkpoint = await checkpointer.aget(
                {"configurable": {"thread_id": thread_id}},
            )
        channel_values = checkpoint.get("channel_values", {}) if checkpoint else {}
        raw_messages = channel_values.get("messages", []) if isinstance(channel_values, dict) else []
        messages = [message for message in raw_messages if isinstance(message, BaseMessage)]
        return extract_pending_ask_from_messages(messages)

    @classmethod
    def _conversation_messages(cls, messages: list[BaseMessage]) -> list[dict[str, str]]:
        """把 checkpoint 消息过滤为前端需要的 user/agent 文本。"""

        conversation_messages = []
        for message in messages:
            if isinstance(message, HumanMessage):
                role = "user"
            elif isinstance(message, AIMessage):
                role = "agent"
            else:
                continue

            content = cls._message_text(message).strip()
            if content:
                conversation_messages.append(
                    {
                        **({"message_id": str(message.id)} if message.id else {}),
                        "role": role,
                        "content": cls._display_message_text(message),
                    }
                )
        return conversation_messages

    async def _update_outline_tool(self, update_reason: str) -> str:
        """主 Agent 调用的本地工具：委托子 Agent 生成新大纲，但不直接落库。"""

        logger.info(
            "OutlineAgent update_outline tool called reason_chars=%s current_outline_chars=%s",
            len(update_reason),
            len(self._current_outline),
        )
        messages = []
        if self._current_user_prompt:
            messages.append(HumanMessage(content=self._current_user_prompt))
        conversation_context = self._format_messages(messages)
        update_agent = OutlineUpdateAgent(
            llm=self.llm,
            output_language=self._current_output_language,
        )
        # 屏蔽子 Agent 的流式事件，避免大纲正文直接透传到主对话聊天气泡中。
        self._inside_update_tool = True
        try:
            updated_outline = await update_agent.update_outline(
                current_outline=self._current_outline,
                user_prompt=self._current_user_prompt,
                update_reason=update_reason,
                conversation_context=conversation_context,
            )
        finally:
            self._inside_update_tool = False
        self._last_updated_outline = updated_outline
        logger.info("OutlineAgent update_outline tool completed outline_chars=%s", len(updated_outline))
        if self._current_output_language == ResolvedOutputLanguage.ENGLISH:
            return (
                "Outline updated. Briefly and naturally tell the user in English that you have "
                "updated the outline based on this turn without repeating the full outline."
            )
        return "大纲已更新。请用简短自然的话告诉用户你已经根据本轮信息整理了大纲，不要复述完整大纲。"

    async def _ask_user_tool(
        self,
        questions: list[AskUserQuestionInput],
    ) -> str:
        """主 Agent 调用的本地工具：生成结构化问答卡片并指示模型简短结束本轮。"""

        ask_payload = build_ask_user_payload(questions)
        self._last_ask_user = ask_payload
        logger.info(
            "OutlineAgent ask_user tool called ask_id=%s question_count=%s",
            ask_payload["ask_id"],
            len(ask_payload["questions"]),
        )
        return encode_ask_user_tool_message(
            ask_payload,
            language=self._current_output_language,
        )

    async def clear_thread(self, *, thread_id: str) -> None:
        """清空指定会话的短期记忆，通常用于重新开始大纲讨论。"""

        self._ensure_ready()
        await self._checkpointer.adelete_thread(thread_id)  # type: ignore[union-attr]

    async def _get_thread_messages(self, *, thread_id: str) -> list[BaseMessage]:
        """从 LangGraph checkpoint 读取某个 thread_id 的消息列表。"""

        self._ensure_ready()
        logger.debug("OutlineAgent reading checkpoint state thread_id=%s", thread_id)
        snapshot = await self._agent.aget_state(  # type: ignore[union-attr]
            config={"configurable": {"thread_id": thread_id}},
        )
        messages = snapshot.values.get("messages", [])
        result = [
            message
            for message in messages
            if isinstance(message, BaseMessage)
        ]
        logger.debug("OutlineAgent checkpoint state loaded thread_id=%s message_count=%s", thread_id, len(result))
        return result

    async def _repair_dangling_tool_calls(self, *, thread_id: str) -> int:
        """委托通用 checkpointer 自愈函数清理未闭合的 tool_calls。"""

        self._ensure_ready()
        return await repair_dangling_tool_calls(self._agent, thread_id=thread_id)

    async def _invoke(self, *, thread_id: str, user_message: str) -> str:
        """调用底层 create_agent，并用 thread_id 选择对应的会话记忆。"""

        self._ensure_ready()
        await self._repair_dangling_tool_calls(thread_id=thread_id)
        logger.info("OutlineAgent invoke started thread_id=%s user_message_chars=%s", thread_id, len(user_message))
        result = await self._agent.ainvoke(  # type: ignore[union-attr]
            {"messages": [HumanMessage(content=user_message)]},
            # LangGraph checkpoint 用 thread_id 区分不同用户/项目的对话历史。
            config={"configurable": {"thread_id": thread_id}},
        )
        text = self._last_ai_message(result["messages"])
        logger.info("OutlineAgent invoke completed thread_id=%s response_chars=%s", thread_id, len(text))
        return text

    async def _stream(self, *, thread_id: str, user_message: str) -> AsyncIterator[str]:
        """调用底层 create_agent 的事件流，只向外暴露模型生成文本。"""

        self._ensure_ready()
        await self._repair_dangling_tool_calls(thread_id=thread_id)
        logger.debug("OutlineAgent stream opened thread_id=%s", thread_id)
        async for event in self._agent.astream_events(  # type: ignore[union-attr]
            {"messages": [HumanMessage(content=user_message)]},
            # LangGraph checkpoint 用 thread_id 区分不同用户/项目的对话历史。
            config={"configurable": {"thread_id": thread_id}},
            version="v2",
        ):
            if event.get("event") != "on_chat_model_stream":
                continue
            if self._inside_update_tool:
                continue
            langgraph_node = event.get("metadata", {}).get("langgraph_node")
            if langgraph_node is not None and langgraph_node != "model":
                continue

            chunk = event.get("data", {}).get("chunk")
            text = self._chunk_text(chunk)
            if text:
                yield text
        logger.debug("OutlineAgent stream closed thread_id=%s", thread_id)

    def _ensure_ready(self) -> None:
        """确保 Agent 已经通过 async with 完成初始化。"""

        if self._agent is None or self._checkpointer is None:
            raise RuntimeError("OutlineAgent must be used with 'async with OutlineAgent()'.")

    def _ensure_checkpointer_ready(self) -> None:
        """确保 checkpoint 已打开；创建 Agent 时不要求旧 agent 已存在。"""

        if self._checkpointer is None:
            raise RuntimeError("OutlineAgent must be used with 'async with OutlineAgent()'.")

    @staticmethod
    def _format_messages(messages: list[BaseMessage]) -> str:
        """把会话消息整理成快照 Agent 易读的纯文本上下文。"""

        lines = []
        for message in messages:
            if isinstance(message, HumanMessage):
                role = "用户"
            elif isinstance(message, AIMessage):
                role = "助手"
            else:
                role = message.type
            lines.append(f"{role}: {OutlineAgent._display_message_text(message)}")
        return "\n".join(lines)

    @staticmethod
    def _build_main_agent_input(*, current_outline: str, user_message: str) -> str:
        """把当前大纲和用户输入一起交给主 Agent，同时保留可恢复的用户原文标记。"""

        return "\n\n".join(
            [
                "当前大纲：",
                current_outline or "暂无大纲。",
                "本轮用户输入：",
                f"{USER_PROMPT_START}\n{user_message}\n{USER_PROMPT_END}",
            ]
        )

    @staticmethod
    def _last_ai_message(messages: list[BaseMessage]) -> str:
        """从消息列表末尾找到最近一条 AI 回复。"""

        for message in reversed(messages):
            if isinstance(message, AIMessage):
                # Gemini 可能返回结构化 content，不能直接 str()，否则会把签名等元数据展示给用户。
                return OutlineAgent._message_text(message)
        raise ValueError("OutlineAgent graph returned no AI message.")

    @staticmethod
    def _chunk_text(chunk: Any) -> str:
        """从 LangChain 的流式消息块中提取文本内容。"""

        if not isinstance(chunk, AIMessageChunk):
            return ""
        if isinstance(chunk.content, str):
            return chunk.content
        if isinstance(chunk.content, list):
            return "".join(
                item.get("text", "")
                for item in chunk.content
                if isinstance(item, dict)
            )
        return ""

    @staticmethod
    def _message_text(message: BaseMessage) -> str:
        """兼容字符串和结构化消息内容，提取可读文本。"""

        if isinstance(message.content, str):
            return message.content
        if isinstance(message.content, list):
            return "".join(
                item.get("text", "")
                for item in message.content
                if isinstance(item, dict)
            )
        return str(message.content)

    @staticmethod
    def _display_message_text(message: BaseMessage) -> str:
        """恢复给前端展示的消息文本，隐藏主 Agent 输入中的当前大纲上下文。"""

        content = OutlineAgent._message_text(message)
        if USER_PROMPT_START in content and USER_PROMPT_END in content:
            return content.split(USER_PROMPT_START, 1)[1].split(USER_PROMPT_END, 1)[0].strip()
        return content

    @staticmethod
    def _build_llm(llm_config: LLMConfigInput | None) -> Any:
        """按调用方注入的配置快照构造大纲阶段 ChatModel。"""

        if llm_config is None:
            raise ValueError("OutlineAgent requires either llm or llm_config.")
        return create_chat_model(llm_config)


@asynccontextmanager
async def create_outline_agent(**kwargs) -> AsyncIterator[OutlineAgent]:
    """便捷工厂：用 async with 管理 OutlineAgent 的记忆连接生命周期。"""

    async with OutlineAgent(**kwargs) as agent:
        yield agent
