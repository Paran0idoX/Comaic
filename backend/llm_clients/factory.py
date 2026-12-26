"""ChatModel 客户端工厂：只消费外部传入的配置快照或 Repository，绝不自行打开数据库 Session。"""

from __future__ import annotations

from dataclasses import dataclass, field

from langchain_anthropic import ChatAnthropic
from langchain_aws import ChatBedrockConverse
from langchain_cohere import ChatCohere
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_deepseek import ChatDeepSeek
from langchain_google_genai import ChatGoogleGenerativeAI
from langchain_groq import ChatGroq
from langchain_mistralai import ChatMistralAI
from langchain_ollama import ChatOllama
from langchain_openai import ChatOpenAI
from langchain_xai import ChatXAI

from backend.config import get_settings
from backend.llm_clients.prompt_cache import anthropic_prompt_cache_model_class
from backend.llm_clients.system_prompt import system_prompt_model_class
from backend.models.comic import LLMConfig
from backend.models.enums import LLMProvider
from backend.repositories.comic_repository import ComicRepository
from backend.utils.system_prompt_catalog import (
    default_model_system_prompt,
    initial_model_prompt_defaults,
    model_prompt_overrides,
)


@dataclass(frozen=True)
class LLMConfigInput:
    """创建临时或运行期模型实例所需的配置快照，避免调用阶段重复读库或暴露密钥。"""

    provider: LLMProvider
    base_url: str | None
    model: str
    api_key: str | None = field(repr=False)
    thinking_enabled: bool | None = None
    global_system_prompt: str | None = None


def build_llm_config_input(
    config: LLMConfig,
    *,
    thinking_enabled: bool | None = None,
) -> LLMConfigInput:
    """把 ORM 配置行冻结为不可变 LLMConfigInput 快照。"""

    return LLMConfigInput(
        provider=config.provider,
        base_url=config.base_url,
        model=config.default_model,
        api_key=config.api_key,
        thinking_enabled=thinking_enabled,
        global_system_prompt=model_prompt_overrides(config).get(
            config.default_model,
            default_model_system_prompt(config),
        ),
    )


def default_llm_config_input(*, thinking_enabled: bool | None = None) -> LLMConfigInput:
    """只读路径在库内尚无配置行时的回退快照；缺少 Key 只在真正创建模型时报错。"""

    return LLMConfigInput(
        provider=LLMProvider.DEEPSEEK,
        base_url="",
        model=get_settings().deepseek_model.strip(),
        api_key=None,
        thinking_enabled=thinking_enabled,
    )


def get_active_chat_config_snapshot(
    repository: ComicRepository,
    *,
    thinking_enabled: bool | None = None,
    read_only: bool = False,
) -> LLMConfigInput:
    """从调用方持有的 Repository 冻结当前 active 模型配置快照，不自行开启 Session。"""

    if not read_only:
        ensure_llm_configs(repository)
    config = repository.get_active_llm_config()
    if config is None and read_only:
        return default_llm_config_input(thinking_enabled=thinking_enabled)
    if config is None:
        raise ValueError("LLMConfig not found.")
    return build_llm_config_input(config, thinking_enabled=thinking_enabled)


def create_chat_model_from_repository(
    repository: ComicRepository,
    *,
    thinking_enabled: bool | None = None,
    read_only: bool = False,
) -> BaseChatModel:
    """从调用方持有的 Repository 读取 active 配置并构造 ChatModel。"""

    return create_chat_model(
        get_active_chat_config_snapshot(
            repository,
            thinking_enabled=thinking_enabled,
            read_only=read_only,
        )
    )


