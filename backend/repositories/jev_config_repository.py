"""Jev 配置读写；Repository 不创建 SDK 客户端或调用外部服务。"""

from sqlalchemy.orm import Session

from backend.models.comic import JevConfig


class JevConfigRepository:
    """管理独立配置单例的读写，不读取聊天设置或环境凭据。"""

    def __init__(self, session: Session):
        self.session = session

    def get_config(self) -> JevConfig | None:
        """读取配置不隐式建行，便于临时测试和离线运行保持只读。"""
        return self.session.get(JevConfig, 1)

    def save_config(self, **values) -> JevConfig:
        """保存服务层已经校验和合并的配置，在同一事务更新。"""
        config = self.get_config()
        if config is None:
            config = JevConfig(id=1)
            self.session.add(config)
        for key, value in values.items():
            setattr(config, key, value)
        self.session.commit()
        self.session.refresh(config)
        return config
