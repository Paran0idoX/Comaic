from logging.config import fileConfig

from alembic import context
import sqlalchemy as sa
from sqlalchemy.engine import make_url

from backend.config import get_settings
from backend.db.base import Base
from backend.db.engine import get_engine
from backend.db.types import JSONType
import backend.models.comic  # noqa: F401 - 注册全部 ORM metadata


config = context.config
configured_url = config.get_main_option("sqlalchemy.url") or get_settings().resolved_database_url
config.set_main_option("sqlalchemy.url", configured_url.replace("%", "%%"))

if config.config_file_name is not None and config.attributes.get("configure_logging", True):
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def compare_type(
    migration_context,
    inspected_column,
    metadata_column,
    inspected_type,
    metadata_type,
):
    """SQLite 会把 non-native Enum 反射成 VARCHAR；两者在本项目中视为同一物理类型。"""

    del migration_context, inspected_column, metadata_column
    if isinstance(metadata_type, sa.Enum) and isinstance(inspected_type, sa.String):
        return False
    if isinstance(metadata_type, sa.JSON) and isinstance(inspected_type, sa.JSON):
        return False
    return None


def render_item(type_, obj, autogen_context):
    """把跨方言 JSONType 渲染为项目符号，避免 Alembic 展开未导入的 PostgreSQL Variant。"""

    if type_ == "type" and obj is JSONType:
        autogen_context.imports.add("import backend.db.types")
        return "backend.db.types.JSONType"
    return False


def run_migrations_offline() -> None:
    """离线模式只生成 SQL，不创建 Engine。"""

    url = config.get_main_option("sqlalchemy.url") or get_settings().resolved_database_url
    is_sqlite = make_url(url).get_backend_name() == "sqlite"
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=compare_type,
        render_item=render_item,
        render_as_batch=is_sqlite,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """复用应用或显式注入的 Engine，并只在 SQLite 下启用 batch 模式。"""

    connectable = config.attributes.get("engine") or get_engine()

    with connectable.connect() as connection:
        is_sqlite = connection.dialect.name == "sqlite"
        if is_sqlite:
            # SQLite 只能在事务外修改 PRAGMA foreign_keys；直接走底层 DBAPI 避免触发 SQLAlchemy autobegin。
            cursor = connection.connection.cursor()
            try:
                cursor.execute("PRAGMA foreign_keys=OFF")
            finally:
                cursor.close()
        try:
            context.configure(
                connection=connection,
                target_metadata=target_metadata,
                compare_type=compare_type,
                render_item=render_item,
                render_as_batch=is_sqlite,
            )
            with context.begin_transaction():
                context.run_migrations()
        finally:
            if is_sqlite:
                cursor = connection.connection.cursor()
                try:
                    cursor.execute("PRAGMA foreign_keys=ON")
                finally:
                    cursor.close()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
