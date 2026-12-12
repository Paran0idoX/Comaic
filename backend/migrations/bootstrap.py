from alembic import command
from alembic.config import Config
from sqlalchemy.engine import Engine

from backend.config import REPO_ROOT
from backend.db.engine import get_engine


def _alembic_config(active_engine: Engine) -> Config:
    """创建指向项目迁移目录的 Alembic 配置。"""

    root = REPO_ROOT
    config = Config(str(root / "alembic.ini"))
    # 应用启动时沿用 Uvicorn/FastAPI 日志，不能由迁移关闭 logger 或替换其 handler。
    config.attributes["configure_logging"] = False
    config.attributes["engine"] = active_engine
    config.set_main_option("script_location", str(root / "backend" / "migrations"))
    url_text = active_engine.url.render_as_string(hide_password=False)
    config.set_main_option("sqlalchemy.url", url_text.replace("%", "%%"))
    return config


def upgrade_database(engine: Engine | None = None) -> None:
    """将数据库迁移到 Alembic head；开发阶段不兼容旧未纳管库。"""

    active_engine = engine or get_engine()
    config = _alembic_config(active_engine)
    command.upgrade(config, "head")
