"""数据库 Engine 工厂与方言隔离钩子。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine, make_url

from backend.config import get_settings, normalize_database_url


_engine: Engine | None = None


def _attach_sqlite_pragmas(engine: Engine, *, is_memory: bool) -> None:
    """仅为 SQLite 连接挂载 PRAGMA 与保存点外层事务保护，开启外键约束、忙等待与 WAL 日志。"""

    @event.listens_for(engine, "connect")
    def _on_sqlite_connect(dbapi_connection, _connection_record) -> None:
        cursor = dbapi_connection.cursor()
        try:
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute("PRAGMA busy_timeout=5000")
            if not is_memory:
                cursor.execute("PRAGMA journal_mode=WAL")
        finally:
            cursor.close()

    @event.listens_for(engine, "savepoint")
    def _ensure_sqlite_outer_transaction(connection, _name) -> None:
        # pysqlite 默认 isolation_level="" 不会在 SAVEPOINT 前自动发 BEGIN；
        # 若 savepoint 是事务首条写操作，RELEASE SAVEPOINT 会直接落盘导致外层 rollback 失效。
        # 在尚未进入事务时显式开启 BEGIN IMMEDIATE（尊重 busy_timeout），确保嵌套保存点随外层回滚。
        fairy = connection.connection
        raw_connection = getattr(fairy, "dbapi_connection", fairy)
        if not getattr(raw_connection, "in_transaction", True):
            connection.exec_driver_sql("BEGIN IMMEDIATE")


def create_db_engine(
    database_url: str | None = None,
    *,
    pool_size: int | None = None,
    max_overflow: int | None = None,
) -> Engine:
    """按 DATABASE_URL 创建 SQLAlchemy Engine，并按方言隔离专属参数。"""

    settings = get_settings()
    resolved_url = (
        normalize_database_url(database_url)
        if database_url is not None
        else settings.resolved_database_url
    )
    parsed = make_url(resolved_url)
    backend_name = parsed.get_backend_name()

    kwargs: dict[str, Any] = {"future": True}
    if backend_name == "sqlite":
        database = (parsed.database or "").strip()
        is_memory = not database or database == ":memory:"
        if not is_memory:
            Path(database).parent.mkdir(parents=True, exist_ok=True)
        kwargs["connect_args"] = {"check_same_thread": False}
        engine = create_engine(resolved_url, **kwargs)
        _attach_sqlite_pragmas(engine, is_memory=is_memory)
        return engine

    kwargs["pool_pre_ping"] = True
    kwargs["pool_size"] = pool_size if pool_size is not None else settings.db_pool_size
    kwargs["max_overflow"] = max_overflow if max_overflow is not None else settings.db_max_overflow
    return create_engine(resolved_url, **kwargs)


def get_engine() -> Engine:
    """懒加载进程默认 Engine，避免模块 import 时绑定到尚未覆写的环境配置。"""

    global _engine
    if _engine is None:
        _engine = create_db_engine()
    return _engine


def configure_engine(database_url: str | None = None, *, engine: Engine | None = None) -> Engine:
    """显式切换进程默认 Engine（供测试或显式启动配置使用）。"""

    global _engine
    previous = _engine
    _engine = engine if engine is not None else create_db_engine(database_url)
    if previous is not None and previous is not _engine:
        previous.dispose()
    return _engine


def reset_engine() -> None:
    """释放当前默认 Engine，下次调用 get_engine() 时按最新配置重建。"""

    global _engine
    if _engine is not None:
        _engine.dispose()
        _engine = None
