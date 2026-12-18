import os
from pathlib import Path
import sqlite3
import subprocess
import sys

import pytest


ROOT = Path(__file__).resolve().parents[2]


def _environment(database: Path) -> dict[str, str]:
    env = os.environ.copy()
    env["DATABASE_URL"] = f"sqlite:///{database}"
    env["PYTHONPATH"] = os.pathsep.join(
        value for value in (str(ROOT), env.get("PYTHONPATH")) if value
    )
    return env


def _run_python(
    code: str, database: Path, *, check: bool = True
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-c", code],
        cwd=ROOT,
        env=_environment(database),
        check=check,
        text=True,
        capture_output=True,
    )


def test_empty_database_upgrades_to_initial_head_and_matches_orm(tmp_path: Path) -> None:
    """空库经 init_db() 升级到 0001_initial，结构与 ORM 零差异且支持重复幂等执行。"""

    database = tmp_path / "empty.sqlite3"
    _run_python("from backend.db.session import init_db; init_db(); init_db()", database)

    with sqlite3.connect(database) as connection:
        revision = connection.execute(
            "SELECT version_num FROM alembic_version"
        ).fetchone()[0]
        tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        cache_columns = {
            row[1]
            for row in connection.execute("PRAGMA table_info(reference_prompt_cache)").fetchall()
        }
        # 验证 reference_prompt_cache 强外键、唯一约束与 jev_config 阈值检查约束生效。
        timestamp = "2026-10-03T00:00:00+00:00"
        connection.execute(
            "INSERT INTO comic_project (id, title, created_at, updated_at) VALUES (1, 'p1', ?, ?)",
            (timestamp, timestamp),
        )
        connection.execute(
            "INSERT INTO project_character "
            "(id, project_id, character_key, name, role, background, appearance, "
            "default_hairstyle, default_clothing, default_accessories, default_color_palette, "
            "visual_type, source, status, created_at, updated_at) "
            "VALUES (11, 1, 'hero', 'Hero', 'protagonist', '', '', '', '', '', '', 'stylized_human', 'ai', 'active', ?, ?)",
            (timestamp, timestamp),
        )
        statement = (
            "INSERT INTO reference_prompt_cache "
            "(project_id, cache_key, entity_type, character_id, prompt_type, output_language, source_hash, prompts, created_at, updated_at) "
            "VALUES (?, 'character:11:natural_language:en', 'character', 11, 'natural_language', 'en', ?, '{}', ?, ?)"
        )
        connection.execute(statement, (1, "a" * 64, timestamp, timestamp))
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(statement, (1, "a" * 64, timestamp, timestamp))
        # 验证 visual_asset 强类型归属 CheckConstraint 生效。
        connection.execute(
            "INSERT INTO stored_object (id, key, sha256, size, content_type, created_at) "
            "VALUES (1, 'obj/test.png', ?, 10, 'image/png', ?)",
            ("b" * 64, timestamp),
        )
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                "INSERT INTO visual_asset "
                "(project_id, entity_type, character_id, scene_id, prop_id, role, object_id, sha256, version, status, source, created_at, updated_at) "
                "VALUES (1, 'character', NULL, NULL, NULL, 'identity_face', 1, ?, 1, 'draft', 'upload', ?, ?)",
                ("b" * 64, timestamp, timestamp),
            )
        connection.execute(
            "INSERT INTO jev_config (id, base_url, model, api_key, script_supervisor_enabled, pass_threshold, created_at, updated_at) "
            "VALUES (1, 'https://api.typesafe.ai', 'jev-1.13.0', NULL, 0, 0.98, ?, ?)",
            (timestamp, timestamp),
        )
        for invalid in (-0.001, 1.001):
            with pytest.raises(sqlite3.IntegrityError):
                connection.execute("UPDATE jev_config SET pass_threshold=?", (invalid,))
        # 验证 background_job.active_key 唯一约束生效，且终态 NULL 允许同一目标多次执行。
        job_insert = (
            "INSERT INTO background_job "
            "(kind, lane, project_id, target_type, target_id, active_key, status, cancel_requested, params, error_params, attempt, created_at, updated_at) "
            "VALUES ('reference_generation', 'render', 1, 'reference_generation_task', 7, ?, ?, 0, '{}', '{}', 0, ?, ?)"
        )
        connection.execute(job_insert, ("reference_generation_task:7", "queued", timestamp, timestamp))
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(job_insert, ("reference_generation_task:7", "queued", timestamp, timestamp))
        connection.execute(job_insert, (None, "succeeded", timestamp, timestamp))
        connection.execute(job_insert, (None, "suspended", timestamp, timestamp))

    assert revision == "0001_initial"
    assert {
        "stored_object",
        "background_job",
        "job_event",
        "conversation_session",
        "outline_version",
        "project_character",
        "character_extraction_proposal",
        "outfit_variant",
        "project_scene",
        "project_prop",
        "visual_asset",
        "comic_script",
        "script_section",
        "script_section_scene",
        "script_section_character",
        "comic_page",
        "comic_page_character",
        "reference_generation_task",
        "reference_generation_run",
        "reference_image",
        "reference_prompt_cache",
        "image_spec_compilation",
        "consistency_evaluation_config",
    } <= tables
    assert {
        "session",
        "outline_character",
        "script_generation_task",
        "script_scene",
        "scene_visual_version",
        "script_character",
        "reference_subject",
        "reference_visual_profile",
        "character_reference_generation_task",
        "character_reference_generation_run",
        "character_reference_image",
        "style_profile",
        "continuity_compilation",
        "continuity_event",
        "visual_state_snapshot",
    }.isdisjoint(tables)
    assert {
        "project_id",
        "cache_key",
        "entity_type",
        "character_id",
        "prompt_type",
        "output_language",
        "source_hash",
        "prompts",
    } <= cache_columns

    _run_python(
        "from alembic import command; from alembic.config import Config; "
        "from alembic.script import ScriptDirectory; "
        "cfg = Config('alembic.ini'); "
        "script = ScriptDirectory.from_config(cfg); "
        "revs = [rev.revision for rev in script.walk_revisions()]; "
        "assert revs == ['0001_initial'], revs; "
        "command.check(cfg)",
        database,
    )


