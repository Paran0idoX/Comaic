"""应用集中配置：统一由 pydantic-settings 读取环境变量与仓库根目录 .env。"""

from __future__ import annotations

import os
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import make_url


# 仓库根目录，用于把默认及相对数据路径固定到仓库下，避免受当前工作目录（CWD）影响。
REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SQLITE_PATH = REPO_ROOT / "data" / "comaic.sqlite3"
DEFAULT_CHECKPOINT_SQLITE_PATH = REPO_ROOT / "data" / "outline_agent_memory.sqlite3"


def sqlite_url_for_path(path: Path) -> str:
    """把本地文件路径稳定编码为 SQLAlchemy SQLite URL。"""

    return f"sqlite:///{path.resolve().as_posix()}"


def normalize_database_url(raw_url: str | None, *, default_path: Path = DEFAULT_SQLITE_PATH) -> str:
    """规范化数据库连接串；相对 SQLite 路径锚定到仓库根目录而非 CWD。"""

    cleaned = (raw_url or "").strip()
    if not cleaned:
        return sqlite_url_for_path(default_path)

    parsed = make_url(cleaned)
    if parsed.get_backend_name() != "sqlite":
        return cleaned

    database = (parsed.database or "").strip()
    if not database or database == ":memory:":
        return cleaned

    path = Path(database)
    if path.is_absolute() or database.startswith("/"):
        return cleaned

    anchored = (REPO_ROOT / path).resolve().as_posix()
    updated = parsed.set(database=anchored)
    return updated.render_as_string(hide_password=False)


def resolve_repo_path(raw_path: str | Path | None, *, default_path: Path) -> Path:
    """把可选路径解析为绝对路径；相对路径锚定到仓库根目录。"""

    if raw_path is None:
        return default_path.resolve()
    text = str(raw_path).strip()
    if not text:
        return default_path.resolve()
    candidate = Path(text)
    if candidate.is_absolute():
        return candidate
    return (REPO_ROOT / candidate).resolve()


class Settings(BaseSettings):
    """后端全局运行配置，替代分散的 load_dotenv() 与 os.getenv()。"""

    model_config = SettingsConfigDict(
        env_file=(REPO_ROOT / ".env", REPO_ROOT / "backend" / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    database_url: str | None = Field(default=None, alias="DATABASE_URL")
    checkpoint_database_url: str | None = Field(default=None, alias="CHECKPOINT_DATABASE_URL")
    db_pool_size: int = Field(default=5, alias="DB_POOL_SIZE")
    db_max_overflow: int = Field(default=10, alias="DB_MAX_OVERFLOW")

    storage_backend: str = Field(default="local", alias="STORAGE_BACKEND")
    storage_local_root: str | None = Field(default=None, alias="STORAGE_LOCAL_ROOT")
    work_dir: str | None = Field(default=None, alias="WORK_DIR")

    job_lane_llm_concurrency: int = Field(default=2, alias="JOB_LANE_LLM_CONCURRENCY")
    job_lane_render_concurrency: int = Field(default=1, alias="JOB_LANE_RENDER_CONCURRENCY")
    job_lane_eval_concurrency: int = Field(default=1, alias="JOB_LANE_EVAL_CONCURRENCY")

    deepseek_model: str = Field(default="deepseek-v4-flash", alias="DEEPSEEK_MODEL")
    deepseek_base_url: str = Field(default="https://api.deepseek.com/v1", alias="DEEPSEEK_BASE_URL")
    comfyui_base_url: str = Field(default="http://127.0.0.1:8188", alias="COMFYUI_BASE_URL")
    consistency_comfyui_wait_timeout: float = Field(
        default=1800.0,
        alias="CONSISTENCY_COMFYUI_WAIT_TIMEOUT",
    )

    vistorybench_root: str = Field(default="third_party/vistorybench", alias="VISTORYBENCH_ROOT")
    vistorybench_pretrain_path: str = Field(
        default="data/models/vistorybench",
        alias="VISTORYBENCH_PRETRAIN_PATH",
    )

    comaic_debug_errors: bool = Field(default=False, alias="COMAIC_DEBUG_ERRORS")

    langsmith_tracing: bool = Field(default=False, alias="LANGSMITH_TRACING")
    langsmith_api_key: str = Field(default="", alias="LANGSMITH_API_KEY")
    langsmith_project: str = Field(default="comaic", alias="LANGSMITH_PROJECT")
    langsmith_endpoint: str = Field(
        default="https://api.smith.langchain.com",
        alias="LANGSMITH_ENDPOINT",
    )
    langsmith_workspace_id: str | None = Field(default=None, alias="LANGSMITH_WORKSPACE_ID")

    @property
    def resolved_database_url(self) -> str:
        """返回不依赖 CWD 的主数据库连接串。"""

        return normalize_database_url(self.database_url, default_path=DEFAULT_SQLITE_PATH)

    @property
    def resolved_checkpoint_database_url(self) -> str:
        """返回 LangGraph checkpointer 连接串；未显式配置时默认与主 SQLite 同目录。"""

        if (self.checkpoint_database_url or "").strip():
            return normalize_database_url(
                self.checkpoint_database_url,
                default_path=DEFAULT_CHECKPOINT_SQLITE_PATH,
            )
        main_url = make_url(self.resolved_database_url)
        if (
            main_url.get_backend_name() == "sqlite"
            and main_url.database
            and main_url.database != ":memory:"
        ):
            sibling = Path(main_url.database).parent / "outline_agent_memory.sqlite3"
            return sqlite_url_for_path(sibling)
        return sqlite_url_for_path(DEFAULT_CHECKPOINT_SQLITE_PATH)

    @property
    def resolved_storage_local_root(self) -> Path:
        """返回本地对象存储根目录。"""

        return resolve_repo_path(self.storage_local_root, default_path=REPO_ROOT / "data" / "objects")

    @property
    def resolved_work_dir(self) -> Path:
        """返回后台任务临时工作目录。"""

        return resolve_repo_path(self.work_dir, default_path=REPO_ROOT / "data" / "work")

    @property
    def resolved_vistorybench_root(self) -> Path:
        """返回 ViStoryBench 源码目录。"""

        return resolve_repo_path(
            self.vistorybench_root,
            default_path=REPO_ROOT / "third_party" / "vistorybench",
        )

    @property
    def resolved_vistorybench_pretrain_path(self) -> Path:
        """返回 ViStoryBench 预训练权重目录。"""

        return resolve_repo_path(
            self.vistorybench_pretrain_path,
            default_path=REPO_ROOT / "data" / "models" / "vistorybench",
        )


def get_settings() -> Settings:
    """读取当前生效的配置；每次按最新环境变量构造，兼容测试中动态覆写 env。"""

    return Settings()


def apply_tracing_env(settings: Settings | None = None) -> None:
    """仅在 .env 显式开启追踪且进程环境未覆盖时同步 LangSmith 变量，替代全局 load_dotenv()。"""

    resolved = settings or get_settings()
    if not resolved.langsmith_tracing:
        return
    os.environ.setdefault("LANGSMITH_TRACING", "true")
    if resolved.langsmith_api_key:
        os.environ.setdefault("LANGSMITH_API_KEY", resolved.langsmith_api_key)
    if resolved.langsmith_project:
        os.environ.setdefault("LANGSMITH_PROJECT", resolved.langsmith_project)
    if resolved.langsmith_endpoint:
        os.environ.setdefault("LANGSMITH_ENDPOINT", resolved.langsmith_endpoint)
    if resolved.langsmith_workspace_id:
        os.environ.setdefault("LANGSMITH_WORKSPACE_ID", resolved.langsmith_workspace_id)
