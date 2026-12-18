import asyncio
from fastapi import APIRouter, Depends, Request, Response, status
from sqlalchemy.orm import Session

from backend.api.schemas.consistency_evaluation import (
    ConsistencySettingsResponse,
    UpdateConsistencyThresholdsRequest,
)
from backend.api.schemas.settings import (
    AppSettingsResponse,
    CreateLLMConfigRequest,
    JevConfigResponse,
    LLMConfigListResponse,
    LLMConfigResponse,
    LLMProviderResponse,
    ScriptReviewRulesResponse,
    ScriptReviewTrialResponse,
    SystemPromptResponse,
    TestJevConfigRequest,
    TestJevConfigResponse,
    TestLLMConfigRequest,
    TestLLMConfigResponse,
    TestScriptReviewRulesRequest,
    UpdateAppSettingsRequest,
    UpdateJevConfigRequest,
    UpdateLLMConfigRequest,
    UpdateModelSystemPromptRequest,
    UpdateScriptReviewRulesRequest,
    UpdateSystemPromptRequest,
)
from backend.db.session import get_session
from backend.evaluation.runtime import METRIC_VERSION
from backend.i18n.errors import http_exception
from backend.i18n.locale import request_locale
from backend.models.comic import LLMConfig
from backend.models.enums import SystemPromptKey
from backend.repositories.comic_repository import ComicRepository
from backend.repositories.consistency_evaluation_repository import (
    ConsistencyEvaluationRepository,
)
from backend.repositories.jev_config_repository import JevConfigRepository
from backend.repositories.script_review_rule_repository import ScriptReviewRuleRepository
from backend.services.consistency_evaluation_service import ConsistencyEvaluationService
from backend.services.jev_settings_service import JevSettingsService
from backend.services.script_review_rule_service import ScriptReviewRuleService
from backend.services.script_writing_service import ScriptWritingService
from backend.services.settings_service import SettingsService


router = APIRouter(prefix="/api/settings", tags=["settings"])


@router.get("/script-review-rules", response_model=ScriptReviewRulesResponse)
def get_script_review_rules(
    http_request: Request,
    session: Session = Depends(get_session),
):
    """规则是全局设置，读取默认值不隐式写库。"""
    try:
        return ScriptReviewRuleService(ScriptReviewRuleRepository(session)).get_config()
    except Exception as exc:
        raise http_exception(exc, request_locale(http_request)) from exc


@router.put("/script-review-rules", response_model=ScriptReviewRulesResponse)
def update_script_review_rules(
    request: UpdateScriptReviewRulesRequest,
    http_request: Request,
    session: Session = Depends(get_session),
):
    try:
        return ScriptReviewRuleService(ScriptReviewRuleRepository(session)).save_config(request.rules)
    except Exception as exc:
        raise http_exception(exc, request_locale(http_request)) from exc


@router.post("/script-review-rules/test", response_model=ScriptReviewTrialResponse)
async def test_script_review_rules(
    request: TestScriptReviewRulesRequest,
    http_request: Request,
    session: Session = Depends(get_session),
):
    """普通 HTTP 的断连也要取消模型任务，避免用户取消后继续付费调用。"""
    pending = None
    disconnected = None
    try:
        rules = ScriptReviewRuleService(ScriptReviewRuleRepository(session))
        snapshot = rules.snapshot(request.rules if request.rules is not None else rules.get_config()["rules"])
        locale = request_locale(http_request)
        pending = asyncio.create_task(
            ScriptWritingService(ComicRepository(session)).trial_review_page(
                page_id=request.page_id,
                rules_snapshot=snapshot,
                output_language=request.output_language,
                ui_locale=locale,
            )
        )

        async def wait_disconnect():
            # 请求正文已由 FastAPI 解析；阻塞等待 ASGI 消息兼容 BaseHTTPMiddleware，
            # is_disconnected 的立即取消式轮询可能在接收消息前就被中间件打断。
            while True:
                if (await http_request.receive())["type"] == "http.disconnect":
                    return

        disconnected = asyncio.create_task(wait_disconnect())
        done, _ = await asyncio.wait({pending, disconnected}, return_when=asyncio.FIRST_COMPLETED)
        if disconnected in done:
            return Response(status_code=204)
        return await pending
    except Exception as exc:
        raise http_exception(exc, request_locale(http_request)) from exc
    finally:
        tasks = [task for task in (pending, disconnected) if task is not None]
        for task in tasks:
            if not task.done():
                task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)


@router.get("/jev", response_model=JevConfigResponse)
def get_jev_config(
    http_request: Request,
    session: Session = Depends(get_session),
):
    """决策配置与聊天模型独立，未配置不阻塞启动。"""
    try:
        return JevSettingsService(JevConfigRepository(session)).get_config()
    except Exception as exc:
        raise http_exception(exc, request_locale(http_request)) from exc


