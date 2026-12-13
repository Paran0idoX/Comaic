"""共享后端测试 fixtures：支持 TEST_DATABASE_URL 切换方言，默认使用 .codex-artifacts 下的 SQLite。"""

from __future__ import annotations

import os
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from backend.config import REPO_ROOT, sqlite_url_for_path
from backend.db.base import Base
from backend.db.engine import create_db_engine
from backend.db.session import create_session_factory
import backend.models.comic  # noqa: F401 - 注册业务表 metadata
import backend.jobs.models  # noqa: F401 - 注册 background_job / job_event metadata
from backend.storage import LocalObjectStore, configure_object_store, reset_object_store


def build_test_engine(tmp_path: Path) -> Engine:
    """优先使用 TEST_DATABASE_URL；未配置时在临时目录下创建独立 SQLite。"""

    configured = (os.environ.get("TEST_DATABASE_URL") or "").strip()
    if configured:
        engine = create_db_engine(configured)
        Base.metadata.drop_all(engine)
        Base.metadata.create_all(engine)
        return engine

    db_path = tmp_path / f"test-{uuid4().hex[:8]}.sqlite3"
    engine = create_db_engine(sqlite_url_for_path(db_path))
    Base.metadata.create_all(engine)
    return engine


@pytest.fixture
def db_engine(tmp_path: Path) -> Engine:
    """提供独立且已建表的数据库 Engine，测试结束后自动释放连接池。"""

    engine = build_test_engine(tmp_path)
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture
def db_session_factory(db_engine: Engine) -> sessionmaker[Session]:
    return create_session_factory(db_engine)


@pytest.fixture(autouse=True)
def isolated_object_store(tmp_path: Path) -> LocalObjectStore:
    """每个测试自动隔离到临时 LocalObjectStore，禁止写入项目真实 data/objects。"""

    store = LocalObjectStore(tmp_path / "objects")
    configure_object_store(store)
    try:
        yield store
    finally:
        reset_object_store()


@pytest.fixture
def db_session(db_session_factory: sessionmaker[Session]) -> Session:
    with db_session_factory() as session:
        yield session
