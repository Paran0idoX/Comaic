"""决策配置与测试连接业务；保存和测试都不改变聊天配置。"""

import math
from urllib.parse import urlsplit

from backend.decision_clients.jev import JevClient
from backend.decision_clients.models import JevConfigInput, NoulQuestion
from backend.i18n.errors import AppError
from backend.repositories.jev_config_repository import JevConfigRepository
from backend.utils.prompt_loader import PromptLoader


class JevSettingsService:
    """校验并保存本机决策设置，允许不落库的临时连接测试。"""

    def __init__(self, repository: JevConfigRepository):
        self.repository = repository

    def get_config(self) -> dict:
        """缺少配置仍可显示默认关闭状态，不隐式写入数据库。"""
        saved = self.repository.get_config()
        config = self._snapshot(saved)
        return {
            "base_url": config.base_url, "model": config.model, "api_key": config.api_key,
            "api_key_set": bool(config.api_key),
            "script_supervisor_enabled": config.script_supervisor_enabled,
            "pass_threshold": config.pass_threshold,
            "updated_at": saved.updated_at if saved is not None else None,
        }

    def save_config(self, *, base_url: str | None = None, model: str | None = None, api_key: str | None = None,
                    clear_api_key: bool = False, script_supervisor_enabled: bool | None = None,
                    pass_threshold: float | None = None) -> dict:
        """只更新本次分区的字段；空 Key 保留旧值，清空 Key 同时关闭初筛。"""
        old = self._snapshot(self.repository.get_config())
        key = self._resolve_key(old.api_key, api_key, clear_api_key)
        pass_threshold = old.pass_threshold if pass_threshold is None else pass_threshold
        if not math.isfinite(pass_threshold) or not 0 <= pass_threshold <= 1:
            raise AppError("jev.config_invalid", status_code=422)
        enabled = (old.script_supervisor_enabled if script_supervisor_enabled is None else script_supervisor_enabled) and not clear_api_key
        if enabled and not key:
            raise AppError("jev.key_missing", status_code=422)
        self.repository.save_config(
            base_url=self._base_url(old.base_url if base_url is None else base_url),
            model=self._model(old.model if model is None else model), api_key=key,
            script_supervisor_enabled=enabled, pass_threshold=pass_threshold,
        )
        return self.get_config()

    async def test_config(self, *, base_url: str | None = None, model: str | None = None,
                          api_key: str | None = None, clear_api_key: bool = False) -> str:
        """一次简短判断同时验证认证、模型和协议，不持久化表单。"""
        old = self._snapshot(self.repository.get_config())
        config = JevConfigInput(
            base_url=self._base_url(base_url if base_url is not None else old.base_url),
            model=self._model(model if model is not None else old.model),
            api_key=self._resolve_key(old.api_key, api_key, clear_api_key),
        )
        result = await JevClient(config).evaluate(
            {"connection_test": True},
            {"connected": NoulQuestion(instructions=PromptLoader.load("jev_connection_test_prompt.md"))},
        )
        return result.model

    @staticmethod
    def _snapshot(saved) -> JevConfigInput:
        if saved is None:
            return JevConfigInput()
        return JevConfigInput(
            base_url=saved.base_url, model=saved.model, api_key=saved.api_key,
            script_supervisor_enabled=saved.script_supervisor_enabled,
            pass_threshold=saved.pass_threshold,
        )

    @staticmethod
    def _resolve_key(old: str | None, new: str | None, clear: bool) -> str | None:
        if clear:
            return None
        key = (new or "").strip() or old
        if key and (not key.isascii() or any(char.isspace() or ord(char) < 32 or ord(char) == 127 for char in key)):
            raise AppError("jev.config_invalid", status_code=422)
        return key

    @staticmethod
    def _base_url(value: str) -> str:
        normalized = value.strip().rstrip("/")
        try:
            url = urlsplit(normalized)
            valid = url.scheme in ("http", "https") and url.hostname and not (
                url.username or url.password or url.query or url.fragment
            )
            _ = url.port
        except ValueError:
            valid = False
        if not valid:
            raise AppError("jev.config_invalid", status_code=422)
        return normalized

    @staticmethod
    def _model(value: str) -> str:
        if not value.strip():
            raise AppError("jev.config_invalid", status_code=422)
        return value.strip()