@router.put("/jev", response_model=JevConfigResponse)
def update_jev_config(
    request: UpdateJevConfigRequest,
    http_request: Request,
    session: Session = Depends(get_session),
):
    """原子更新本次提供的配置字段，避免连接设置覆盖监督策略。"""
    try:
        return JevSettingsService(JevConfigRepository(session)).save_config(
            **request.model_dump(exclude_unset=True)
        )
    except Exception as exc:
        raise http_exception(exc, request_locale(http_request)) from exc


@router.post("/jev/test", response_model=TestJevConfigResponse)
async def test_jev_config(
    request: TestJevConfigRequest,
    http_request: Request,
    session: Session = Depends(get_session),
):
    """测试当前表单或已保存配置，不写入数据库。"""
    try:
        model = await JevSettingsService(JevConfigRepository(session)).test_config(**request.model_dump())
        return TestJevConfigResponse(ok=True, model=model)
    except Exception as exc:
        raise http_exception(exc, request_locale(http_request)) from exc


@router.get("/system-prompts", response_model=list[SystemPromptResponse])
def list_system_prompts(
    http_request: Request,
    db_session: Session = Depends(get_session),
):
    """读取可维护的任务提示词白名单。"""
    service = SettingsService(ComicRepository(db_session))
    try:
        return service.list_system_prompts()
    except Exception as exc:
        raise http_exception(exc, request_locale(http_request)) from exc


@router.put("/system-prompts/{key}", response_model=SystemPromptResponse)
def update_system_prompt(
    key: SystemPromptKey,
    request: UpdateSystemPromptRequest,
    http_request: Request,
    db_session: Session = Depends(get_session),
):
    """更新一个任务节点或删除其覆盖。"""
    service = SettingsService(ComicRepository(db_session))
    try:
        return service.update_system_prompt(key=key, content=request.content)
    except Exception as exc:
        raise http_exception(exc, request_locale(http_request)) from exc


@router.get("/llm/configs/{config_id}/system-prompts", response_model=list[SystemPromptResponse])
def list_model_system_prompts(
    config_id: int,
    http_request: Request,
    db_session: Session = Depends(get_session),
):
    """不返回 Key 等 API 敏感配置，仅返回每个模型的提示词。"""
    service = SettingsService(ComicRepository(db_session))
    try:
        return service.list_model_system_prompts(config_id=config_id)
    except Exception as exc:
        raise http_exception(exc, request_locale(http_request)) from exc


@router.put("/llm/configs/{config_id}/system-prompts", response_model=SystemPromptResponse)
def update_model_system_prompt(
    config_id: int,
    request: UpdateModelSystemPromptRequest,
    http_request: Request,
    db_session: Session = Depends(get_session),
):
    """模型名通过请求体传递，兼容名称包含斜线的 Provider。"""
    service = SettingsService(ComicRepository(db_session))
    try:
        return service.update_model_system_prompt(config_id=config_id, **request.model_dump())
    except Exception as exc:
        raise http_exception(exc, request_locale(http_request)) from exc


def consistency_settings_response(
    service: ConsistencyEvaluationService,
) -> ConsistencySettingsResponse:
    config = service.get_config()
    return ConsistencySettingsResponse(
        cids_cross_min=config.cids_cross_min,
        cids_self_min=config.cids_self_min,
        csd_cross_min=config.csd_cross_min,
        csd_self_min=config.csd_self_min,
        occm_min=config.occm_min,
        copy_paste_max=config.copy_paste_max,
        runtime=service.runtime_readiness(),
        metric_version=METRIC_VERSION,
    )


def llm_config_to_response(config: LLMConfig) -> LLMConfigResponse:
    """转换模型配置响应；只暴露 API Key 是否存在。"""

    return LLMConfigResponse(
        id=config.id,
        name=config.name,
        provider=config.provider,
        base_url=config.base_url,
        model_names=SettingsService.model_names_from_config(config),
        default_model=config.default_model,
        api_key=config.api_key,
        api_key_set=bool((config.api_key or "").strip()),
        is_active=config.is_active,
        updated_at=config.updated_at,
    )


@router.get("/app", response_model=AppSettingsResponse)
def get_app_settings(
    http_request: Request,
    db_session: Session = Depends(get_session),
) -> AppSettingsResponse:
    """读取应用级运行设置。"""

    service = SettingsService(ComicRepository(db_session))
    try:
        settings = service.get_app_settings()
        return AppSettingsResponse(
            script_section_max_concurrency=settings.script_section_max_concurrency,
            ai_output_language=settings.ai_output_language,
        )
    except Exception as exc:
        raise http_exception(exc, request_locale(http_request)) from exc


@router.put("/app", response_model=AppSettingsResponse)
def update_app_settings(
    request: UpdateAppSettingsRequest,
    http_request: Request,
    db_session: Session = Depends(get_session),
) -> AppSettingsResponse:
    """更新应用级运行设置。"""

    service = SettingsService(ComicRepository(db_session))
    try:
        settings = service.update_app_settings(**request.model_dump())
        return AppSettingsResponse(
            script_section_max_concurrency=settings.script_section_max_concurrency,
            ai_output_language=settings.ai_output_language,
        )
    except Exception as exc:
        raise http_exception(exc, request_locale(http_request)) from exc


