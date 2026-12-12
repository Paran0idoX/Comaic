"""只在创建决策调用时读本地配置，不缓存全局客户端。"""

from backend.decision_clients.models import JevConfigInput
from sqlalchemy.exc import OperationalError


def get_jev_config_snapshot() -> JevConfigInput:
    """缺少配置使用关闭状态，读取不建行，也不从环境变量读取凭据。"""
    from backend.models.database import SessionLocal
    from backend.repositories.jev_config_repository import JevConfigRepository

    try:
        with SessionLocal() as session:
            config = JevConfigRepository(session).get_config()
            if config is None:
                return JevConfigInput()
            return JevConfigInput(
                base_url=config.base_url, model=config.model, api_key=config.api_key,
                script_supervisor_enabled=config.script_supervisor_enabled,
                pass_threshold=config.pass_threshold,
            )
    except OperationalError as exc:
        # 离线 Agent 单测和尚未迁移的库兼容关闭状态；其它数据库错误不能吞掉。
        if "no such table: jev_config" not in str(exc.orig):
            raise
        return JevConfigInput()
