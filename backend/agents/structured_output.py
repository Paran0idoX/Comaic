import logging
import asyncio
import re
from collections.abc import Callable, Sequence
from typing import Any, TypeVar

from langchain_core.messages import BaseMessage, HumanMessage
from langchain_core.runnables import RunnableConfig
from pydantic import BaseModel, ValidationError


logger = logging.getLogger(__name__)

ResponseT = TypeVar("ResponseT", bound=BaseModel)


class StructuredOutputError(ValueError):
    """结构化输出调用失败，通常表示模型没有按 response_format 返回结果。"""


async def ainvoke_structured_with_retries(
    agent: Any,
    *,
    messages: Sequence[BaseMessage],
    response_model: type[ResponseT],
    operation: str,
    max_retries: int = 3,
    config: RunnableConfig | None = None,
    validator: Callable[[ResponseT], None] | None = None,
    input_mode: str = "agent_state",
    safe_errors: bool = False,
) -> ResponseT:
    """调用使用 response_format 的 Agent，并在结构化结果不可用时自动重试。

    这里是 Agent 层的通用封装，只负责读取和校验 structured_response；
    不解析自然语言、Markdown 代码块或文件输出，也不处理数据库落库。
    """

    last_error: Exception | None = None
    for attempt in range(1, max_retries + 1):
        attempt_messages = _messages_for_attempt(
            messages=messages,
            attempt=attempt,
            last_error=last_error,
            response_model=response_model,
        )
        logger.info(
            "Structured output invoking operation=%s model=%s attempt=%s/%s",
            operation,
            response_model.__name__,
            attempt,
            max_retries,
        )

        try:
            if input_mode == "messages":
                result_state = await agent.ainvoke(attempt_messages, config=config)
            else:
                result_state = await agent.ainvoke(
                    {"messages": attempt_messages},
                    config=config,
                )
            response = _parse_structured_response(
                result_state=result_state,
                response_model=response_model,
            )
            if validator is not None:
                validator(response)
            logger.info(
                "Structured output completed operation=%s model=%s attempt=%s/%s",
                operation,
                response_model.__name__,
                attempt,
                max_retries,
            )
            return response
        except asyncio.CancelledError:
            raise
        except (StructuredOutputError, ValidationError, ValueError, TypeError) as exc:
            last_error = _safe_exception(exc) if safe_errors else exc
            logger.warning(
                "Structured output failed operation=%s model=%s attempt=%s/%s error=%s",
                operation,
                response_model.__name__,
                attempt,
                max_retries,
                last_error,
            )
        except Exception as exc:
            last_error = _safe_exception(exc) if safe_errors else exc
            logger.warning(
                "Structured output invocation failed operation=%s model=%s attempt=%s/%s error=%s",
                operation,
                response_model.__name__,
                attempt,
                max_retries,
                last_error,
            )

    raise StructuredOutputError(
        f"{operation} failed to return valid {response_model.__name__} "
        f"after {max_retries} attempts: {last_error}"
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
