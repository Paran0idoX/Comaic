"""阶段 0 配置与数据库底座回归测试：路径不依赖 CWD、SQLite PRAGMA、Checkpointer 工厂与依赖注入。"""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import text

from backend.api import projects as projects_api
from backend.config import REPO_ROOT, Settings, normalize_database_url, sqlite_url_for_path
from backend.db.checkpointer import open_checkpointer
from backend.db.engine import create_db_engine
from backend.db.session import create_session_factory, get_session_factory
from backend.db.base import Base
from backend.llm_clients.factory import get_active_chat_config_snapshot
from backend.models.enums import LLMProvider
from backend.repositories.comic_repository import ComicRepository


def test_settings_database_paths_are_independent_of_cwd(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("CHECKPOINT_DATABASE_URL", raising=False)
    monkeypatch.chdir(tmp_path)

    settings = Settings(_env_file=None)
    expected_db = sqlite_url_for_path(REPO_ROOT / "data" / "comaic.sqlite3")
    expected_ckpt = sqlite_url_for_path(REPO_ROOT / "data" / "outline_agent_memory.sqlite3")
    assert settings.resolved_database_url == expected_db
    assert settings.resolved_checkpoint_database_url == expected_ckpt

    # 相对 SQLite 路径锚定到仓库根目录而非 CWD。
    assert normalize_database_url("sqlite:///data/custom.sqlite3") == sqlite_url_for_path(
        REPO_ROOT / "data" / "custom.sqlite3"
    )
    assert normalize_database_url("sqlite:///:memory:") == "sqlite:///:memory:"

    # 显式指定自定义 SQLite 文件时，默认 checkpoint 落在同目录，不污染主 data/。
    custom_db = tmp_path / "isolated" / "app.sqlite3"
    monkeypatch.setenv("DATABASE_URL", sqlite_url_for_path(custom_db))
    isolated = Settings(_env_file=None)
    assert isolated.resolved_checkpoint_database_url == sqlite_url_for_path(
        custom_db.parent / "outline_agent_memory.sqlite3"
    )


def test_sqlite_engine_enables_wal_foreign_keys_and_busy_timeout(tmp_path: Path) -> None:
    db_file = tmp_path / "pragmas.sqlite3"
    engine = create_db_engine(sqlite_url_for_path(db_file))
    try:
        with engine.connect() as conn:
            journal_mode = conn.execute(text("PRAGMA journal_mode")).scalar_one()
            foreign_keys = conn.execute(text("PRAGMA foreign_keys")).scalar_one()
            busy_timeout = conn.execute(text("PRAGMA busy_timeout")).scalar_one()
        assert str(journal_mode).lower() == "wal"
        assert int(foreign_keys) == 1
        assert int(busy_timeout) == 5000
    finally:
        engine.dispose()


@pytest.mark.asyncio
async def test_checkpointer_factory_supports_sqlite_and_rejects_unknown_dialect(tmp_path: Path) -> None:
    ckpt_file = tmp_path / "memory" / "outline.sqlite3"
    async with open_checkpointer(sqlite_url_for_path(ckpt_file)) as saver:
        assert await saver.aget({"configurable": {"thread_id": "missing-thread"}}) is None
    assert ckpt_file.exists()

    with pytest.raises(ValueError, match="Unsupported checkpoint database dialect"):
        async with open_checkpointer("mysql://user:pass@localhost/comaic"):
            pass


def test_api_uses_injected_session_dependency_without_touching_default_db(tmp_path: Path) -> None:
    engine = create_db_engine(sqlite_url_for_path(tmp_path / "injected.sqlite3"))
    Base.metadata.create_all(engine)
    factory = create_session_factory(engine)
    app = FastAPI()
    app.include_router(projects_api.router)
    app.dependency_overrides[get_session_factory] = lambda: factory
    try:
        with TestClient(app) as client:
            created = client.post("/api/projects", json={"title": "Injected DB Project"})
            assert created.status_code == 201
            listed = client.get("/api/projects")
            assert listed.status_code == 200
            assert [item["title"] for item in listed.json()["items"]] == ["Injected DB Project"]
    finally:
        engine.dispose()


def test_llm_factory_reads_from_passed_repository_only(db_session) -> None:
    repo = ComicRepository(db_session)
    snapshot = get_active_chat_config_snapshot(repo, thinking_enabled=False, read_only=True)
    assert snapshot.provider == LLMProvider.DEEPSEEK
    assert snapshot.api_key is None
    assert repo.list_llm_configs() == []


def test_reset_engine_rebinds_default_session_factory(tmp_path: Path, monkeypatch) -> None:
    from backend.db.engine import get_engine, reset_engine

    monkeypatch.setenv("DATABASE_URL", sqlite_url_for_path(tmp_path / "first.sqlite3"))
    reset_engine()
    try:
        first_factory = get_session_factory()
        first_engine = get_engine()
        assert first_factory.kw["bind"] is first_engine

        monkeypatch.setenv("DATABASE_URL", sqlite_url_for_path(tmp_path / "second.sqlite3"))
        reset_engine()
        second_factory = get_session_factory()
        second_engine = get_engine()
        assert second_engine is not first_engine
        assert second_factory.kw["bind"] is second_engine
    finally:
        reset_engine()
