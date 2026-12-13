"""LangGraph Checkpointer 工厂：按连接串方言隔离 SQLite 与 PostgreSQL 记忆存储。"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
import logging
from pathlib import Path
from typing import Any

from langchain_core.messages import AIMessage, BaseMessage, RemoveMessage, ToolMessage
from sqlalchemy.engine import make_url

from backend.config import DEFAULT_CHECKPOINT_SQLITE_PATH, get_settings, normalize_database_url

logger = logging.getLogger(__name__)


def _resolve_checkpoint_url(database_url: str | None = None) -> str:
    if database_url is not None:
        return normalize_database_url(database_url, default_path=DEFAULT_CHECKPOINT_SQLITE_PATH)
    return get_settings().resolved_checkpoint_database_url


@asynccontextmanager
async def open_checkpointer(database_url: str | None = None) -> AsyncIterator[Any]:
    """按配置方言打开异步 LangGraph checkpointer 并完成建表初始化。"""

    resolved_url = _resolve_checkpoint_url(database_url)
    parsed = make_url(resolved_url)
    dialect = parsed.get_backend_name()

    if dialect == "sqlite":
        from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

        database = (parsed.database or "").strip() or ":memory:"
        if database != ":memory:":
            Path(database).parent.mkdir(parents=True, exist_ok=True)
        async with AsyncSqliteSaver.from_conn_string(database) as checkpointer:
            await checkpointer.setup()
            yield checkpointer
        return

    if dialect == "postgresql":
        try:
            from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
        except ImportError as exc:
            raise RuntimeError(
                "PostgreSQL checkpointer requires optional package 'langgraph-checkpoint-postgres'."
            ) from exc

        conn_str = parsed.set(drivername="postgresql").render_as_string(hide_password=False)
        async with AsyncPostgresSaver.from_conn_string(conn_str) as checkpointer:
            await checkpointer.setup()
            yield checkpointer
        return

    raise ValueError(f"Unsupported checkpoint database dialect: {dialect}")


def _resolve_repair_node(graph: Any, as_node: str | None) -> str | None:
    if as_node is not None:
        return as_node
    nodes = getattr(graph, "nodes", None)
    if not isinstance(nodes, dict) or not nodes:
        return None
    if "model" in nodes:
        return "model"
    for name in nodes:
        if isinstance(name, str) and not name.startswith("__"):
            return name
    return None


async def repair_dangling_tool_calls(
    graph: Any,
    *,
    thread_id: str,
    as_node: str | None = None,
) -> int:
    """清理 LangGraph checkpoint 中因中断残留的未闭合 tool_calls 与孤立 ToolMessage。

    适用于任何挂载持久化 checkpointer 且启用工具调用的图，防止后续请求被模型接口以
    `insufficient tool messages following tool_calls message` 永久拒绝（400）。
    """

    if not hasattr(graph, "aget_state") or not hasattr(graph, "aupdate_state"):
        return 0
    config = {"configurable": {"thread_id": thread_id}}
    snapshot = await graph.aget_state(config=config)
    raw_messages = (
        snapshot.values.get("messages", [])
        if snapshot is not None and isinstance(snapshot.values, dict)
        else []
    )
    messages = [item for item in raw_messages if isinstance(item, BaseMessage)]
    if not messages:
        return 0

    remove_ids: list[str] = []
    index = 0
    while index < len(messages):
        message = messages[index]
        if isinstance(message, AIMessage) and getattr(message, "tool_calls", None):
            expected_ids = [
                str(call.get("id"))
                for call in message.tool_calls
                if isinstance(call, dict) and call.get("id")
            ]
            next_index = index + 1
            while next_index < len(messages) and isinstance(messages[next_index], ToolMessage):
                next_index += 1
            tool_messages = messages[index + 1 : next_index]
            responded_ids = {
                str(item.tool_call_id)
                for item in tool_messages
                if isinstance(item, ToolMessage) and getattr(item, "tool_call_id", None)
            }
            if expected_ids and any(call_id not in responded_ids for call_id in expected_ids):
                if message.id:
                    remove_ids.append(str(message.id))
                for item in tool_messages:
                    if item.id:
                        remove_ids.append(str(item.id))
            else:
                expected_set = set(expected_ids)
                for item in tool_messages:
                    if (
                        isinstance(item, ToolMessage)
                        and str(getattr(item, "tool_call_id", "")) not in expected_set
                        and item.id
                    ):
                        remove_ids.append(str(item.id))
            index = next_index
            continue

        if isinstance(message, ToolMessage):
            if message.id:
                remove_ids.append(str(message.id))
        index += 1

    if not remove_ids:
        return 0

    target_node = _resolve_repair_node(graph, as_node)
    update_kwargs: dict[str, Any] = {
        "config": config,
        "values": {"messages": [RemoveMessage(id=message_id) for message_id in remove_ids]},
    }
    if target_node is not None:
        update_kwargs["as_node"] = target_node
    await graph.aupdate_state(**update_kwargs)
    logger.warning(
        "Repaired dangling tool_calls in checkpoint thread_id=%s removed_messages=%s",
        thread_id,
        len(remove_ids),
    )
    return len(remove_ids)
