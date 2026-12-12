"""配置保存、临时测试与聊天模型选择保持隔离。"""
import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.api import settings as settings_api
from backend.db.base import Base
from backend.db.session import get_session_factory
from backend.decision_clients.models import DecisionResponse
from backend.models.comic import JevConfig, LLMConfig
from backend.models.enums import LLMProvider


@pytest.fixture
def settings_app(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine)
    with sessions() as session:
        session.add(LLMConfig(name="existing", provider=LLMProvider.DEEPSEEK, base_url="", default_model="chat-model",
                              model_names='["chat-model"]', api_key="chat-test-only", is_active=True))
        session.commit()
    app = FastAPI()
    app.include_router(settings_api.router)
    app.dependency_overrides[get_session_factory] = lambda: sessions
    yield app, sessions
    engine.dispose()


def payload(**changes):
    return {"base_url": "https://api.typesafe.ai", "model": "jev-1.13.0", "pass_threshold": 0.98,
            "script_supervisor_enabled": False, **changes}


@pytest.mark.asyncio
async def test_save_reload_preserve_and_clear_key(settings_app):
    app, sessions = settings_app
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        initial = (await client.get("/api/settings/jev")).json()
        assert initial["api_key"] is None and not initial["script_supervisor_enabled"]
        assert (await client.put("/api/settings/jev", json=payload(script_supervisor_enabled=True))).status_code == 422
        saved = await client.put("/api/settings/jev", json=payload(api_key="test-only", script_supervisor_enabled=True))
        assert saved.status_code == 200 and saved.json()["api_key_set"]
        assert saved.json()["updated_at"]
        kept = await client.put("/api/settings/jev", json=payload(api_key="", pass_threshold=0.999, script_supervisor_enabled=True))
        assert kept.json()["api_key"] == "test-only" and kept.json()["pass_threshold"] == 0.999
        assert (await client.get("/api/settings/jev")).json() == kept.json()
        cleared = await client.put("/api/settings/jev", json=payload(clear_api_key=True, script_supervisor_enabled=True))
        assert cleared.json()["api_key"] is None and not cleared.json()["script_supervisor_enabled"]
    with sessions() as session:
        chat = session.scalar(select(LLMConfig))
        assert chat.is_active and chat.default_model == "chat-model" and chat.api_key == "chat-test-only"


@pytest.mark.parametrize("changes", [
    {"base_url": "ftp://localhost"}, {"base_url": "https://key@localhost"}, {"model": " "},
    {"pass_threshold": -0.001}, {"pass_threshold": 1.001}, {"api_key": "key with spaces"},
])
@pytest.mark.asyncio
async def test_invalid_configuration(settings_app, changes):
    app, _ = settings_app
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        result = await client.put("/api/settings/jev", json=payload(**changes))
        assert result.status_code == 422


@pytest.mark.parametrize("threshold", [0, 0.001, 0.5, 0.70, 0.85, 0.949, 1])
@pytest.mark.asyncio
async def test_full_probability_range_saves_and_reloads(settings_app, threshold):
    app, _ = settings_app
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        result = await client.put("/api/settings/jev", json=payload(pass_threshold=threshold))
        assert result.status_code == 200
        assert result.json()["pass_threshold"] == threshold
        assert (await client.get("/api/settings/jev")).json()["pass_threshold"] == threshold


