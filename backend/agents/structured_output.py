import asyncio
import logging
import re
import time
from collections.abc import Callable, Sequence
from typing import Any, TypeVar

from langchain_core.messages import BaseMessage, HumanMessage
from langchain_core.runnables import RunnableConfig
from pydantic import BaseModel

from backend.llm_clients.concurrency import active_concurrency_controller
from backend.llm_clients.resilience import (
    LLMErrorCategory,
    classify_llm_error,
    compute_backoff_seconds,
    current_cancel_token,
    extract_http_status_code,
    extract_retry_after_seconds,
    sleep_with_cancel,
)
from backend.llm_clients.usage import (
    LLMUsageCallbackHandler,
    active_usage_tracker,
)


logger = logging.getLogger(__name__)

ResponseT = TypeVar("ResponseT", bound=BaseModel)


class StructuredOutputError(ValueError):
    """结构化输出调用失败，通常表示模型没有按 response_format 返回结果。"""


def _attach_usage_callback(
    config: RunnableConfig | None,
) -> RunnableConfig | None:
    """若当前协程作用域挂载了 LLMUsageTracker，则无侵入注入统计回调。"""

    tracker = active_usage_tracker()
    if tracker is None:
        return config
    handler = LLMUsageCallbackHandler(tracker)
    merged: dict[str, Any] = dict(config or {})
    existing = merged.get("callbacks")
    if existing is None:
        merged["callbacks"] = [handler]
    elif isinstance(existing, list):
        merged["callbacks"] = [*existing, handler]
    else:
        # 兼容 CallbackManager 等非 list 形态：不破坏调用方自定义回调。
        return config
    return merged  # type: ignore[return-value]


async def ainvoke_structured_with_retries(
    agent: Any,
    *,
    messages: Sequence[BaseMessage],
    response_model: type[ResponseT],
    operation: str,
    max_retries: int = 3,
    max_transient_retries: int = 4,
    backoff_base_seconds: float = 1.0,
    backoff_max_seconds: float = 30.0,
    config: RunnableConfig | None = None,
    validator: Callable[[ResponseT], None] | None = None,
    input_mode: str = "agent_state",
    safe_errors: bool = False,
    cancel_token: asyncio.Event | None = None,
) -> ResponseT:
    """调用使用 response_format 的 Agent，分离瞬态传输退避与结构化校验重试。

    - 永久错误（400/401/403/404/422）：立即中止，避免无意义空转。
    - 限流/瞬态故障（429/5xx/超时/断流）：按可中断 Full-Jitter 退避重试，
      不消耗结构化校验次数也不污染消息上下文，并上报给自适应并发控制器。
    - 结构化解析/业务校验失败：附加错误指引重试（最多 max_retries 次）。
    """

    validation_limit = max(1, int(max_retries))
    transient_limit = max(0, int(max_transient_retries))
    effective_cancel = cancel_token if cancel_token is not None else current_cancel_token()

    validation_attempt = 1
    transient_failures = 0
    last_validation_error: Exception | None = None
    last_error: Exception | None = None

    while validation_attempt <= validation_limit:
        attempt_messages = _messages_for_attempt(
            messages=messages,
            attempt=validation_attempt,
            last_error=last_validation_error,
            response_model=response_model,
        )
        invoke_config = _attach_usage_callback(config)
        logger.info(
            "Structured output invoking operation=%s model=%s attempt=%s/%s transient_retries=%s/%s",
            operation,
            response_model.__name__,
            validation_attempt,
            validation_limit,
            transient_failures,
            transient_limit,
        )

        started = time.monotonic()
        controller = active_concurrency_controller()
        try:
            if input_mode == "messages":
                result_state = await agent.ainvoke(attempt_messages, config=invoke_config)
            else:
                result_state = await agent.ainvoke(
                    {"messages": attempt_messages},
                    config=invoke_config,
                )
            elapsed = time.monotonic() - started
            if controller is not None:
                controller.record_outcome(elapsed)

            response = _parse_structured_response(
                result_state=result_state,
                response_model=response_model,
            )
            if validator is not None:
                validator(response)
            logger.info(
                "Structured output completed operation=%s model=%s attempt=%s/%s elapsed_ms=%s",
                operation,
                response_model.__name__,
                validation_attempt,
                validation_limit,
                round(elapsed * 1000),
            )
            return response
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            elapsed = time.monotonic() - started
            category = classify_llm_error(
                exc, validation_error_types=(StructuredOutputError,)
            )
            if category == LLMErrorCategory.CANCELLED:
                raise

            safe_exc = _safe_exception(exc) if safe_errors else exc
            status_code = extract_http_status_code(exc)

            if category == LLMErrorCategory.PERMANENT:
                logger.warning(
                    "Structured output failed permanently operation=%s model=%s status=%s error=%s",
                    operation,
                    response_model.__name__,
                    status_code,
                    safe_exc,
                )
                raise StructuredOutputError(
                    f"{operation} failed permanently for {response_model.__name__}: {safe_exc}"
                ) from exc

            if category in (LLMErrorCategory.RATE_LIMITED, LLMErrorCategory.TRANSIENT):
                is_rate_limited = category == LLMErrorCategory.RATE_LIMITED
                if controller is not None:
                    controller.record_outcome(
                        elapsed,
                        rate_limited=is_rate_limited,
                        transient_error=not is_rate_limited,
                    )
                last_error = safe_exc
                transient_failures += 1
                logger.warning(
                    "Structured output transient failure operation=%s model=%s category=%s status=%s retry=%s/%s error=%s",
                    operation,
                    response_model.__name__,
                    category.value,
                    status_code,
                    transient_failures,
                    transient_limit,
                    safe_exc,
                )
                if transient_failures > transient_limit:
                    break
                retry_after = extract_retry_after_seconds(
                    exc, max_delay=backoff_max_seconds
                )
                delay = compute_backoff_seconds(
                    transient_failures,
                    base_delay=backoff_base_seconds,
                    max_delay=backoff_max_seconds,
                    retry_after=retry_after,
                )
                await sleep_with_cancel(delay, effective_cancel)
                continue

            # VALIDATION 类别：走结构化反馈纠偏，不计入传输故障。
            last_validation_error = safe_exc
            last_error = safe_exc
            logger.warning(
                "Structured output validation failed operation=%s model=%s attempt=%s/%s error=%s",
                operation,
                response_model.__name__,
                validation_attempt,
                validation_limit,
                safe_exc,
            )
            validation_attempt += 1

    raise StructuredOutputError(
        f"{operation} failed to return valid {response_model.__name__} "
        f"after {validation_limit} validation attempts and {transient_failures} transient retries: {last_error}"
    )