def test_initial_migration_downgrades_to_base_and_reupgrades(tmp_path: Path) -> None:
    """0001_initial 支持干净回滚到 base 再重新升级到 head。"""

    database = tmp_path / "roundtrip.sqlite3"
    _run_python("from backend.db.session import init_db; init_db()", database)
    _run_python(
        "from alembic import command; from alembic.config import Config; "
        "command.downgrade(Config('alembic.ini'), 'base')",
        database,
    )
    with sqlite3.connect(database) as connection:
        remaining = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name != 'alembic_version'"
            ).fetchall()
        }
    assert remaining == set()

    _run_python(
        "from alembic import command; from alembic.config import Config; "
        "command.upgrade(Config('alembic.ini'), 'head'); "
        "command.check(Config('alembic.ini'))",
        database,
    )


def test_application_database_init_preserves_existing_logging(tmp_path: Path) -> None:
    """应用启动迁移不能关闭 FastAPI/Uvicorn 已经安装的日志和错误输出。"""

    _run_python(
        """
import io
import logging
from backend.db.session import init_db

stream = io.StringIO()
handler = logging.StreamHandler(stream)
root = logging.getLogger()
root.handlers = [handler]
root.setLevel(logging.WARNING)
names = ('backend.main', 'backend.i18n.errors', 'uvicorn', 'uvicorn.error')
loggers = [logging.getLogger(name) for name in names]
for logger in loggers:
    logger.handlers = [handler]
    logger.setLevel(logging.INFO)
    logger.propagate = False
    logger.disabled = False
init_db()
init_db()
assert root.handlers == [handler]
assert root.level == logging.WARNING
assert not handler._closed
for logger in loggers:
    assert not logger.disabled, logger.name
    assert logger.handlers == [handler], logger.name
    assert logger.level == logging.INFO, logger.name
    assert logger.propagate is False, logger.name
    logger.error('still-active:' + logger.name)
for name in names:
    assert 'still-active:' + name in stream.getvalue(), name
""",
        tmp_path / "application-logging.sqlite3",
    )