@pytest.mark.asyncio
async def test_connection_and_supervision_updates_preserve_other_fields(settings_app):
    """两个设置区交替更新，省略字段不会被默认值或旧表单覆盖。"""
    app, _ = settings_app
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        missing = await client.put("/api/settings/jev", json={"script_supervisor_enabled": True})
        assert missing.status_code == 422
        await client.put("/api/settings/jev", json={"api_key": "test-only"})
        review = await client.put("/api/settings/jev", json={"script_supervisor_enabled": True, "pass_threshold": 0.70})
        assert review.status_code == 200 and review.json()["api_key"] == "test-only"
        connection = await client.put("/api/settings/jev", json={"base_url": "https://proxy.invalid", "model": "proxy-model"})
        assert connection.status_code == 200
        assert connection.json()["script_supervisor_enabled"] and connection.json()["pass_threshold"] == 0.70
        review = await client.put("/api/settings/jev", json={"pass_threshold": 0})
        assert review.json()["base_url"] == "https://proxy.invalid" and review.json()["model"] == "proxy-model"
        assert review.json()["api_key"] == "test-only" and review.json()["script_supervisor_enabled"]
        disabled = await client.put("/api/settings/jev", json={"script_supervisor_enabled": False})
        assert not disabled.json()["script_supervisor_enabled"] and disabled.json()["pass_threshold"] == 0
        await client.put("/api/settings/jev", json={"script_supervisor_enabled": True})
        cleared = await client.put("/api/settings/jev", json={"clear_api_key": True})
        assert cleared.json()["api_key"] is None and not cleared.json()["script_supervisor_enabled"]
        assert cleared.json()["pass_threshold"] == 0 and cleared.json()["model"] == "proxy-model"


@pytest.mark.parametrize("threshold", [float("nan"), float("inf"), float("-inf"), -0.001, 1.001])
def test_service_rejects_invalid_probabilities(settings_app, threshold):
    from backend.api.schemas.settings import UpdateJevConfigRequest
    from backend.i18n.errors import AppError
    from backend.repositories.jev_config_repository import JevConfigRepository
    from backend.services.jev_settings_service import JevSettingsService
    with pytest.raises(ValueError):
        UpdateJevConfigRequest.model_validate(payload(pass_threshold=threshold))
    _, sessions = settings_app
    with sessions() as session:
        with pytest.raises(AppError) as error:
            JevSettingsService(JevConfigRepository(session)).save_config(
                **payload(pass_threshold=threshold), api_key=None, clear_api_key=False)
        assert error.value.code == "jev.config_invalid"


@pytest.mark.asyncio
async def test_saved_and_temporary_test_dont_write(settings_app, monkeypatch):
    app, sessions = settings_app
    seen = []
    async def evaluate(self, state, questions):
        seen.append(self.config)
        assert state == {"connection_test": True} and list(questions) == ["connected"]
        return DecisionResponse(model="jev-1.13.0", answers={"connected": {"type": "noul", "noul": 1.0}},
                                usage={"input_tokens": 1, "output_tokens": 1})
    monkeypatch.setattr("backend.services.jev_settings_service.JevClient.evaluate", evaluate)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        # 未保存表单可测试，第一次测试也不产生配置行。
        result = await client.post("/api/settings/jev/test", json={"api_key": "temporary-only", "model": "jev-1.13.0"})
        assert result.json() == {"ok": True, "model": "jev-1.13.0"}
        with sessions() as session:
            assert session.get(JevConfig, 1) is None
        await client.put("/api/settings/jev", json=payload(api_key="saved-only"))
        before = (await client.get("/api/settings/jev")).json()
        await client.post("/api/settings/jev/test", json={})
        await client.post("/api/settings/jev/test", json={"api_key": "temporary-only", "base_url": "https://proxy.invalid"})
        assert (await client.get("/api/settings/jev")).json() == before
    assert [config.api_key for config in seen] == ["temporary-only", "saved-only", "temporary-only"]


@pytest.mark.asyncio
async def test_localized_failure_does_not_expose_sdk_error(settings_app, monkeypatch):
    from backend.i18n.errors import AppError
    app, _ = settings_app
    async def fail(*args, **kwargs):
        raise AppError("jev.authentication_failed", status_code=400)
    monkeypatch.setattr("backend.services.jev_settings_service.JevClient.evaluate", fail)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        result = await client.post("/api/settings/jev/test", json={"api_key": "test-only"}, headers={"Accept-Language": "en"})
        assert result.json()["detail"]["code"] == "jev.authentication_failed"
        assert "authentication" in result.json()["detail"]["message"] and "test-only" not in result.text
