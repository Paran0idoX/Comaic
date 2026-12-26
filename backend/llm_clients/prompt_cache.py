"""Provider 显式 Prompt Caching 注入与并发首请求预热门闩。"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager, contextmanager, suppress
from contextvars import ContextVar
from functools import lru_cache
from typing import Any, AsyncIterator, Iterator

from langchain_core.language_models import LanguageModelInput
from langchain_core.messages import BaseMessage, SystemMessage
from langchain_core.prompt_values import ChatPromptValue, PromptValue


_EPHEMERAL_CACHE_CONTROL = {"type": "ephemeral"}


def _mark_message_ephemeral(message: BaseMessage) -> BaseMessage:
    """为单条消息尾部文本块追加 Anthropic ephemeral 缓存断点，不修改原消息对象。"""

    content = message.content
    if isinstance(content, str):
        if not content.strip():
            return message
        return message.model_copy(
            update={
                "content": [
                    {
                        "type": "text",
                        "text": content,
                        "cache_control": dict(_EPHEMERAL_CACHE_CONTROL),
                    }
                ]
            }
        )
    if isinstance(content, list) and content:
        blocks = [dict(item) if isinstance(item, dict) else item for item in content]
        for idx in range(len(blocks) - 1, -1, -1):
            block = blocks[idx]
            if isinstance(block, dict):
                if block.get("cache_control"):
                    return message
                block["cache_control"] = dict(_EPHEMERAL_CACHE_CONTROL)
                return message.model_copy(update={"content": blocks})
    return message


def apply_anthropic_prompt_cache(messages: list[BaseMessage]) -> list[BaseMessage]:
    """为 Anthropic 请求附加系统前缀 + 滚动双断点缓存标记（仅在请求边界调用）。"""

    if not messages:
        return messages
    updated = list(messages)
    marked_indices: set[int] = set()

    # 1. 系统提示词断点
    for idx, msg in enumerate(updated):
        if isinstance(msg, SystemMessage):
            updated[idx] = _mark_message_ephemeral(msg)
            marked_indices.add(idx)
            break

    # 2. 滚动双断点：标记末尾最多 2 条非空非系统消息，避免单断点随轮次前移导致整段 miss
    non_system_indices = [
        idx
        for idx, msg in enumerate(updated)
        if idx not in marked_indices and not isinstance(msg, SystemMessage)
    ]
    for idx in non_system_indices[-2:]:
        updated[idx] = _mark_message_ephemeral(updated[idx])

    return updated


def _mark_payload_block_ephemeral(content: Any) -> Any:
    """给 Anthropic HTTP payload 中的 system 或单条 message content 尾部块追加 ephemeral 断点。"""

    if isinstance(content, str):
        if not content.strip():
            return content
        return [
            {
                "type": "text",
                "text": content,
                "cache_control": dict(_EPHEMERAL_CACHE_CONTROL),
            }
        ]
    if isinstance(content, list) and content:
        blocks = [dict(item) if isinstance(item, dict) else item for item in content]
        for idx in range(len(blocks) - 1, -1, -1):
            block = blocks[idx]
            if isinstance(block, dict):
                if block.get("cache_control"):
                    return blocks
                block["cache_control"] = dict(_EPHEMERAL_CACHE_CONTROL)
                return blocks
    return content


def apply_anthropic_payload_cache(payload: dict[str, Any]) -> dict[str, Any]:
    """给 Anthropic 请求 JSON payload 附加系统前缀、工具表末尾及消息滚动双断点。"""

    if payload.get("cache_control"):
        return payload
    updated = dict(payload)

    system = updated.get("system")
    if system:
        updated["system"] = _mark_payload_block_ephemeral(system)

    tools = updated.get("tools")
    if isinstance(tools, list) and tools:
        copied_tools = [dict(item) if isinstance(item, dict) else item for item in tools]
        if isinstance(copied_tools[-1], dict) and not copied_tools[-1].get("cache_control"):
            copied_tools[-1]["cache_control"] = dict(_EPHEMERAL_CACHE_CONTROL)
            updated["tools"] = copied_tools

    messages = updated.get("messages")
    if isinstance(messages, list) and messages:
        copied_messages = [dict(msg) if isinstance(msg, dict) else msg for msg in messages]
        eligible = [
            idx
            for idx, msg in enumerate(copied_messages)
            if isinstance(msg, dict) and msg.get("content")
        ]
        for idx in eligible[-2:]:
            copied_messages[idx]["content"] = _mark_payload_block_ephemeral(
                copied_messages[idx]["content"]
            )
        updated["messages"] = copied_messages

    return updated


class AnthropicPromptCacheMixin:
    """在 Anthropic 请求序列化边界注入显式缓存断点，保持 _convert_input 与 checkpoint 干净。"""

    def _get_request_payload(
        self,
        input_: LanguageModelInput,
        *,
        stop: list[str] | None = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        payload = super()._get_request_payload(input_, stop=stop, **kwargs)
        if not getattr(self, "prompt_cache_enabled", True):
            return payload
        return apply_anthropic_payload_cache(payload)


@lru_cache(maxsize=None)
def anthropic_prompt_cache_model_class(model_class: type) -> type:
    """在既有 ChatAnthropic 子类外层叠加显式缓存断点（位于 GlobalSystemPromptMixin 外层）。"""

    if issubclass(model_class, AnthropicPromptCacheMixin):
        return model_class
    return type(
        f"PromptCache{model_class.__name__}",
        (AnthropicPromptCacheMixin, model_class),
        {
            "__module__": __name__,
            "__annotations__": {"prompt_cache_enabled": bool},
            "prompt_cache_enabled": True,
        },
    )


class PrefixCacheWarmupGate:
    """并发批次的前缀缓存预热门闩：首请求先热缓存，完成后再并发放行其余请求。"""

    def __init__(
        self,
        *,
        post_response_delay: float = 0.0,
        max_wait_seconds: float = 12.0,
    ) -> None:
        self._post_response_delay = max(0.0, float(post_response_delay))
        self._max_wait_seconds = max(0.1, float(max_wait_seconds))
        self._leader_claimed = False
        self._ready = asyncio.Event()
        self.leader_runs = 0
        self.follower_waits = 0

    @property
    def is_ready(self) -> bool:
        return self._ready.is_set()

    def release(self) -> None:
        self._ready.set()

    @asynccontextmanager
    async def enter(
        self, cancel_token: asyncio.Event | None = None
    ) -> AsyncIterator[bool]:
        """进入预热门闩；返回 True 表示当前协程承担首请求预热。"""

        if not self._leader_claimed:
            self._leader_claimed = True
            self.leader_runs += 1
            try:
                yield True
                if self._post_response_delay > 0 and (
                    cancel_token is None or not cancel_token.is_set()
                ):
                    await self._wait_delay(self._post_response_delay, cancel_token)
            finally:
                self._ready.set()
            return

        if not self._ready.is_set():
            self.follower_waits += 1
            await self._wait_ready(cancel_token)
        yield False

    async def _wait_ready(self, cancel_token: asyncio.Event | None) -> None:
        if self._ready.is_set():
            return
        if cancel_token is None:
            with suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self._ready.wait(), timeout=self._max_wait_seconds)
            return
        if cancel_token.is_set():
            raise asyncio.CancelledError("Warmup wait cancelled")
        ready_task = asyncio.create_task(self._ready.wait())
        cancel_task = asyncio.create_task(cancel_token.wait())
        try:
            done, _ = await asyncio.wait(
                {ready_task, cancel_task},
                timeout=self._max_wait_seconds,
                return_when=asyncio.FIRST_COMPLETED,
            )
            if cancel_task in done and cancel_token.is_set():
                raise asyncio.CancelledError("Warmup wait cancelled")
        finally:
            for task in (ready_task, cancel_task):
                if not task.done():
                    task.cancel()
                with suppress(asyncio.CancelledError):
                    await task

    @staticmethod
    async def _wait_delay(delay: float, cancel_token: asyncio.Event | None) -> None:
        if cancel_token is None:
            await asyncio.sleep(delay)
            return
        if cancel_token.is_set():
            return
        with suppress(asyncio.TimeoutError):
            await asyncio.wait_for(cancel_token.wait(), timeout=delay)


_ACTIVE_WARMUP_GATE: ContextVar[PrefixCacheWarmupGate | None] = ContextVar(
    "comaic_prefix_cache_warmup_gate", default=None
)


def active_warmup_gate() -> PrefixCacheWarmupGate | None:
    return _ACTIVE_WARMUP_GATE.get()


@contextmanager
def warmup_gate_scope(
    gate: PrefixCacheWarmupGate | None,
) -> Iterator[PrefixCacheWarmupGate | None]:
    token = _ACTIVE_WARMUP_GATE.set(gate)
    try:
        yield gate
    finally:
        _ACTIVE_WARMUP_GATE.reset(token)