def test_direct_alembic_invocation_still_configures_logging(tmp_path: Path) -> None:
    """直接调用 alembic CLI 时仍按 alembic.ini 配置输出迁移日志。"""

    result = _run_python(
        "from alembic import command; from alembic.config import Config; "
        "command.upgrade(Config('alembic.ini'), 'head')",
        tmp_path / "cli-logging.sqlite3",
    )
    assert "Running upgrade" in result.stderr


def test_initial_migration_postgresql_ddl_creates_and_drops_circular_fks_in_order() -> None:
    """离线生成 PostgreSQL DDL 验证循环外键在双方建表后显式创建，回滚时先删约束再删表。"""

    code = """
import contextlib, io
from alembic import command
from alembic.config import Config

up_buf = io.StringIO()
with contextlib.redirect_stdout(up_buf):
    cfg = Config('alembic.ini')
    cfg.attributes['configure_logging'] = False
    cfg.set_main_option('sqlalchemy.url', 'postgresql://user:pass@localhost/comaic')
    command.upgrade(cfg, 'head', sql=True)
up_sql = up_buf.getvalue()

assert 'CONSTRAINT ck_jev_config_singleton CHECK' in up_sql
assert 'CONSTRAINT ck_jev_config_pass_threshold CHECK' in up_sql
assert 'ck_jev_config_ck_jev_config_' not in up_sql

pos_img = up_sql.index('CREATE TABLE comic_image')
pos_fk_asset = up_sql.index('ADD CONSTRAINT fk_visual_asset_source_image_id FOREIGN KEY')
assert pos_fk_asset > pos_img
pos_fk_page = up_sql.index('ADD CONSTRAINT fk_comic_page_selected_image_id FOREIGN KEY')
assert pos_fk_page > pos_img

down_buf = io.StringIO()
with contextlib.redirect_stdout(down_buf):
    cfg2 = Config('alembic.ini')
    cfg2.attributes['configure_logging'] = False
    cfg2.set_main_option('sqlalchemy.url', 'postgresql://user:pass@localhost/comaic')
    command.downgrade(cfg2, 'head:base', sql=True)
down_sql = down_buf.getvalue()

assert down_sql.index('DROP CONSTRAINT fk_comic_page_selected_image_id') < down_sql.index('DROP TABLE comic_image')
assert down_sql.index('DROP CONSTRAINT fk_visual_asset_source_image_id') < down_sql.index('DROP TABLE comic_image')
"""
    _run_python(code, ROOT / ".codex-artifacts" / "unused-pg-offline.sqlite3")


def test_alembic_env_respects_explicit_sqlalchemy_url_after_engine_init(tmp_path: Path) -> None:
    """即使进程已初始化默认 Engine，显式设置 sqlalchemy.url 时 env.py 也必须迁移目标库而非误写旧库。"""

    db_a = tmp_path / "default_a.sqlite3"
    db_b = tmp_path / "target_b.sqlite3"
    code = f"""
from pathlib import Path
from alembic import command
from alembic.config import Config
from backend.config import sqlite_url_for_path
from backend.db.engine import reset_engine
from backend.db.session import configure_database

configure_database(sqlite_url_for_path(Path({str(db_a)!r})))
try:
    cfg = Config('alembic.ini')
    cfg.attributes['configure_logging'] = False
    cfg.set_main_option('sqlalchemy.url', sqlite_url_for_path(Path({str(db_b)!r})))
    command.upgrade(cfg, 'head')
    command.check(cfg)
finally:
    reset_engine()
"""
    _run_python(code, db_a)
    assert db_b.exists() and db_b.stat().st_size > 0
    assert not db_a.exists()