def _safe_exception(exc: Exception) -> ValueError:
    """监督请求只保留稳定协议标识或异常类型，防止外部错误回显故事与凭据。"""
    detail = str(exc)
    if not re.fullmatch(r"script\.review\.[a-z_]+", detail):
        detail = type(exc).__name__
    return ValueError(detail)


def _parse_structured_response(
    *,
    result_state: Any,
    response_model: type[ResponseT],
) -> ResponseT:
    """把不同形态的 structured_response 统一校验成目标 Pydantic 模型。"""

    if isinstance(result_state, response_model):
        return result_state
    if isinstance(result_state, dict) and "structured_response" not in result_state:
        return response_model.model_validate(result_state)
    if hasattr(result_state, "model_dump") and not isinstance(result_state, dict):
        return response_model.model_validate(result_state.model_dump())
    if not isinstance(result_state, dict):
        raise StructuredOutputError(f"Unsupported structured result type: {type(result_state)!r}")

    structured_response = result_state.get("structured_response")
    if structured_response is None:
        raise StructuredOutputError("Agent returned no structured_response.")

    if isinstance(structured_response, response_model):
        return structured_response
    if isinstance(structured_response, dict):
        return response_model.model_validate(structured_response)
    if hasattr(structured_response, "model_dump"):
        return response_model.model_validate(structured_response.model_dump())

    raise StructuredOutputError(
        f"Unsupported structured_response type: {type(structured_response)!r}"
    )


def _messages_for_attempt(
    *,
    messages: Sequence[BaseMessage],
    attempt: int,
    last_error: Exception | None,
    response_model: type[BaseModel],
) -> list[BaseMessage]:
    """每次重试复制原始消息，并追加一条结构化输出反馈。"""

    attempt_messages = list(messages)
    if attempt == 1 or last_error is None:
        return attempt_messages

    attempt_messages.append(
        HumanMessage(
            content="\n\n".join(
                [
                    "结构化输出重试要求：",
                    f"上一次调用没有返回可用的 structured_response，或者结构化输出无法解析为 {response_model.__name__}。",
                    "请只通过 response_format 返回合法 JSON 对象，不要输出 Markdown、代码块、解释性文字或把结果写入文件。",
                    "如果字段文本中包含对白、引号或特殊符号，必须正确转义，不能生成会破坏 JSON 的未转义双引号。",
                    f"上一次失败原因：{last_error}",
                ]
            )
        )
    )
    return attempt_messages
