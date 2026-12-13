"""LangGraph Checkpointer 工厂：按连接串方言隔离 SQLite 与 PostgreSQL 记忆存储。"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from sqlalchemy.engine import make_url

from backend.config import DEFAULT_CHECKPOINT_SQLITE_PATH, get_settings, normalize_database_url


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
