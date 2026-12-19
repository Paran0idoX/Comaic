"""验证 OutlineAgent 在 checkpoint 残留未闭合 tool_calls 时能够自动自愈。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
import pytest

from backend.agents.outline_agent import OutlineAgent


class _RecordingToolBoundChatModel(GenericFakeChatModel):
    """支持 bind_tools 并记录每次实际收到的消息序列，验证修复后可正常续聊。"""

    recorded_inputs: list[list[Any]] = []

    def bind_tools(self, tools: Any, **kwargs: Any) -> "_RecordingToolBoundChatModel":
        del tools, kwargs
        return self

    def _generate(self, messages: list[Any], stop: Any = None, run_manager: Any = None, **kwargs: Any):
        self.recorded_inputs.append(list(messages))
        return super()._generate(messages, stop=stop, run_manager=run_manager, **kwargs)


@pytest.mark.asyncio
async def test_repair_dangling_tool_calls_removes_broken_turn_and_allows_followup_chat(
    tmp_path: Path,
) -> None:
    db_url = f"sqlite:///{(tmp_path / 'ckpt.sqlite3').as_posix()}"
    thread_id = "thread-dangling-tool-call"
    llm = _RecordingToolBoundChatModel(messages=iter([AIMessage(content="已继续对话")]))
    llm.recorded_inputs = []

    async with OutlineAgent(llm=llm, checkpoint_database_url=db_url) as agent:
        config = {"configurable": {"thread_id": thread_id}}
        # 写入一段正常闭合的工具调用 + 一段中途中断后又追加用户重试消息的坏状态 + 一段残缺多工具调用。
        await agent._agent.aupdate_state(  # type: ignore[union-attr]
            config=config,
            as_node="model",
            values={
                "messages": [
                    HumanMessage(id="h1", content="第一轮"),
                    AIMessage(
                        id="a1",
                        content="",
                        tool_calls=[{"id": "call_ok", "name": "update_outline", "args": {"update_reason": "init"}}],
                    ),
                    ToolMessage(id="t1", tool_call_id="call_ok", name="update_outline", content="已更新"),
                    AIMessage(id="a1_reply", content="已整理第一版大纲。"),
                    HumanMessage(id="h2", content="第二轮修改"),
                    AIMessage(
                        id="a2_broken",
                        content="",
                        tool_calls=[{"id": "call_lost", "name": "update_outline", "args": {"update_reason": "edit"}}],
                    ),
                    HumanMessage(id="h3_retry", content="重试消息"),
                    AIMessage(
                        id="a3_partial",
                        content="",
                        tool_calls=[
                            {"id": "call_p1", "name": "update_outline", "args": {"update_reason": "p1"}},
                            {"id": "call_p2", "name": "update_outline", "args": {"update_reason": "p2"}},
                        ],
                    ),
                    ToolMessage(id="t3_partial", tool_call_id="call_p1", name="update_outline", content="部分返回"),
                ]
            },
        )

        # 直接发起新一轮流式对话，验证 chat() 会自动自愈后再请求模型且不带任何悬空 tool_calls。
        chunks = [
            chunk
            async for chunk in agent.chat(
                thread_id=thread_id,
                user_message="继续优化结局",
                current_outline="当前大纲文本",
            )
        ]
        assert "".join(chunks) == "已继续对话"
        assert len(llm.recorded_inputs) == 1
        sent_ids = [getattr(msg, "id", None) for msg in llm.recorded_inputs[0]]
        assert "a2_broken" not in sent_ids
        assert "a3_partial" not in sent_ids
        assert "t3_partial" not in sent_ids
        assert "a1" in sent_ids and "t1" in sent_ids

        # 修复后再次调用应为幂等空操作，不误删合法工具调用。
        assert await agent._repair_dangling_tool_calls(thread_id=thread_id) == 0


@pytest.mark.asyncio
async def test_outline_stream_hides_nested_update_outline_subagent_tokens(
    tmp_path: Path,
) -> None:
    """调用 update_outline 工具时，子 Agent 生成的大纲正文不能透传进主聊天气泡。"""
    from langchain_core.messages import AIMessageChunk
    from langchain_core.outputs import ChatGenerationChunk

    class _StreamableToolFakeModel(_RecordingToolBoundChatModel):
        def _stream(self, messages: list[Any], stop: Any = None, run_manager: Any = None, **kwargs: Any):
            del stop, kwargs
            self.recorded_inputs.append(list(messages))
            msg = next(self.messages)
            if msg.tool_calls:
                chunk = AIMessageChunk(
                    content="",
                    tool_call_chunks=[
                        {
                            "name": tc["name"],
                            "args": '{"update_reason": "新增角色与设定"}',
                            "id": tc["id"],
                            "index": idx,
                        }
                        for idx, tc in enumerate(msg.tool_calls)
                    ],
                )
                yield ChatGenerationChunk(message=chunk)
            else:
                for ch in str(msg.content):
                    yield ChatGenerationChunk(message=AIMessageChunk(content=ch))

    db_url = f"sqlite:///{(tmp_path / 'ckpt-stream.sqlite3').as_posix()}"
    thread_id = "thread-no-subagent-leak"
    llm = _StreamableToolFakeModel(
        messages=iter(
            [
                AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "id": "call_update_1",
                            "name": "update_outline",
                            "args": {"update_reason": "新增角色与设定"},
                        }
                    ],
                ),
                # 第二条响应供嵌套 OutlineUpdateAgent 子 Agent 消费，绝不能出现在主聊天气泡中。
                AIMessage(content="# 完整大纲正文\n## 角色设定\n不应漏进聊天气泡"),
                # 第三条响应为主对话 Agent 工具返回后的简短自然回复。
                AIMessage(content="已按你的想法整理好第一版大纲，可以在右侧查看。"),
            ]
        )
    )
    llm.recorded_inputs = []

    async with OutlineAgent(llm=llm, checkpoint_database_url=db_url) as agent:
        chunks = [
            chunk
            async for chunk in agent.chat(
                thread_id=thread_id,
                user_message="帮我生成第一版大纲",
                current_outline="",
            )
        ]
        streamed = "".join(chunks)
        assert "不应漏进聊天气泡" not in streamed
        assert "已按你的想法整理好第一版大纲" in streamed
        assert agent._last_updated_outline is not None
        assert "完整大纲正文" in agent._last_updated_outline
