"""Session 工厂、FastAPI 依赖注入 get_session() 与后台短会话 session_scope()。"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from fastapi import Depends
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from backend.db.engine import configure_engine, get_engine


_session_factory: sessionmaker[Session] | None = None


def create_session_factory(engine: Engine | None = None) -> sessionmaker[Session]:
    """为指定 Engine 创建独立 Session 工厂。"""

    target_engine = engine or get_engine()
    return sessionmaker(
        bind=target_engine,
        autoflush=False,
        autocommit=False,
        future=True,
    )


def get_session_factory() -> sessionmaker[Session]:
    """返回当前生效的 Session 工厂；若默认 Engine 被重置或切换则自动重建绑定。"""

    global _session_factory
    active_engine = get_engine()
    if _session_factory is None or _session_factory.kw.get("bind") is not active_engine:
        _session_factory = create_session_factory(active_engine)
    return _session_factory


def configure_database(
    database_url: str | None = None,
    *,
    engine: Engine | None = None,
) -> Engine:
    """同步重置默认 Engine 与 Session 工厂，供测试或独立脚本切换目标库。"""

    global _session_factory
    active_engine = configure_engine(database_url, engine=engine)
    _session_factory = create_session_factory(active_engine)
    return active_engine


def get_session(
    factory: sessionmaker[Session] = Depends(get_session_factory),
) -> Iterator[Session]:
    """FastAPI 路由依赖：为每次普通 HTTP 请求提供独立短生命周期 Session。"""

    with factory() as session:
        yield session


@contextmanager
def session_scope(
    factory: sessionmaker[Session] | None = None,
) -> Iterator[Session]:
    """后台任务、Runtime 与脚本使用的短会话上下文，禁止跨线程或跨协程共享。"""

    active_factory = factory or get_session_factory()
    with active_factory() as session:
        yield session


def init_db(engine: Engine | None = None) -> None:
    """通过 Alembic 初始化或升级目标数据库。"""

    # 延迟导入避免 Alembic env 导入 Base 时形成循环依赖。
    from backend.migrations.bootstrap import upgrade_database

    upgrade_database(engine=engine)
