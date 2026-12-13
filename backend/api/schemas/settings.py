from datetime import datetime

from pydantic import BaseModel, Field, ConfigDict
from backend.models.script_review_rules import ScriptReviewRule, ScriptReviewEvidence
from backend.models.enums import (
    AIOutputLanguage,
    LLMProvider,
    ScriptReviewContextSource,
    ScriptReviewDecision,
    ScriptReviewSource,
    ScriptReviewStageStatus,
)
from backend.decision_clients.models import DecisionUsage


class SystemPromptResponse(BaseModel):
    """设置树叶节点；同时提供默认值供恢复及预览。"""

    key: str
    content: str
    default_content: str
    is_overridden: bool
    default_files: list[str]


class ScriptReviewRulesResponse(BaseModel):
    rules: list[ScriptReviewRule]
    defaults: list[ScriptReviewRule]
    context_options: list[ScriptReviewContextSource]
    updated_at: datetime | None = None


class UpdateScriptReviewRulesRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    rules: list[ScriptReviewRule] = Field(max_length=64)


class TestScriptReviewRulesRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    page_id: int = Field(gt=0)
    rules: list[ScriptReviewRule] | None = Field(default=None, max_length=64)
    output_language: AIOutputLanguage | None = None


class ScriptTrialCheck(BaseModel):
    rule_id: str
    decision: ScriptReviewDecision | None = None
    evidence: list[ScriptReviewEvidence] = Field(default_factory=list)
    revision_suggestions: list[str] = Field(default_factory=list)
    choice: ScriptReviewDecision | None = None
    probabilities: dict[str, float] | None = None
    passed: bool | None = None
    reason: str | None = None
    status: ScriptReviewStageStatus | None = None
    reason_code: str | None = None
    context_sources: list[ScriptReviewContextSource] = Field(default_factory=list)
    missing_context_sources: list[ScriptReviewContextSource] = Field(default_factory=list)
    model: str | None = None
    usage: DecisionUsage | None = None
    queue_ms: int | None = None
    elapsed_ms: int | None = None
    request_bytes: int | None = None


class ScriptTrialStage(BaseModel):
    status: ScriptReviewStageStatus
    reason_code: str | None = None
    model: str | None = None
    elapsed_ms: int | None = None
    usage: DecisionUsage | None = None
    rule_results: list[ScriptTrialCheck] = Field(default_factory=list)


class ScriptTrialReview(BaseModel):
    page_no: int
    passed: bool
    summary: str
    summary_code: str | None = None
    revision_suggestions: list[str]
    violated_rule_ids: list[str] = Field(default_factory=list)
    review_source: ScriptReviewSource


class ScriptReviewTrialResponse(BaseModel):
    page_id: int
    review: ScriptTrialReview
    structural: ScriptTrialStage
    jev: ScriptTrialStage
    llm: ScriptTrialStage
    elapsed_ms: int


class UpdateSystemPromptRequest(BaseModel):
    content: str | None = Field(max_length=200000)


class UpdateModelSystemPromptRequest(UpdateSystemPromptRequest):
    model: str = Field(min_length=1, max_length=255)


class LLMConfigResponse(BaseModel):
    """单组模型 API 配置响应；本地 MVP 设置页允许回显明文 API Key。"""

    id: int
    name: str
    provider: LLMProvider
    base_url: str
    model_names: list[str]
    default_model: str
    api_key: str | None
    api_key_set: bool
    is_active: bool
    updated_at: datetime


class LLMConfigListResponse(BaseModel):
    """模型配置列表响应；active_config_id 表示当前实际使用的配置。"""

    items: list[LLMConfigResponse]
    active_config_id: int | None


class LLMProviderResponse(BaseModel):
    """设置页可选 LangChain Provider。"""

    value: LLMProvider
    label: str
    requires_base_url: bool
    model_prefixes: list[str] = Field(default_factory=list)


class CreateLLMConfigRequest(BaseModel):
    """新增模型 API 配置请求。"""

    name: str = Field(min_length=1, max_length=255)
    provider: LLMProvider = LLMProvider.OPENAI_COMPATIBLE
    base_url: str | None = Field(default=None, max_length=1024)
    model_names: list[str] = Field(min_length=1)
    default_model: str | None = None
    api_key: str | None = None
    is_active: bool = False


class UpdateLLMConfigRequest(BaseModel):
    """更新模型 API 配置请求；api_key 为空表示保留旧值。"""

    name: str = Field(min_length=1, max_length=255)
    provider: LLMProvider = LLMProvider.OPENAI_COMPATIBLE
    base_url: str | None = Field(default=None, max_length=1024)
    model_names: list[str] = Field(min_length=1)
    default_model: str | None = None
    api_key: str | None = None
    clear_api_key: bool = False


class TestLLMConfigRequest(BaseModel):
    """测试连接请求；可测试已保存配置，也可测试未保存表单配置。"""

    config_id: int | None = None
    provider: LLMProvider | None = None
    base_url: str | None = None
    model: str | None = None
    api_key: str | None = None
    clear_api_key: bool = False


class TestLLMConfigResponse(BaseModel):
    """测试连接结果。"""

    ok: bool


class JevConfigResponse(BaseModel):
    """独立决策 API 配置；本地设置页沿用已有明文回显约定。"""

    base_url: str
    model: str
    api_key: str | None
    api_key_set: bool
    script_supervisor_enabled: bool
    pass_threshold: float
    updated_at: datetime | None = None


class UpdateJevConfigRequest(BaseModel):
    """分区保存独立配置，省略字段保留原值，显式清空与留空保留分开表达。"""

    base_url: str | None = Field(default=None, min_length=1, max_length=1024)
    model: str | None = Field(default=None, min_length=1, max_length=255)
    api_key: str | None = None
    clear_api_key: bool = False
    script_supervisor_enabled: bool | None = None
    pass_threshold: float | None = Field(default=None, ge=0, le=1, allow_inf_nan=False)


class TestJevConfigRequest(BaseModel):
    """省略字段使用已保存值；测试不会创建或更新配置。"""

    base_url: str | None = Field(default=None, max_length=1024)
    model: str | None = Field(default=None, max_length=255)
    api_key: str | None = None
    clear_api_key: bool = False


class TestJevConfigResponse(BaseModel):
    """返回服务实际模型版本，便于确认代理和模型配置。"""

    ok: bool
    model: str


class AppSettingsResponse(BaseModel):
    """应用全局设置响应。"""

    script_section_max_concurrency: int = Field(ge=1, le=20)
    ai_output_language: AIOutputLanguage = AIOutputLanguage.FOLLOW_UI


class UpdateAppSettingsRequest(BaseModel):
    """更新应用全局设置请求；允许按设置页分区增量更新。"""

    script_section_max_concurrency: int | None = Field(default=None, ge=1, le=20)
    ai_output_language: AIOutputLanguage | None = None
