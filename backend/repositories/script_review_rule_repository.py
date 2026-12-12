from sqlalchemy import select

from backend.models.comic import AppSettings


class ScriptReviewRuleRepository:
    """只读写全局规则字段，不更新其它应用设置。"""

    def __init__(self, session):
        self.session = session

    def get_settings(self):
        return self.session.scalar(select(AppSettings).where(AppSettings.id == 1))

    def save(self, rules: list[dict]):
        """一次事务替换完整规则列表，避免运行读取到半份配置。"""
        settings = self.get_settings()
        if settings is None:
            settings = AppSettings(id=1)
            self.session.add(settings)
        settings.script_review_rules = list(rules)
        self.session.commit()
        self.session.refresh(settings)
        return settings