@router.get("/consistency-evaluation", response_model=ConsistencySettingsResponse)
def get_consistency_evaluation_settings(
    http_request: Request,
    db_session: Session = Depends(get_session),
) -> ConsistencySettingsResponse:
    """读取一致性准出阈值与当前 comaic 环境 readiness。"""

    service = ConsistencyEvaluationService(ConsistencyEvaluationRepository(db_session))
    try:
        return consistency_settings_response(service)
    except Exception as exc:
        raise http_exception(exc, request_locale(http_request)) from exc


@router.put("/consistency-evaluation", response_model=ConsistencySettingsResponse)
def update_consistency_evaluation_settings(
    request: UpdateConsistencyThresholdsRequest,
    http_request: Request,
    db_session: Session = Depends(get_session),
) -> ConsistencySettingsResponse:
    """更新可编辑阈值；阈值变化会让旧结果不再代表当前准出配置。"""

    service = ConsistencyEvaluationService(ConsistencyEvaluationRepository(db_session))
    try:
        service.update_config(**request.model_dump())
        return consistency_settings_response(service)
    except Exception as exc:
        raise http_exception(exc, request_locale(http_request)) from exc


@router.get("/llm", response_model=LLMConfigListResponse)
def list_llm_configs(
    http_request: Request,
    db_session: Session = Depends(get_session),
) -> LLMConfigListResponse:
    """读取全部模型 API 配置。"""

    service = SettingsService(ComicRepository(db_session))
    try:
        configs = service.list_llm_configs()
        active_config = next((config for config in configs if config.is_active), None)
        return LLMConfigListResponse(
            items=[llm_config_to_response(config) for config in configs],
            active_config_id=active_config.id if active_config is not None else None,
        )
    except ValueError as exc:
        raise http_exception(exc, request_locale(http_request)) from exc


@router.get("/llm/providers", response_model=list[LLMProviderResponse])
def list_llm_providers() -> list[LLMProviderResponse]:
    """返回设置页可选 LangChain Provider 元信息。"""

    return [
        LLMProviderResponse(**provider)
        for provider in SettingsService.provider_options()
    ]


@router.post("/llm/configs", response_model=LLMConfigResponse, status_code=status.HTTP_201_CREATED)
def create_llm_config(
    request: CreateLLMConfigRequest,
    http_request: Request,
    db_session: Session = Depends(get_session),
) -> LLMConfigResponse:
    """新增一组模型 API 配置。"""

    service = SettingsService(ComicRepository(db_session))
    try:
        config = service.create_llm_config(**request.model_dump())
        return llm_config_to_response(config)
    except Exception as exc:
        raise http_exception(exc, request_locale(http_request)) from exc


@router.put("/llm/configs/{config_id}", response_model=LLMConfigResponse)
def update_llm_config(
    config_id: int,
    request: UpdateLLMConfigRequest,
    http_request: Request,
    db_session: Session = Depends(get_session),
) -> LLMConfigResponse:
    """更新一组模型 API 配置。"""

    service = SettingsService(ComicRepository(db_session))
    try:
        config = service.update_llm_config(config_id=config_id, **request.model_dump())
        return llm_config_to_response(config)
    except Exception as exc:
        raise http_exception(exc, request_locale(http_request)) from exc


@router.delete("/llm/configs/{config_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_llm_config(
    config_id: int,
    http_request: Request,
    db_session: Session = Depends(get_session),
) -> Response:
    """删除一组模型 API 配置；最后一组不允许删除。"""

    service = SettingsService(ComicRepository(db_session))
    try:
        service.delete_llm_config(config_id=config_id)
        return Response(status_code=status.HTTP_204_NO_CONTENT)
    except Exception as exc:
        raise http_exception(exc, request_locale(http_request)) from exc


@router.post("/llm/configs/{config_id}/activate", response_model=LLMConfigResponse)
def activate_llm_config(
    config_id: int,
    http_request: Request,
    db_session: Session = Depends(get_session),
) -> LLMConfigResponse:
    """设置某组模型 API 配置为当前使用。"""

    service = SettingsService(ComicRepository(db_session))
    try:
        config = service.activate_llm_config(config_id=config_id)
        return llm_config_to_response(config)
    except Exception as exc:
        raise http_exception(exc, request_locale(http_request)) from exc


@router.post("/llm/test", response_model=TestLLMConfigResponse)
async def test_llm_config(
    request: TestLLMConfigRequest,
    http_request: Request,
    db_session: Session = Depends(get_session),
) -> TestLLMConfigResponse:
    """使用已保存或临时表单配置做一次模型连接测试。"""

    service = SettingsService(ComicRepository(db_session))
    try:
        await service.test_llm_config(**request.model_dump())
        return TestLLMConfigResponse(ok=True)
    except Exception as exc:
        raise http_exception(exc, request_locale(http_request)) from exc