def create_chat_model(config: LLMConfigInput) -> BaseChatModel:
    """按设置页选择的 Provider 显式创建对应 ChatModel。"""

    base_url = (config.base_url or "").strip()
    model = config.model.strip()
    api_key = (config.api_key or "").strip()
    if not model:
        raise ValueError("LLMConfig model cannot be empty.")

    if config.provider == LLMProvider.OPENAI_COMPATIBLE:
        if not base_url:
            raise ValueError("LLMConfig base_url cannot be empty.")
        return system_prompt_model_class(ChatOpenAI)(
            global_system_prompt=config.global_system_prompt,
            model=model,
            api_key=_required_api_key(api_key),
            base_url=base_url,
        )

    if config.provider == LLMProvider.DEEPSEEK:
        return system_prompt_model_class(ChatDeepSeek)(
            global_system_prompt=config.global_system_prompt,
            model=model,
            api_key=_required_api_key(api_key),
            # 长篇分段规划包含重复视觉设定，显式扩大输出预算，避免默认 8K 截断。
            max_tokens=65536,
            **_deepseek_thinking_kwargs(config.thinking_enabled),
        )
    if config.provider == LLMProvider.ANTHROPIC:
        return anthropic_prompt_cache_model_class(
            system_prompt_model_class(ChatAnthropic)
        )(
            global_system_prompt=config.global_system_prompt,
            model_name=model,
            api_key=_required_api_key(api_key),
        )
    if config.provider == LLMProvider.GOOGLE_GENAI:
        return system_prompt_model_class(ChatGoogleGenerativeAI)(
            global_system_prompt=config.global_system_prompt,
            model=model,
            api_key=_required_api_key(api_key),
        )
    if config.provider == LLMProvider.MISTRALAI:
        return system_prompt_model_class(ChatMistralAI)(
            global_system_prompt=config.global_system_prompt,
            model_name=model,
            api_key=_required_api_key(api_key),
        )
    if config.provider == LLMProvider.GROQ:
        return system_prompt_model_class(ChatGroq)(
            global_system_prompt=config.global_system_prompt,
            model=model,
            api_key=_required_api_key(api_key),
        )
    if config.provider == LLMProvider.COHERE:
        return system_prompt_model_class(ChatCohere)(
            global_system_prompt=config.global_system_prompt,
            model=model,
            cohere_api_key=_required_api_key(api_key),
        )
    if config.provider == LLMProvider.OLLAMA:
        return system_prompt_model_class(ChatOllama)(
            global_system_prompt=config.global_system_prompt,
            model=model,
            **_base_url_kwargs(base_url),
        )
    if config.provider == LLMProvider.AWS_BEDROCK:
        return system_prompt_model_class(ChatBedrockConverse)(
            global_system_prompt=config.global_system_prompt,
            model=model,
            api_key=_required_api_key(api_key),
            **_base_url_kwargs(base_url),
        )
    if config.provider == LLMProvider.XAI:
        return system_prompt_model_class(ChatXAI)(
            global_system_prompt=config.global_system_prompt,
            model=model,
            api_key=_required_api_key(api_key),
        )

    raise ValueError(f"Unsupported LLM provider: {config.provider.value}")


def _required_api_key(api_key: str) -> str:
    """强制使用设置页/数据库中的 API Key，避免 LangChain Provider 从环境变量兜底。"""

    if not api_key:
        raise ValueError("LLMConfig API key is missing.")
    return api_key


def _base_url_kwargs(base_url: str) -> dict[str, str]:
    """部分 Provider 支持可选 base_url；为空时不覆盖其默认行为。"""

    return {"base_url": base_url} if base_url else {}


def _deepseek_thinking_kwargs(thinking_enabled: bool | None) -> dict[str, dict[str, dict[str, str]]]:
    """DeepSeek 思考模式开关；None 表示不覆盖 Provider 默认行为。"""

    if thinking_enabled is None:
        return {}
    thinking_type = "enabled" if thinking_enabled else "disabled"
    return {"extra_body": {"thinking": {"type": thinking_type}}}


def ensure_llm_configs(repository: ComicRepository) -> list[LLMConfig]:
    """确保数据库里至少有一条 LLM 配置；首次使用时从配置默认值初始化。"""

    configs = repository.list_llm_configs()
    if configs:
        return configs
    default_model = get_settings().deepseek_model.strip()
    config = repository.create_llm_config(
        name="Default DeepSeek",
        provider=LLMProvider.DEEPSEEK,
        base_url="",
        model_names=[default_model],
        model_system_prompt_defaults=initial_model_prompt_defaults(LLMProvider.DEEPSEEK, [default_model]),
        default_model=default_model,
        api_key=None,
        is_active=True,
    )
    return [config]
